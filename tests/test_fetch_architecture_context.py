#!/usr/bin/env python3
"""Tests for scripts/fetch-architecture-context.sh.

The checkout is kept in a cache outside the working directory and only its selected
sparse paths are copied into .context/architecture-context, without Git metadata:
fullsend >= 0.58.0 rejects a target checkout containing a nested .git directory before
upload (issue #334).
"""

import os
import stat
import subprocess

import pytest

REPO_ROOT = os.path.join(os.path.dirname(__file__), "..")
SCRIPT = os.path.join(REPO_ROOT, "scripts", "fetch-architecture-context.sh")
LATEST = "rhoai-3.4"


def _write(path, content):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(content)


@pytest.fixture
def cache(tmp_path):
    """A cached architecture-context tree with two versions and one overlay."""
    root = tmp_path / "cache"
    source = root / "architecture-context"
    _write(str(source / "architecture" / LATEST / "PLATFORM.md"), "# platform\n")
    _write(str(source / "architecture" / "rhoai-3.3" / "PLATFORM.md"), "# old\n")
    _write(str(source / "overlays" / "active.yaml"), "status: active\n")
    return root


@pytest.fixture
def wd(tmp_path):
    where = tmp_path / "wd"
    where.mkdir()
    return where


@pytest.fixture
def curl_shim(tmp_path):
    """A curl that serves the GitHub contents listing without the network."""
    fakebin = tmp_path / "fakebin"
    fakebin.mkdir()
    curl = fakebin / "curl"
    listing = '[{"name":"rhoai-3.3"},{"name":"%s"}]' % LATEST
    curl.write_text("#!/bin/sh\nprintf '%s' '" + listing + "'\n")
    curl.chmod(curl.stat().st_mode | stat.S_IEXEC)
    return fakebin


def _run(wd, cache_root, fakebin=None, **extra):
    env = {k: v for k, v in os.environ.items() if k != "RFE_SKIP_BOOTSTRAP"}
    env["RFEC_CONTEXT_CACHE"] = str(cache_root)
    if fakebin is not None:
        env["PATH"] = f"{fakebin}{os.pathsep}{env['PATH']}"
    env.update(extra)
    return subprocess.run(["bash", SCRIPT], capture_output=True, text=True, env=env, cwd=str(wd))


@pytest.fixture
def git_shim(tmp_path, curl_shim):
    """A git that records its calls and creates the sparse tree a clone would provide."""
    log = tmp_path / "git.log"
    git = curl_shim / "git"
    git.write_text(
        "#!/bin/sh\n"
        f'echo "$*" >> "{log}"\n'
        'if [ "$1" = "clone" ]; then\n'
        "  for dest; do :; done\n"
        f'  mkdir -p "$dest/architecture/{LATEST}" "$dest/overlays"\n'
        f'  echo "# platform" > "$dest/architecture/{LATEST}/PLATFORM.md"\n'
        '  echo "status: active" > "$dest/overlays/active.yaml"\n'
        "  exit 0\n"
        "fi\n"
        'if [ "$1" = "-C" ]; then\n'
        '  dir="$2"; shift 2\n'
        '  case "$1" in rev-parse) cd "$dir" && pwd -P ;; esac\n'
        "fi\n"
        "exit 0\n"
    )
    git.chmod(git.stat().st_mode | stat.S_IEXEC)
    return curl_shim, log


def test_copies_sparse_paths_without_git_metadata(wd, cache, curl_shim):
    result = _run(wd, cache, curl_shim)
    assert result.returncode == 0, result.stderr
    ctx = wd / ".context" / "architecture-context"
    assert (ctx / "architecture" / LATEST / "PLATFORM.md").is_file()
    assert (ctx / "overlays" / "active.yaml").is_file()
    assert (ctx / "LATEST_VERSION").read_text().strip() == LATEST
    # Only the detected version is vendored, and no nested checkout is left behind.
    assert not (ctx / "architecture" / "rhoai-3.3").exists()
    assert not (ctx / ".git").exists()
    assert list(ctx.rglob(".git")) == []


def test_replaces_a_stale_vendored_copy(wd, cache, curl_shim):
    stale = wd / ".context" / "architecture-context"
    _write(str(stale / "architecture" / "rhoai-3.3" / "old.md"), "old\n")
    os.makedirs(stale / ".git")

    result = _run(wd, cache, curl_shim)

    assert result.returncode == 0, result.stderr
    assert not (stale / ".git").exists()
    assert not (stale / "architecture" / "rhoai-3.3").exists()
    assert (stale / "architecture" / LATEST / "PLATFORM.md").is_file()


def test_a_source_without_the_detected_version_fails(wd, tmp_path, curl_shim):
    cache = tmp_path / "cache"
    _write(str(cache / "architecture-context" / "architecture" / "rhoai-3.3" / "P.md"), "x\n")

    result = _run(wd, cache, curl_shim)

    assert result.returncode == 1
    assert f"ERROR: Architecture {LATEST} not found" in result.stderr
    assert (
        not (wd / ".context" / "architecture-context").exists()
        or not (wd / ".context" / "architecture-context" / "LATEST_VERSION").exists()
    )


def test_no_source_keeps_an_existing_vendored_tree(wd, tmp_path, curl_shim):
    """Offline with a cache that lacks the version: the tree already vendored is kept."""
    ctx = wd / ".context" / "architecture-context"
    _write(str(ctx / "architecture" / LATEST / "PLATFORM.md"), "# kept\n")
    cache = tmp_path / "stale-cache"
    _write(str(cache / "architecture-context" / "architecture" / "rhoai-3.3" / "P.md"), "x\n")

    result = _run(wd, cache, curl_shim)

    assert result.returncode == 0, result.stderr
    assert "keeping the existing .context/architecture-context as is" in result.stderr
    assert (ctx / "architecture" / LATEST / "PLATFORM.md").read_text() == "# kept\n"
    assert (ctx / "LATEST_VERSION").read_text().strip() == LATEST


def test_skip_bootstrap_short_circuits(wd, tmp_path):
    cache = tmp_path / "cache"
    result = _run(wd, cache, RFE_SKIP_BOOTSTRAP="1")
    assert result.returncode == 0, result.stderr
    assert "skipping dependency bootstrapping" in result.stdout
    assert not (wd / ".context").exists()


def test_a_fresh_run_clones_into_the_cache_not_the_workspace(wd, tmp_path, git_shim):
    """The production path (#334): the clone target is the cache, never .context/."""
    fakebin, log = git_shim
    cache = tmp_path / "fresh-cache"

    result = _run(wd, cache, fakebin)

    assert result.returncode == 0, result.stderr
    calls = log.read_text().splitlines()
    source = cache / "architecture-context"
    assert (
        "clone --depth 1 --filter=blob:none --sparse "
        f"https://github.com/opendatahub-io/architecture-context {source}" in calls
    )
    assert not any(".context" in call for call in calls), calls
    ctx = wd / ".context" / "architecture-context"
    assert (ctx / "architecture" / LATEST / "PLATFORM.md").is_file()
    assert list(ctx.rglob(".git")) == []


def test_a_second_run_reuses_the_cache_and_pulls(wd, tmp_path, git_shim):
    """A cached checkout is refreshed with a pull instead of cloned again."""
    fakebin, log = git_shim
    cache = tmp_path / "fresh-cache"

    assert _run(wd, cache, fakebin).returncode == 0
    assert _run(wd, cache, fakebin).returncode == 0

    calls = log.read_text().splitlines()
    assert sum(1 for call in calls if call.startswith("clone ")) == 1, calls
    assert any(call.endswith(" pull --quiet") for call in calls), calls


def test_refresh_drops_the_cached_checkout(wd, tmp_path, git_shim):
    """RFEC_CONTEXT_REFRESH=1 is the update-deps repair: it forces a new clone."""
    fakebin, log = git_shim
    cache = tmp_path / "fresh-cache"

    assert _run(wd, cache, fakebin).returncode == 0
    assert _run(wd, cache, fakebin, RFEC_CONTEXT_REFRESH="1").returncode == 0

    calls = log.read_text().splitlines()
    assert sum(1 for call in calls if call.startswith("clone ")) == 2, calls


def test_a_nested_git_in_the_cache_is_not_copied(wd, cache, curl_shim):
    """A reused cache may hold a nested checkout under a selected path; its .git must not
    reach the upload target."""
    source = cache / "architecture-context"
    os.makedirs(source / "architecture" / LATEST / ".git")
    os.makedirs(source / "overlays" / ".git")

    result = _run(wd, cache, curl_shim)

    assert result.returncode == 0, result.stderr
    ctx = wd / ".context" / "architecture-context"
    assert (ctx / "architecture" / LATEST / "PLATFORM.md").is_file()
    assert list(ctx.rglob(".git")) == []


def test_a_cache_inside_the_working_directory_is_refused(wd):
    """A relative or dot-prefixed override would put the nested .git back in the target."""
    cache = wd / ".cache"

    result = _run(wd, cache, TARGET_REPO_DIR=str(wd))

    assert result.returncode == 2
    assert "is inside the uploaded checkout" in result.stderr
    assert not cache.exists()


def test_a_symlinked_context_directory_is_refused(wd, cache, curl_shim):
    """`.context -> ..` would make the recursive replace act outside the workspace."""
    os.symlink("..", wd / ".context")

    result = _run(wd, cache, curl_shim)

    assert result.returncode == 1
    assert ".context is a symlink" in result.stderr
