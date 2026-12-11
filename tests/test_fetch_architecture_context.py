#!/usr/bin/env python3
"""Tests for scripts/fetch-architecture-context.sh.

The clone is kept in a private per-run temporary directory outside the working
directory and only its selected sparse paths are copied into
.context/architecture-context, without Git metadata: fullsend >= 0.58.0 rejects a target
checkout containing a nested .git directory before upload (issue #334). There is no
persistent cache and no reuse between runs.
"""

import os
import stat
import subprocess

REPO_ROOT = os.path.join(os.path.dirname(__file__), "..")
SCRIPT = os.path.join(REPO_ROOT, "scripts", "fetch-architecture-context.sh")
LATEST = "rhoai-3.4"
CONTEXT = ".context/architecture-context"


def _write(path, content):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(content)


def _executable(path):
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


def _dead_pid():
    """The pid of a process that has already exited."""
    return subprocess.run(
        ["sh", "-c", "echo $$"], capture_output=True, text=True, check=True
    ).stdout.strip()


def _shim(fakebin, name, body):
    path = fakebin / name
    path.write_text("#!/bin/sh\n" + body)
    _executable(path)
    return path


def _curl_shim(fakebin, listing=None):
    if listing is None:
        listing = '[{"name":"rhoai-3.3"},{"name":"%s"}]' % LATEST
    _shim(fakebin, "curl", "printf '%s' '" + listing + "'\n")


def _git_shim(fakebin, clone_body):
    """A git that serves a sparse clone: ``clone_body`` runs with ``$dest`` set."""
    _shim(
        fakebin,
        "git",
        'if [ "$1" = "clone" ]; then\n'
        "  for dest; do :; done\n" + clone_body + "  exit 0\n"
        "fi\n"
        "exit 0\n",
    )


def _good_clone(fakebin):
    _git_shim(
        fakebin,
        f'mkdir -p "$dest/architecture/{LATEST}" "$dest/overlays" "$dest/.git"\n'
        f'mkdir -p "$dest/architecture/rhoai-3.3" "$dest/architecture/{LATEST}/.git"\n'
        f'echo "# platform" > "$dest/architecture/{LATEST}/PLATFORM.md"\n'
        'echo "# old" > "$dest/architecture/rhoai-3.3/PLATFORM.md"\n'
        'echo "status: active" > "$dest/overlays/active.yaml"\n'
        'echo "gitdir: x" > "$dest/.git/HEAD"\n'
        f'echo "nested" > "$dest/architecture/{LATEST}/.git/HEAD"\n',
    )


def _failing_clone(fakebin):
    _git_shim(fakebin, 'echo "fatal: unable to access remote" >&2\n  exit 128\n')


def _clone_without_version(fakebin):
    _git_shim(fakebin, 'mkdir -p "$dest/architecture/rhoai-3.3"\n')


def _shim_path(fakebin, env=None):
    env = dict(os.environ if env is None else env)
    env["PATH"] = f"{fakebin}{os.pathsep}{env['PATH']}"
    return env


def _run(wd, fakebin, **extra):
    env = _shim_path(fakebin)
    env.pop("RFE_SKIP_BOOTSTRAP", None)
    env.update(extra)
    return subprocess.run(["bash", SCRIPT], capture_output=True, text=True, env=env, cwd=str(wd))


def _tree(root):
    """Every file under ``root`` with its content, for a byte-for-byte comparison."""
    found = {}
    for dirpath, _, filenames in os.walk(root):
        for name in filenames:
            path = os.path.join(dirpath, name)
            with open(path, "rb") as f:
                found[os.path.relpath(path, root)] = f.read()
    return found


def _fakebin(tmp_path):
    fakebin = tmp_path / "fakebin"
    fakebin.mkdir()
    _curl_shim(fakebin)
    return fakebin


class TestArchitectureContext:
    def test_copies_sparse_paths_without_git_metadata(self, tmp_path):
        wd = tmp_path / "wd"
        wd.mkdir()
        fakebin = _fakebin(tmp_path)
        _good_clone(fakebin)

        result = _run(wd, fakebin)

        assert result.returncode == 0, result.stderr
        ctx = wd / CONTEXT
        assert (ctx / "architecture" / LATEST / "PLATFORM.md").is_file()
        assert (ctx / "overlays" / "active.yaml").is_file()
        assert (ctx / "LATEST_VERSION").read_text().strip() == LATEST
        # Only the detected version is vendored.
        assert not (ctx / "architecture" / "rhoai-3.3").exists()
        assert list(ctx.rglob(".git")) == []

    def test_replaces_a_stale_vendored_copy(self, tmp_path):
        wd = tmp_path / "wd"
        stale = wd / CONTEXT
        _write(str(stale / "architecture" / "rhoai-3.3" / "old.md"), "old\n")
        os.makedirs(stale / ".git")
        fakebin = _fakebin(tmp_path)
        _good_clone(fakebin)

        result = _run(wd, fakebin)

        assert result.returncode == 0, result.stderr
        assert not (stale / "architecture" / "rhoai-3.3").exists()
        assert not (stale / ".git").exists()
        assert (stale / "architecture" / LATEST / "PLATFORM.md").is_file()

    def test_nested_git_in_the_source_is_not_copied(self, tmp_path):
        wd = tmp_path / "wd"
        wd.mkdir()
        fakebin = _fakebin(tmp_path)
        _good_clone(fakebin)  # the clone carries .git at the root and under the version

        result = _run(wd, fakebin)

        assert result.returncode == 0, result.stderr
        assert list((wd / CONTEXT).rglob(".git")) == []

    def test_ga_corpus_outranks_its_ea_sibling(self, tmp_path):
        # rhoai-3.7 and rhoai-3.7-ea.1 both exist: the bare (GA) corpus must
        # win over its early-access sibling at the same version.
        wd = tmp_path / "wd"
        wd.mkdir()
        fakebin = _fakebin(tmp_path)
        _curl_shim(
            fakebin,
            '[{"name":"rhoai-3.3"},{"name":"rhoai-3.7","type":"dir"}'
            ',{"name":"rhoai-3.7-ea.1","type":"dir"}]',
        )
        _git_shim(
            fakebin,
            'mkdir -p "$dest/architecture/rhoai-3.7/" "$dest/architecture/rhoai-3.7-ea.1" "$dest/overlays"\n'
            'echo "# platform" > "$dest/architecture/rhoai-3.7/PLATFORM.md"\n'
            'echo "# old" > "$dest/architecture/rhoai-3.3/PLATFORM.md"\n',
        )

        result = _run(wd, fakebin)

        assert result.returncode == 0, result.stderr
        ctx = wd / CONTEXT
        assert (ctx / "LATEST_VERSION").read_text().strip() == "rhoai-3.7"
        assert (ctx / "architecture" / "rhoai-3.7" / "PLATFORM.md").is_file()
        assert not (ctx / "architecture" / "rhoai-3.7-ea.1").exists()

    def test_a_newer_ea_corpus_outranks_an_older_ga(self, tmp_path):
        # The corpus is used for planning: a higher-version early-access
        # corpus beats an older GA corpus.
        wd = tmp_path / "wd"
        wd.mkdir()
        fakebin = _fakebin(tmp_path)
        _curl_shim(
            fakebin,
            '[{"name":"rhoai-3.7","type":"dir"}'
            ',{"name":"rhoai-3.8-ea.1","type":"dir"}]',
        )
        _git_shim(
            fakebin,
            'mkdir -p "$dest/architecture/rhoai-3.8-ea.1" "$dest/overlays"\n'
            'echo "# platform" > "$dest/architecture/rhoai-3.8-ea.1/PLATFORM.md"\n',
        )

        result = _run(wd, fakebin)

        assert result.returncode == 0, result.stderr
        ctx = wd / CONTEXT
        assert (ctx / "LATEST_VERSION").read_text().strip() == "rhoai-3.8-ea.1"

    def test_non_directory_entries_never_shadow_a_corpus(self, tmp_path):
        # A regular file named like a corpus must not be selected.
        wd = tmp_path / "wd"
        wd.mkdir()
        fakebin = _fakebin(tmp_path)
        _curl_shim(
            fakebin,
            '[{"name":"rhoai-3.7","type":"file"}'
            ',{"name":"rhoai-3.7-ea.1","type":"dir"}]',
        )
        _git_shim(
            fakebin,
            'mkdir -p "$dest/architecture/rhoai-3.7-ea.1" "$dest/overlays"\n'
            'echo "# platform" > "$dest/architecture/rhoai-3.7-ea.1/PLATFORM.md"\n',
        )

        result = _run(wd, fakebin)

        assert result.returncode == 0, result.stderr
        assert (wd / CONTEXT / "LATEST_VERSION").read_text().strip() == "rhoai-3.7-ea.1"

    def test_a_failed_clone_keeps_the_existing_tree(self, tmp_path):
        wd = tmp_path / "wd"
        existing = wd / CONTEXT
        _write(str(existing / "architecture" / LATEST / "PLATFORM.md"), "# kept\n")
        before = _tree(existing)
        fakebin = _fakebin(tmp_path)
        _failing_clone(fakebin)

        result = _run(wd, fakebin)

        assert result.returncode == 1
        assert "keeping the existing .context/architecture-context" in result.stderr
        assert _tree(existing) == before

    def test_a_clone_without_the_version_keeps_the_existing_tree(self, tmp_path):
        wd = tmp_path / "wd"
        existing = wd / CONTEXT
        _write(str(existing / "architecture" / LATEST / "PLATFORM.md"), "# kept\n")
        before = _tree(existing)
        fakebin = _fakebin(tmp_path)
        _clone_without_version(fakebin)

        result = _run(wd, fakebin)

        assert result.returncode == 1
        assert "keeping the existing .context/architecture-context" in result.stderr
        assert _tree(existing) == before

    def test_a_failed_export_keeps_the_existing_tree(self, tmp_path):
        wd = tmp_path / "wd"
        existing = wd / CONTEXT
        _write(str(existing / "architecture" / LATEST / "PLATFORM.md"), "# kept\n")
        before = _tree(existing)
        fakebin = _fakebin(tmp_path)
        _good_clone(fakebin)
        _shim(fakebin, "tar", "exit 1\n")

        result = _run(wd, fakebin)

        assert result.returncode == 1
        assert "could not copy architecture" in result.stderr
        assert _tree(existing) == before

    def test_a_symlinked_context_without_a_tree_is_refused(self, tmp_path):
        """Nothing is created through a link; the error names the checkout to refresh."""
        wd = tmp_path / "wd"
        wd.mkdir()
        checkout = tmp_path / "checkout"
        outside = checkout / ".context"
        outside.mkdir(parents=True)
        (outside / "keep.md").write_text("keep\n")
        os.symlink(str(outside), str(wd / ".context"))
        fakebin = _fakebin(tmp_path)
        _good_clone(fakebin)

        result = _run(wd, fakebin)

        assert result.returncode == 1
        assert f"ERROR: .context links {checkout.resolve()}/.context" in result.stderr
        assert f"in {checkout.resolve()}" in result.stderr
        assert (outside / "keep.md").read_text() == "keep\n"
        assert not (outside / "architecture-context").exists()

    def test_a_symlinked_context_keeps_the_checkouts_tree(self, tmp_path):
        """Every local eval case workspace links the checkout's .context: its tree is kept as
        it is (no refresh, no sweep, no strip through the link) with a warning naming the
        version and the checkout to refresh, and the run continues."""
        wd = tmp_path / "wd"
        wd.mkdir()
        checkout = tmp_path / "checkout"
        linked = checkout / ".context"
        tree = linked / "architecture-context"
        _write(str(tree / "LATEST_VERSION"), "rhoai-3.3\n")
        _write(str(tree / "architecture" / "rhoai-3.3" / "PLATFORM.md"), "# kept\n")
        dead_stage = linked / f"architecture-context.stage.{_dead_pid()}"
        dead_stage.mkdir()
        before = _tree(tree)
        os.symlink(str(linked), str(wd / ".context"))
        fakebin = _fakebin(tmp_path)
        _good_clone(fakebin)

        result = _run(wd, fakebin)

        assert result.returncode == 0, result.stderr
        assert "keeping its architecture context (rhoai-3.3)" in result.stderr
        assert f"in {checkout.resolve()}" in result.stderr
        assert _tree(tree) == before
        assert dead_stage.exists()

    def test_an_inherited_git_dir_is_cleared_before_any_git_command(self, tmp_path):
        """An exported GIT_DIR/GIT_WORK_TREE would send sparse-checkout and the rest to the
        caller's repository."""
        wd = tmp_path / "wd"
        wd.mkdir()
        fakebin = _fakebin(tmp_path)
        seen = tmp_path / "git-env.log"
        _shim(
            fakebin,
            "git",
            f'echo "${{GIT_DIR:-}}|${{GIT_WORK_TREE:-}}" >> "{seen}"\n'
            'if [ "$1" = "clone" ]; then\n'
            "  for dest; do :; done\n"
            f'  mkdir -p "$dest/architecture/{LATEST}"\n'
            "fi\n"
            "exit 0\n",
        )

        result = _run(
            wd, fakebin, GIT_DIR=str(tmp_path / "caller.git"), GIT_WORK_TREE=str(tmp_path)
        )

        assert result.returncode == 0, result.stderr
        assert set(seen.read_text().split()) == {"|"}

    def test_a_stale_stage_is_swept_and_a_live_ones_is_kept(self, tmp_path):
        wd = tmp_path / "wd"
        wd.mkdir()
        dead_stage = wd / ".context" / f"architecture-context.stage.{_dead_pid()}"
        live_stage = wd / ".context" / f"architecture-context.stage.{os.getpid()}"
        odd_stage = wd / ".context" / "architecture-context.stage.not-a-pid"
        for stage in (dead_stage, live_stage, odd_stage):
            stage.mkdir(parents=True)
        fakebin = _fakebin(tmp_path)
        _good_clone(fakebin)

        result = _run(wd, fakebin)

        assert result.returncode == 0, result.stderr
        assert not dead_stage.exists()
        assert live_stage.exists()
        assert odd_stage.exists()

    def test_a_stale_stage_is_swept_before_a_failed_clone(self, tmp_path):
        """A crashed run's stage is removed even when this run's own fetch then fails."""
        wd = tmp_path / "wd"
        wd.mkdir()
        dead_stage = wd / ".context" / f"architecture-context.stage.{_dead_pid()}"
        dead_stage.mkdir(parents=True)
        fakebin = _fakebin(tmp_path)
        _failing_clone(fakebin)

        result = _run(wd, fakebin)

        assert result.returncode == 1
        assert not dead_stage.exists()

    def test_a_stale_stage_is_swept_before_a_failed_version_lookup(self, tmp_path):
        """A crashed run's stage is removed even when the version lookup finds nothing."""
        wd = tmp_path / "wd"
        wd.mkdir()
        dead_stage = wd / ".context" / f"architecture-context.stage.{_dead_pid()}"
        dead_stage.mkdir(parents=True)
        # The first run after the upgrade: a legacy sparse clone, then a GitHub API hiccup.
        existing = wd / CONTEXT
        _write(str(existing / "architecture" / LATEST / "PLATFORM.md"), "# kept\n")
        _write(str(existing / ".git" / "HEAD"), "ref: refs/heads/main\n")
        fakebin = _fakebin(tmp_path)
        _shim(fakebin, "curl", "printf '[]'\n")
        _good_clone(fakebin)

        result = _run(wd, fakebin)

        assert result.returncode == 1
        assert "Could not detect latest architecture version" in result.stdout
        assert not dead_stage.exists()
        assert list(existing.rglob(".git")) == []
        assert _tree(existing) == {os.path.join("architecture", LATEST, "PLATFORM.md"): b"# kept\n"}

    def test_a_failed_refresh_strips_a_legacy_clones_git_and_keeps_its_files(self, tmp_path):
        """A legacy sparse clone's .git must not survive a failed refresh into the upload."""
        wd = tmp_path / "wd"
        existing = wd / CONTEXT
        _write(str(existing / "architecture" / LATEST / "PLATFORM.md"), "# kept\n")
        _write(str(existing / ".git" / "HEAD"), "ref: refs/heads/main\n")
        _write(str(existing / "architecture" / LATEST / ".git"), "gitdir: x\n")
        fakebin = _fakebin(tmp_path)
        _failing_clone(fakebin)

        result = _run(wd, fakebin)

        assert result.returncode == 1
        assert list(existing.rglob(".git")) == []
        assert _tree(existing) == {os.path.join("architecture", LATEST, "PLATFORM.md"): b"# kept\n"}

    def test_the_per_run_temp_dir_is_removed(self, tmp_path):
        wd = tmp_path / "wd"
        wd.mkdir()
        tmpdir = tmp_path / "run-tmp"
        tmpdir.mkdir()
        fakebin = _fakebin(tmp_path)
        _good_clone(fakebin)

        result = _run(wd, fakebin, TMPDIR=str(tmpdir))
        assert result.returncode == 0, result.stderr
        assert os.listdir(tmpdir) == []

        _shim(fakebin, "tar", "exit 1\n")
        result = _run(wd, fakebin, TMPDIR=str(tmpdir))
        assert result.returncode == 1
        assert os.listdir(tmpdir) == []

    def test_skip_bootstrap_short_circuits(self, tmp_path):
        wd = tmp_path / "wd"
        wd.mkdir()
        fakebin = _fakebin(tmp_path)
        _good_clone(fakebin)

        result = _run(wd, fakebin, RFE_SKIP_BOOTSTRAP="1")

        assert result.returncode == 0, result.stderr
        assert "skipping dependency bootstrapping" in result.stdout
        assert not (wd / ".context").exists()
