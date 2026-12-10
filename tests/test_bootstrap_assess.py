#!/usr/bin/env python3
"""Tests for scripts/bootstrap.sh --type validation.

Bootstrap is the only gate between "the plugin checkout is complete" and an
agent phase that can never finish. It checks the requested type's own rubric
(pipeline.rubric.path) and scorer agent (pipeline.scorer_agent) for EVERY type,
the rfe pipeline's included. A checkout missing the initiative rubric or the
initiative-scorer agent used to exit 0 here, and the failure surfaced much
later as wait-for-wave returning exit 3 forever with nothing to diagnose.
"""

import os
import re
import shutil
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

import type_registry  # noqa: E402
from pipeline_state import PIPELINE_TYPES  # noqa: E402

REPO_ROOT = os.path.join(os.path.dirname(__file__), "..")
SCRIPT = os.path.join(REPO_ROOT, "scripts", "bootstrap.sh")
SKILLS_DIR = os.path.join(REPO_ROOT, ".claude", "skills")

RFE_RUBRIC = "skills/assess-rfe/scripts/agent_prompt.md"
INITIATIVE_RUBRIC = "skills/assess-initiative/scripts/agent_prompt.md"
# The registered Initiative type: the sole member of the `initiative` family (AISDLC-851);
# `bash scripts/bootstrap.sh --type initiative` is the family alias (the autofixer's spelling).
MEMBER = "initiative-rhaistrat"
# The reference type family (tests/fixtures/type-families): brief/ is the family, brief-acme/
# and brief-globex/ its members; the family file holds the rubric block and scorer_agent line.
FAMILIES_ROOT = os.path.join(REPO_ROOT, "tests", "fixtures", "type-families")
FAMILY_RUBRIC = ".claude/skills/rfe-review/prompts/review-agent.md"  # brief pipeline.rubric.path
SKIP_LINE = "RFE_SKIP_BOOTSTRAP set - skipping dependency bootstrapping step\n"


def _touch(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write("# stub\n")


@pytest.fixture
def fake_checkout(tmp_path):
    """A working dir with a pre-existing .context/assess-rfe.

    Under the per-run fetch (#334) a run that uses this tree is the offline case: it
    keeps the tree, warns and continues. The runs are pointed at a nonexistent origin
    (OFFLINE_REPO), so these tests never touch the network.
    """
    ctx = tmp_path / ".context" / "assess-rfe"
    os.makedirs(ctx)
    orig = os.getcwd()
    os.chdir(tmp_path)
    yield ctx
    os.chdir(orig)


@pytest.fixture
def in_tmp(tmp_path):
    """Run from an empty temp directory and restore the caller's cwd afterwards."""
    orig = os.getcwd()
    os.chdir(tmp_path)
    yield tmp_path
    os.chdir(orig)


# An origin that cannot be reached: a run pointed here never touches the network and is
# the offline case (keep the existing tree, warn and continue).
OFFLINE_REPO = "file:///nonexistent/assess-rfe"


def _env_no_skip():
    env = {k: v for k, v in os.environ.items() if k not in ("ASSESS_RFE_REF", "RFE_SKIP_BOOTSTRAP")}
    env["ASSESS_RFE_REPO"] = OFFLINE_REPO
    return env


def _run(*args):
    result = subprocess.run(
        ["bash", SCRIPT, *args], capture_output=True, text=True, env=_env_no_skip()
    )
    return result.stdout, result.stderr, result.returncode


def _add_rfe_assets(ctx):
    # The rfe pipeline's own assets: its rubric and its scorer agent (pipeline.scorer_agent),
    # both checked by the bootstrap for the requested type.
    _touch(str(ctx / RFE_RUBRIC))
    _touch(str(ctx / "agents" / "rfe-scorer.md"))


def _add_initiative_assets(ctx, rubric=True, agent=True):
    if rubric:
        _touch(str(ctx / INITIATIVE_RUBRIC))
    if agent:
        _touch(str(ctx / "agents" / "initiative-scorer.md"))


class TestTypeValidation:
    def test_rfe_default_passes_without_initiative_assets(self, fake_checkout):
        """The RFE path must not start failing over an asset it never uses."""
        _add_rfe_assets(fake_checkout)

        _, stderr, rc = _run()
        assert rc == 0, stderr

    def test_rfe_fails_when_scorer_agent_missing(self, fake_checkout):
        """The gate is every type's, the rfe pipeline's included: its rubric alone does not
        let the bootstrap exit 0 when agents/rfe-scorer.md is absent."""
        _touch(str(fake_checkout / RFE_RUBRIC))

        _, stderr, rc = _run()
        assert rc == 1
        assert (
            "ERROR: Agent definition .claude/agents/rfe-scorer.md not installed by bootstrap"
        ) in stderr
        assert "The rfe assess agent launches with subagent_type: rfe-scorer;" in stderr
        assert "ASSESS phase never completes" in stderr

    @pytest.mark.parametrize("spelling", ["initiative", MEMBER])
    def test_initiative_fails_when_rubric_missing(self, fake_checkout, spelling):
        """The exact upstream state today: RFE rubric present, initiative absent — under the
        family alias (the autofixer's spelling) and the member's own name alike."""
        _add_rfe_assets(fake_checkout)

        _, stderr, rc = _run("--type", spelling)
        assert rc == 1
        assert "assess-initiative" in stderr
        assert "ASSESS_RFE_REPO" in stderr

    def test_initiative_fails_when_scorer_agent_missing(self, fake_checkout):
        """Rubric alone is not enough — the assess agent needs the subagent type."""
        _add_rfe_assets(fake_checkout)
        _add_initiative_assets(fake_checkout, agent=False)

        _, stderr, rc = _run("--type", "initiative")
        assert rc == 1
        assert "initiative-scorer" in stderr

    @pytest.mark.parametrize("spelling", ["initiative", MEMBER])
    def test_initiative_passes_with_full_checkout(self, fake_checkout, spelling):
        _add_rfe_assets(fake_checkout)
        _add_initiative_assets(fake_checkout)

        _, stderr, rc = _run("--type", spelling)
        assert rc == 0, stderr

    def test_equals_form_accepted(self, fake_checkout):
        _add_rfe_assets(fake_checkout)

        _, stderr, rc = _run("--type=initiative")
        assert rc == 1, stderr
        assert "assess-initiative" in stderr

    def test_unknown_type_rejected_with_the_registered_list(self, fake_checkout):
        """The names come from `type_registry.py list` (design §5 rung 1): the paper epic
        descriptor is not registered, so it is refused with the list that is."""
        _add_rfe_assets(fake_checkout)

        _, stderr, rc = _run("--type", "epic")
        assert rc == 2
        assert stderr == (
            "ERROR: unknown --type 'epic' (registered types: rfe, initiative-rhaistrat, "
            "react-shopping-cart)\n"
        )

    def test_unknown_type_rejected_before_skip_bootstrap(self, fake_checkout):
        """Validation stays ahead of the RFE_SKIP_BOOTSTRAP short-circuit."""
        env = {**os.environ, "RFE_SKIP_BOOTSTRAP": "1"}
        result = subprocess.run(
            ["bash", SCRIPT, "--type", "bogus"], capture_output=True, text=True, env=env
        )
        assert result.returncode == 2
        assert f"registered types: rfe, {MEMBER}, react-shopping-cart" in result.stderr
        assert result.stdout == ""

    @pytest.mark.parametrize("value", ["-h", "--help"])
    def test_an_option_shaped_type_value_is_unknown_not_help(self, value):
        """`--type -h`: the value reaches `type_registry.py canonical -- <value>` behind `--`,
        so argparse never answers with its help text; the script refuses it as an unknown
        type, with nothing on stdout."""
        env = {**os.environ, "RFE_SKIP_BOOTSTRAP": "1"}
        result = subprocess.run(
            ["bash", SCRIPT, "--type", value], capture_output=True, text=True, env=env
        )
        assert result.returncode == 2
        assert result.stdout == ""
        assert result.stderr == (
            f"ERROR: unknown --type '{value}' (registered types: rfe, initiative-rhaistrat, "
            "react-shopping-cart)\n"
        )

    def test_drop_in_type_is_accepted(self, fake_checkout, drop_in_root):
        """A type the registry enumerates (here through the RFE_CREATOR_EXTRA_TYPES seam,
        allowlisted so a CI run honours it too) passes without editing the script."""
        root = drop_in_root.memo()
        env = {
            **os.environ,
            "RFE_CREATOR_EXTRA_TYPES": root,
            "RFE_CREATOR_EXTRA_TYPES_ALLOWLIST": root,
            "RFE_SKIP_BOOTSTRAP": "1",
        }
        result = subprocess.run(
            ["bash", SCRIPT, "--type", "memo"], capture_output=True, text=True, env=env
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout == "RFE_SKIP_BOOTSTRAP set - skipping dependency bootstrapping step\n"
        result = subprocess.run(
            ["bash", SCRIPT, "--type", "bogus"], capture_output=True, text=True, env=env
        )
        assert result.returncode == 2
        assert (
            "(registered types: rfe, initiative-rhaistrat, memo, react-shopping-cart)"
            in result.stderr
        )

    @staticmethod
    def _env_with_python3(shim_dir):
        env = {**os.environ, "PATH": f"{shim_dir}{os.pathsep}{os.environ['PATH']}"}
        env["RFE_SKIP_BOOTSTRAP"] = "1"
        env.pop("PYTHONPATH", None)
        return env

    def test_unreadable_registry_falls_back_to_the_shipped_root(self, fake_checkout, tmp_path):
        """This script is the dependency bootstrap, so it cannot require a working registry:
        when `type_registry.py list` fails the names come from types/<name>/type.yaml (rfe
        first, as `list` prints them), the registry's stderr is not shown, and a registered
        --type behaves exactly as before PR-3a."""
        fakebin = tmp_path / "fakebin"
        fakebin.mkdir()
        fake_python = fakebin / "python3"
        fake_python.write_text("#!/bin/sh\necho 'ERROR: fake registry failure' >&2\nexit 1\n")
        fake_python.chmod(0o755)
        env = self._env_with_python3(fakebin)
        result = subprocess.run(
            ["bash", SCRIPT, "--type", "initiative"], capture_output=True, text=True, env=env
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout == "RFE_SKIP_BOOTSTRAP set - skipping dependency bootstrapping step\n"
        assert result.stderr == ""
        result = subprocess.run(
            ["bash", SCRIPT, "--type", "bogus"], capture_output=True, text=True, env=env
        )
        assert result.returncode == 2
        assert result.stderr == (
            "ERROR: unknown --type 'bogus' (registered types: rfe, initiative-rhaistrat, "
            "react-shopping-cart)\n"
        )

    def test_python_without_yaml_still_validates_the_type(self, fake_checkout, tmp_path):
        """The interactive first run: PyYAML is not installed yet (site-packages disabled
        stands in for that), and `--type rfe` must still exit 0 under RFE_SKIP_BOOTSTRAP."""
        fakebin = tmp_path / "fakebin"
        fakebin.mkdir()
        shim = fakebin / "python3"
        shim.write_text(f'#!/bin/sh\nexec "{sys.executable}" -S "$@"\n')
        shim.chmod(0o755)
        env = self._env_with_python3(fakebin)
        probe = subprocess.run(
            ["python3", "-c", "import yaml"], capture_output=True, text=True, env=env
        )
        if probe.returncode == 0:
            pytest.skip("this interpreter imports yaml even without site-packages")
        result = subprocess.run(
            ["bash", SCRIPT, "--type", "rfe"], capture_output=True, text=True, env=env
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout == "RFE_SKIP_BOOTSTRAP set - skipping dependency bootstrapping step\n"
        assert result.stderr == ""
        result = subprocess.run(
            ["bash", SCRIPT, "--type", "epic"], capture_output=True, text=True, env=env
        )
        assert result.returncode == 2
        assert result.stderr == (
            "ERROR: unknown --type 'epic' (registered types: rfe, initiative-rhaistrat, "
            "react-shopping-cart)\n"
        )

    def test_unreadable_registry_without_a_types_root_exits_2(self, fake_checkout, tmp_path):
        """Both sources gone — the script copied away from the repo, so neither
        <scripts>/type_registry.py nor <scripts>/../types exists — is the one fatal case."""
        stray = tmp_path / "stray" / "scripts"
        stray.mkdir(parents=True)
        copied = stray / "bootstrap.sh"
        shutil.copy(SCRIPT, copied)
        env = {**os.environ, "RFE_SKIP_BOOTSTRAP": "1"}
        result = subprocess.run(
            ["bash", str(copied), "--type", "rfe"], capture_output=True, text=True, env=env
        )
        assert result.returncode == 2
        assert result.stdout == ""
        assert result.stderr.startswith("ERROR: could not read the type registry")
        assert "holds no <name>/type.yaml" in result.stderr

    def test_unknown_argument_rejected(self, fake_checkout):
        _add_rfe_assets(fake_checkout)

        _, stderr, rc = _run("--initiative")
        assert rc == 2
        assert "unknown argument" in stderr

    def test_skip_bootstrap_still_short_circuits(self, fake_checkout):
        """RFE_SKIP_BOOTSTRAP wins over validation — offline runs stay possible."""
        env = {**os.environ, "RFE_SKIP_BOOTSTRAP": "1"}
        result = subprocess.run(
            ["bash", SCRIPT, "--type", "initiative"],
            capture_output=True,
            text=True,
            env=env,
        )
        assert result.returncode == 0


class TestLayout:
    """The working directory as the plugin root (PR-5d, design §3.5.1). Every body, prompt,
    typed file and pipeline command is cwd-relative; when the working directory is not the
    plugin checkout — the eval harness's run directory, a marketplace install's project — the
    bootstrap links the plugin's scripts/ and types/ into it. `--layout` does only that and
    exits, so a skill can call it through its own plugin-relative path before anything
    relative. A different entry of the same name is a refusal (exit 3), never a fallback;
    the skip mode links nothing; inside a git repository the
    links, tmp/ and the vendored set go to the repository's info/exclude (best effort)."""

    @staticmethod
    def _plugin(name):
        return os.path.realpath(os.path.join(REPO_ROOT, name))

    @staticmethod
    def _layout(*args, env=None):
        return subprocess.run(
            ["bash", SCRIPT, "--layout", *args],
            capture_output=True,
            text=True,
            env=env or _env_no_skip(),
        )

    def _assert_linked(self, where, stdout):
        for name in ("scripts", "types"):
            link = os.path.join(where, name)
            assert os.path.islink(link), name
            assert os.path.realpath(link) == self._plugin(name), name
            line = f"{name}/ -> {self._plugin(name)} (linked into the working directory)"
            assert line in stdout.splitlines(), (name, stdout)
        assert os.path.isfile(os.path.join(where, "types", "rfe", "dimensions", "feasibility.md"))
        assert os.path.isfile(os.path.join(where, "scripts", "type_registry.py"))

    @staticmethod
    def _exclude_lines(repo):
        path = os.path.join(repo, ".git", "info", "exclude")
        with open(path) as f:
            return f.read().splitlines()

    def test_full_run_links_scripts_and_types_into_a_working_directory_without_them(
        self, fake_checkout, tmp_path
    ):
        _add_rfe_assets(fake_checkout)
        stdout, stderr, rc = _run()
        assert rc == 0, stderr
        self._assert_linked(tmp_path, stdout)
        # the launch block rendered from that directory is the relative one, through the links
        block = subprocess.run(
            [sys.executable, "scripts/type_registry.py", "launch-vars", "rfe", "review"],
            capture_output=True,
            text=True,
            cwd=tmp_path,
            check=True,
        ).stdout.splitlines()
        assert "DIMENSION_FEASIBILITY_PROMPT=types/rfe/dimensions/feasibility.md" in block
        assert "BOOTSTRAP=bash scripts/bootstrap.sh --type rfe" in block
        assert not [ln for ln in block if "=/" in ln]
        # a second run keeps the links and says nothing more about them
        stdout, stderr, rc = _run()
        assert rc == 0, stderr
        assert "-> " not in stdout

    def test_layout_mode_links_excludes_and_exits_without_vendoring(self, in_tmp):
        subprocess.run(["git", "init", "-q", str(in_tmp)], check=True)
        result = self._layout()
        assert result.returncode == 0, result.stderr
        self._assert_linked(in_tmp, result.stdout)
        assert not os.path.exists(os.path.join(in_tmp, ".context"))
        lines = self._exclude_lines(in_tmp)
        for entry in ("/scripts", "/types", "/tmp/"):
            assert entry in lines, (entry, lines)
        assert "git: excluded /scripts /types /tmp/ in" in result.stdout
        # idempotent and silent the second time: no link line, no exclude line, no duplicate entry
        again = self._layout()
        assert again.returncode == 0 and again.stdout == "", again
        assert self._exclude_lines(in_tmp) == lines

    def test_layout_mode_ignores_the_skip_variable(self, in_tmp):
        env = {**os.environ, "RFE_SKIP_BOOTSTRAP": "1"}
        result = self._layout(env=env)
        assert result.returncode == 0, result.stderr
        assert os.path.islink(os.path.join(in_tmp, "scripts"))
        assert "skipping dependency bootstrapping" not in result.stdout

    def test_layout_runs_after_type_validation(self, in_tmp):
        result = self._layout("--type", "epic")
        assert result.returncode == 2, result
        assert "unknown --type 'epic'" in result.stderr
        assert not os.path.lexists(os.path.join(in_tmp, "scripts"))
        assert not os.path.lexists(os.path.join(in_tmp, "types"))
        result = subprocess.run(
            ["bash", SCRIPT, "--type"],
            capture_output=True,
            text=True,
            env=_env_no_skip(),
            timeout=10,
        )
        assert result.returncode == 2 and "--type needs a value" in result.stderr

    @pytest.mark.parametrize("name", ["scripts", "types"])
    def test_a_foreign_entry_is_refused_not_replaced(self, fake_checkout, tmp_path, name):
        _add_rfe_assets(fake_checkout)
        os.makedirs(os.path.join(tmp_path, name))
        _touch(os.path.join(tmp_path, name, "marker"))
        stdout, stderr, rc = _run()
        assert rc == 3, (stdout, stderr)
        assert f"{tmp_path.resolve()}/{name} exists and is not the plugin's {name}/" in stderr
        assert "without its own" in stderr
        assert not os.path.islink(os.path.join(tmp_path, name))
        assert os.path.isfile(os.path.join(tmp_path, name, "marker"))
        other = "types" if name == "scripts" else "scripts"
        assert not os.path.lexists(os.path.join(tmp_path, other)), "linked before the refusal"
        assert "-> " not in stdout

    def test_a_link_to_the_plugin_is_accepted_a_link_elsewhere_refused(self, in_tmp):
        os.symlink(self._plugin("scripts"), os.path.join(in_tmp, "scripts"))
        result = self._layout()
        assert result.returncode == 0, result.stderr
        assert "types/ ->" in result.stdout and "scripts/ ->" not in result.stdout
        os.unlink(os.path.join(in_tmp, "types"))
        os.makedirs(os.path.join(in_tmp, "elsewhere"))
        os.symlink(os.path.join(in_tmp, "elsewhere"), os.path.join(in_tmp, "types"))
        result = self._layout()
        assert result.returncode == 3
        assert "is a link to something else" in result.stderr

    def test_git_exclude_lists_the_links_tmp_and_the_vendored_set_best_effort(
        self, fake_checkout, tmp_path
    ):
        _add_rfe_assets(fake_checkout)
        subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
        # a user pattern without a trailing newline must survive intact
        with open(os.path.join(tmp_path, ".git", "info", "exclude"), "w") as f:
            f.write("/foo")
        stdout, stderr, rc = _run()
        assert rc == 0, stderr
        lines = self._exclude_lines(tmp_path)
        assert lines[0] == "/foo", lines
        for entry in ("/scripts", "/types", "/tmp/", "/.context/", "/.claude/skills/assess-rfe/"):
            assert entry in lines, (entry, lines)
        assert "git: excluded" in stdout
        # idempotent: nothing is appended twice
        stdout, stderr, rc = _run()
        assert rc == 0, stderr
        assert self._exclude_lines(tmp_path) == lines
        assert "git: excluded" not in stdout
        # unwritable exclude file (Codex protects .git under the workspace): a note, not a failure
        exclude = os.path.join(tmp_path, ".git", "info", "exclude")
        os.remove(exclude)
        os.makedirs(exclude)  # a directory where the file should be: the append fails
        stdout, stderr, rc = _run()
        assert rc == 0, stderr
        assert "NOTE: could not write" in stdout and "/scripts" in stdout

    def test_an_existing_tmp_directory_is_left_out_of_the_excludes(self, in_tmp):
        """CodeRabbit on #205: a project that already uses tmp/ must not have its untracked
        files hidden by a wholesale /tmp/ exclusion — the entry is skipped with a note, and
        silently when git already ignores the directory."""
        subprocess.run(["git", "init", "-q", str(in_tmp)], check=True)
        os.makedirs(os.path.join(in_tmp, "tmp"))
        with open(os.path.join(in_tmp, "tmp", "theirs.txt"), "w") as f:
            f.write("project file\n")
        result = self._layout()
        assert result.returncode == 0, result.stderr
        lines = self._exclude_lines(in_tmp)
        assert "/scripts" in lines and "/types" in lines, lines
        assert "/tmp/" not in lines, lines
        assert "git: excluded /scripts /types in" in result.stdout, result.stdout
        assert "NOTE: tmp/ already exists here" in result.stdout, result.stdout
        status = subprocess.run(
            ["git", "status", "--porcelain"],
            capture_output=True,
            text=True,
            cwd=in_tmp,
            check=True,
        ).stdout
        assert "?? tmp/" in status, status
        # the project's own ignore rule covers it: nothing to add, nothing to say
        with open(os.path.join(in_tmp, ".gitignore"), "w") as f:
            f.write("tmp/\n")
        again = self._layout()
        assert again.returncode == 0 and again.stdout == "", again
        assert self._exclude_lines(in_tmp) == lines

    def test_exclude_entries_are_anchored_from_a_subdirectory(self, tmp_path):
        subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
        sub = tmp_path / "sub"
        sub.mkdir()
        orig = os.getcwd()
        os.chdir(sub)
        try:
            result = self._layout()
        finally:
            os.chdir(orig)
        assert result.returncode == 0, result.stderr
        self._assert_linked(sub, result.stdout)
        lines = self._exclude_lines(tmp_path)
        for entry in ("/sub/scripts", "/sub/types", "/sub/tmp/"):
            assert entry in lines, (entry, lines)
        status = subprocess.run(
            ["git", "status", "--porcelain"],
            capture_output=True,
            text=True,
            cwd=tmp_path,
            check=True,
        ).stdout
        assert status == "", status

    def test_exclude_goes_to_the_common_dir_in_a_linked_worktree(self, tmp_path):
        main = tmp_path / "main"
        subprocess.run(["git", "init", "-q", str(main)], check=True)
        env = {
            **os.environ,
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@x",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@x",
        }
        subprocess.run(
            ["git", "-C", str(main), "commit", "-q", "--allow-empty", "-m", "i"],
            check=True,
            env=env,
        )
        wt = tmp_path / "wt"
        subprocess.run(
            ["git", "-C", str(main), "worktree", "add", "-q", str(wt), "-b", "wt"], check=True
        )
        orig = os.getcwd()
        os.chdir(wt)
        try:
            result = self._layout()
        finally:
            os.chdir(orig)
        assert result.returncode == 0, result.stderr
        self._assert_linked(wt, result.stdout)
        status = subprocess.run(
            ["git", "status", "--porcelain"], capture_output=True, text=True, cwd=wt, check=True
        ).stdout
        assert status == "", status
        assert os.path.isfile(os.path.join(main, ".git", "info", "exclude"))

    def test_a_link_that_cannot_be_made_is_an_error(self, in_tmp):
        if os.geteuid() == 0:
            pytest.skip("root ignores directory modes")
        os.chmod(in_tmp, 0o555)
        try:
            result = self._layout()
        finally:
            os.chmod(in_tmp, 0o755)
        assert result.returncode == 3, result
        assert "could not link" in result.stderr
        assert not os.path.lexists(os.path.join(in_tmp, "scripts"))

    def test_checkout_cwd_is_a_no_op(self):
        result = subprocess.run(
            ["bash", "scripts/bootstrap.sh", "--layout"],
            capture_output=True,
            text=True,
            cwd=REPO_ROOT,
            env=_env_no_skip(),
        )
        assert result.returncode == 0 and result.stdout == "", result
        assert not os.path.islink(os.path.join(REPO_ROOT, "scripts"))

    def test_skip_bootstrap_links_nothing(self, fake_checkout, tmp_path):
        _add_rfe_assets(fake_checkout)
        env = {**os.environ, "RFE_SKIP_BOOTSTRAP": "1"}
        result = subprocess.run(["bash", SCRIPT], capture_output=True, text=True, env=env)
        assert result.returncode == 0, result.stderr
        assert not os.path.lexists(os.path.join(tmp_path, "types"))
        assert not os.path.lexists(os.path.join(tmp_path, "scripts"))


class TestPathsMatchPipelineRegistry:
    """The shell script checks the paths PIPELINE_TYPES already owns, read from the same
    descriptor fields (pipeline.rubric.path, pipeline.scorer_agent) through the registry.

    Silent divergence is the failure mode: if the rubric moved in the registry but the
    bootstrap kept a literal, it would validate a path nothing reads.
    """

    def _script_text(self):
        with open(SCRIPT) as f:
            return f.read()

    def test_rfe_rubric_matches_registry(self):
        assert PIPELINE_TYPES["rfe"]["rubric_path"].endswith(RFE_RUBRIC)
        assert RFE_RUBRIC in self._script_text()

    def test_every_type_rubric_is_read_from_the_registry(self):
        text = self._script_text()
        assert 'get "$PIPELINE_TYPE" pipeline.rubric.path' in text
        assert "INITIATIVE_RUBRIC" not in text, "no per-type literal: the descriptor owns the path"
        for name, cfg in PIPELINE_TYPES.items():
            desc = type_registry.load().get(name)
            assert (
                cfg["rubric_path"]
                == f"{type_registry.CONTEXT_DIR}/{desc.get('pipeline.rubric.path')}"
            )
        assert PIPELINE_TYPES[MEMBER]["rubric_path"].endswith(INITIATIVE_RUBRIC)

    def test_every_type_scorer_agent_is_read_from_the_registry(self):
        text = self._script_text()
        assert 'get "$PIPELINE_TYPE" pipeline.scorer_agent' in text
        assert "INITIATIVE_AGENT" not in text, "no per-type literal: the descriptor owns the agent"
        for name, cfg in PIPELINE_TYPES.items():
            desc = type_registry.load().get(name)
            assert cfg["scorer_type"] == desc.get("pipeline.scorer_agent")
        assert PIPELINE_TYPES[MEMBER]["scorer_type"] == "initiative-scorer"


class TestCallersDeclareType:
    """A skill that forgets the flag silently loses the gate. Since PR-5b the callers are the
    generic bodies and the typed split prompt, rendered per type with the launch block: every
    bootstrap call they render must carry --type <t> (the legacy per-type bodies went in
    PR-5c; the rfe.* names are shims that bootstrap nothing themselves)."""

    GENERIC_CALLERS = ("rfe-create", "rfe-review", "rfe-auto-fix", "rfe-speedrun")

    def _desc(self, t):
        return type_registry.load(extra_roots=[], env={}).get(t)

    def _surfaces(self, t):
        """(repo-relative file, stage) of every generic surface that bootstraps for type t."""
        for name in self.GENERIC_CALLERS:
            yield f".claude/skills/{name}/SKILL.md", name.split("-", 1)[1]
        yield self._desc(t).get("pipeline.prompts.split_rules"), "split"

    def _rendered(self, t, rel, stage):
        with open(os.path.join(REPO_ROOT, rel)) as f:
            text = f.read()
        for key, value in type_registry.launch_vars(self._desc(t), stage):
            text = text.replace("{" + key + "}", value)
        return text

    # The one literal bootstrap call a generic body carries (PR-5d): the layout guard, run
    # through the skill's own plugin-relative path when the working directory has no
    # scripts/ — a marketplace install. It takes no type (the layout is type-independent),
    # so it is exempt from the --type rule below and pinned separately.
    LAYOUT_GUARD = 'bash "${CLAUDE_SKILL_DIR}/../../../scripts/bootstrap.sh" --layout'
    GENERIC_BODIES = (
        "rfe-create",
        "rfe-review",
        "rfe-split",
        "rfe-submit",
        "rfe-auto-fix",
        "rfe-speedrun",
    )
    # update-deps runs the bootstrap directly, so it opens with the same guard
    GUARDED_BODIES = GENERIC_BODIES + ("rfe-creator.update-deps",)

    @classmethod
    def _bootstrap_lines_in(cls, text):
        return [
            ln
            for ln in text.splitlines()
            if re.search(r"bash .*bootstrap\.sh", ln) and cls.LAYOUT_GUARD not in ln
        ]

    @pytest.mark.parametrize("t", sorted(PIPELINE_TYPES))
    def test_every_generic_caller_passes_the_resolved_type(self, t):
        seen = []
        for rel, stage in self._surfaces(t):
            for line in self._bootstrap_lines_in(self._rendered(t, rel, stage)):
                seen.append((rel, line.strip()))
                assert f"--type {t}" in line, f"{rel} rendered for {t}: {line.strip()}"
        assert len(seen) >= len(self.GENERIC_CALLERS) + 1, seen

    @pytest.mark.parametrize("t", sorted(PIPELINE_TYPES))
    def test_the_launch_block_is_the_only_bootstrap_site(self, t):
        """No generic body or typed prompt hand-writes the command: every bootstrap call is
        the BOOTSTRAP launch var, which carries the type — a body cannot drop the flag. The
        layout guard is the one literal exception, and it is the same string everywhere."""
        block = dict(type_registry.launch_vars(self._desc(t), "review"))
        assert block["BOOTSTRAP"] == f"bash scripts/bootstrap.sh --type {t}"
        for rel, _ in self._surfaces(t):
            with open(os.path.join(REPO_ROOT, rel)) as f:
                raw = f.read()
            literal = [ln for ln in raw.splitlines() if re.search(r"bash .*bootstrap\.sh", ln)]
            assert all(self.LAYOUT_GUARD in ln for ln in literal), (rel, literal)
            assert "{BOOTSTRAP}" in raw, rel

    def test_every_generic_body_opens_with_the_layout_guard(self):
        """PR-5d: each of the six generic bodies carries the guard exactly once, before its
        first relative command, so a marketplace install (no scripts/ in the cwd) links the
        plugin's scripts/ and types/ in and then runs every command as written. The guard
        walks up from the skill directory — no committed symlink, which a Fullsend remote
        tree fetch would reject — and names the host-neutral rule for hosts that do not
        substitute the variable."""
        for name in self.GUARDED_BODIES:
            with open(os.path.join(SKILLS_DIR, name, "SKILL.md")) as f:
                text = f.read()
            assert text.count(self.LAYOUT_GUARD) == 1, name
            guard_at = text.index(self.LAYOUT_GUARD)
            first_command = re.search(r"^(python3|bash) scripts/|^rm -rf", text, re.M)
            assert first_command and guard_at < first_command.start(), name
            assert "reaches you unsubstituted" in text, name
            assert "on any nonzero exit stop and show its message" in text, name
            assert "exit 3 means the directory already carries its own" in text, name
            # The condition is the skill directory's location, not a filename: a directory
            # that carries its own scripts/bootstrap.sh still gets the plugin's refusal
            # (CodeRabbit on #205). It is decidable from values the model already has (#248):
            # "the working directory is the skill directory's third parent" made it compare
            # a path it had not computed, so a checkout ran the call to be safe.
            assert self.LAYOUT_SKIP in text, name
            assert "types/_schema/type.schema.json" in self._layout_paragraph(text), name
            assert "Unless the working directory is that root" not in text, name
            assert "scripts/bootstrap.sh` is not in the working directory" not in text, name

    # The skip condition every guarded body opens with (#248): in a checkout the skill
    # directory is <cwd>/.claude/skills/<name>; in a marketplace install it is under the
    # plugin cache, outside the project, so the call still runs there exactly once. The
    # eval harness symlinks the checkout's .claude/skills/ into its run directory without
    # types/, so "under .claude/skills/" alone would skip the call there; the condition
    # also requires this plugin's own types/_schema/type.schema.json in the working
    # directory, so the run directory (and a project with a foreign scripts/ or types/)
    # still reaches the bootstrap.
    LAYOUT_SKIP = (
        "**Layout check.** Skip it only when `${CLAUDE_SKILL_DIR}` is under the working "
        "directory's `.claude/skills/` and the working directory has "
        "`types/_schema/type.schema.json` (a checkout). Otherwise run once"
    )

    @classmethod
    def _layout_paragraph(cls, text):
        """The layout check, from its bold lead-in to the end of the paragraph that follows
        the guard's code block."""
        start = text.index("**Layout check.**")
        end = text.index("Every command below then runs exactly as written.", start)
        return text[start:end]

    def test_the_layout_paragraph_is_the_same_in_every_guarded_body(self):
        """#248: the seven bodies carry one layout paragraph, word for word, so the skip
        condition cannot drift in one body again."""
        paragraphs = {}
        for name in self.GUARDED_BODIES:
            with open(os.path.join(SKILLS_DIR, name, "SKILL.md")) as f:
                paragraphs[name] = self._layout_paragraph(f.read())
        assert len(paragraphs) == 7, sorted(paragraphs)
        reference = paragraphs["rfe-create"]
        assert reference.startswith(self.LAYOUT_SKIP), reference
        assert self.LAYOUT_GUARD in reference, reference
        drifted = sorted(name for name, p in paragraphs.items() if p != reference)
        assert drifted == [], drifted

    def test_no_committed_symlinks(self):
        """No symlink is committed anywhere in the repository except the CLAUDE.md alias that
        predates this series: a Fullsend remote tree fetch rejects symlinks, and PR-5d's layout
        is made at runtime, in the working directory, not in the tree."""
        probe = subprocess.run(
            ["git", "rev-parse", "--is-inside-work-tree"],
            capture_output=True,
            text=True,
            cwd=REPO_ROOT,
        )
        if probe.returncode != 0:
            pytest.skip("not a git checkout")
        out = subprocess.run(
            ["git", "ls-files", "-s"], capture_output=True, text=True, cwd=REPO_ROOT, check=True
        ).stdout
        links = sorted(ln.split("\t", 1)[1] for ln in out.splitlines() if ln.startswith("120000"))
        assert links == ["CLAUDE.md"], links

    def test_no_skill_outside_the_generic_callers_bootstraps(self):
        """The compat shims (rfe.*) and every other skill body hand-write no bootstrap call:
        the launch block is the only site (PR-5c — the per-type callers are gone), plus the
        layout guard in the six generic bodies (PR-5d)."""
        offenders = []
        for dirpath, _, filenames in os.walk(SKILLS_DIR):
            for name in filenames:
                path = os.path.join(dirpath, name)
                rel = os.path.relpath(path, REPO_ROOT)
                if not name.endswith(".md") or rel.split("/")[2] in self.GENERIC_BODIES:
                    continue
                with open(path) as f:
                    lines = [ln for ln in f if re.search(r"bash .*bootstrap\.sh", ln)]
                # the layout guard may appear anywhere (the compat shims carry it too, so the
                # alias path lays the directory out before reading the generic body)
                if any(self.LAYOUT_GUARD not in ln for ln in lines):
                    offenders.append(rel)
        assert offenders == [".claude/skills/rfe-creator.update-deps/SKILL.md"], offenders

    def test_pipeline_setup_phase_is_type_aware(self):
        """The pipeline is where a missed gate becomes an unbounded wait-for-wave spin."""
        from pipeline_state import _build_phase_config

        for ptype in PIPELINE_TYPES:
            setup = _build_phase_config(ptype)["SETUP"]
            # SETUP runs its bootstrap steps as a concurrent "commands" list.
            commands = setup.get("commands") or [setup["command"]]
            assert any(f"bootstrap.sh --type {ptype}" in c for c in commands)


class TestRubricPin:
    """The checkout sits at the descriptor's pipeline.rubric.ref (design §7.3 / Q9) unless
    ASSESS_RFE_REF overrides it, and the script verifies where it landed."""

    @staticmethod
    def _git(repo, *args):
        return subprocess.run(
            ["git", "-C", str(repo), *args], capture_output=True, text=True, check=True
        ).stdout.strip()

    @staticmethod
    def _marker(workdir):
        """The revision bootstrap recorded beside the vendored tree (#334)."""
        return (workdir / ".context" / "assess-rfe.commit").read_text().strip()

    @staticmethod
    def _checkout_heads(workdir):
        """Every .git under .context/ — the upload rejects a checkout that has one."""
        return list((workdir / ".context").rglob(".git"))

    @pytest.fixture
    def assess_repo(self, tmp_path):
        """A local assess-rfe stand-in with two commits; returns (url, first_sha, second_sha)."""
        repo = tmp_path / "assess-rfe-origin"
        repo.mkdir()
        subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
        env_args = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
        _touch(str(repo / RFE_RUBRIC))
        _touch(str(repo / "agents" / "rfe-scorer.md"))
        _touch(str(repo / "skills" / "export-rubric" / "scripts" / "export_rubric.py"))
        subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
        subprocess.run(["git", "-C", str(repo), *env_args, "commit", "-q", "-m", "one"], check=True)
        first = self._git(repo, "rev-parse", "HEAD")
        with open(repo / RFE_RUBRIC, "a") as f:
            f.write("second\n")
        subprocess.run(
            ["git", "-C", str(repo), *env_args, "commit", "-q", "-am", "two"], check=True
        )
        second = self._git(repo, "rev-parse", "HEAD")
        return f"file://{repo}", first, second

    @pytest.fixture
    def workdir(self, tmp_path):
        wd = tmp_path / "wd"
        wd.mkdir()
        orig = os.getcwd()
        os.chdir(wd)
        yield wd
        os.chdir(orig)

    def _env(self, drop_in_root, repo_url, pin, descriptor_repo=None, **extra):
        """The bootstrap's environment for a drop-in `memo` type pinned at ``pin``. By default
        the clone URL comes from ASSESS_RFE_REPO=``repo_url``; with ``descriptor_repo`` the
        descriptor names the repository instead and the env override is left unset."""
        from conftest import MEMO_OVERRIDES

        overrides = {**MEMO_OVERRIDES, "pipeline.rubric.ref": pin}
        if descriptor_repo is not None:
            overrides["pipeline.rubric.repo"] = descriptor_repo
        root = drop_in_root.add("memo", overrides=overrides)
        env = {
            k: v
            for k, v in os.environ.items()
            if k not in ("ASSESS_RFE_REF", "ASSESS_RFE_REPO", "RFE_SKIP_BOOTSTRAP")
        }
        env.update({"RFE_CREATOR_EXTRA_TYPES": root, "RFE_CREATOR_EXTRA_TYPES_ALLOWLIST": root})
        if descriptor_repo is None:
            env["ASSESS_RFE_REPO"] = repo_url
        env.update(extra)
        return env

    def test_descriptor_repo_is_cloned_without_an_env_override(
        self, workdir, drop_in_root, assess_repo
    ):
        """Rule 6 / CWE-345 (CodeRabbit on #198): with ASSESS_RFE_REPO unset the clone URL is
        the descriptor's pipeline.rubric.repo, not a built-in default."""
        url, first, second = assess_repo
        result = self._run(self._env(drop_in_root, url, first, descriptor_repo=url))
        assert result.returncode == 0, result.stderr
        assert (
            f"fetching assess-rfe from {url} (types/memo/type.yaml pipeline.rubric.repo)"
            in result.stdout
        )
        assert (workdir / ".context" / "assess-rfe" / RFE_RUBRIC).is_file()
        assert self._marker(workdir) == first

    def test_env_repo_override_wins_over_the_descriptor(
        self, workdir, tmp_path, drop_in_root, assess_repo
    ):
        url, first, second = assess_repo
        mirror = tmp_path / "assess-rfe-mirror"
        subprocess.run(["git", "clone", "-q", "--bare", url, str(mirror)], check=True)
        mirror_url = f"file://{mirror}"
        result = self._run(
            self._env(drop_in_root, url, first, descriptor_repo=url, ASSESS_RFE_REPO=mirror_url)
        )
        assert result.returncode == 0, result.stderr
        assert f"fetching assess-rfe from {mirror_url} (ASSESS_RFE_REPO)" in result.stdout
        assert (workdir / ".context" / "assess-rfe" / RFE_RUBRIC).is_file()
        assert self._marker(workdir) == first

    def _run(self, env):
        return subprocess.run(
            ["bash", SCRIPT, "--type", "memo"], capture_output=True, text=True, env=env
        )

    def test_fresh_clone_lands_on_the_descriptor_pin(self, workdir, drop_in_root, assess_repo):
        url, first, second = assess_repo
        result = self._run(self._env(drop_in_root, url, first))
        assert result.returncode == 0, result.stderr
        assert (workdir / ".context" / "assess-rfe" / RFE_RUBRIC).is_file()
        assert self._marker(workdir) == first
        # No nested checkout is left in the uploaded tree.
        assert self._checkout_heads(workdir) == []
        assert (
            f"assess-rfe at {first[:12]} (types/memo/type.yaml pipeline.rubric.ref)"
            in result.stdout
        )

    def test_an_online_run_replaces_a_tree_vendored_at_another_commit(
        self, workdir, drop_in_root, assess_repo
    ):
        """The plain-files tree from an earlier run is replaced wholesale, marker included."""
        url, first, second = assess_repo
        stale = workdir / ".context" / "assess-rfe"
        _touch(str(stale / "stale.md"))
        (workdir / ".context" / "assess-rfe.commit").write_text(second + "\n")
        result = self._run(self._env(drop_in_root, url, first))
        assert result.returncode == 0, result.stderr
        assert not (stale / "stale.md").exists()
        assert (stale / RFE_RUBRIC).is_file()
        assert self._marker(workdir) == first

    def test_env_override_wins_over_the_pin(self, workdir, drop_in_root, assess_repo):
        url, first, second = assess_repo
        result = self._run(self._env(drop_in_root, url, first, ASSESS_RFE_REF=second))
        assert result.returncode == 0, result.stderr
        assert self._marker(workdir) == second
        assert f"assess-rfe at {second[:12]} (ASSESS_RFE_REF)" in result.stdout

    def test_branch_override_is_accepted_without_a_sha_check(
        self, workdir, drop_in_root, assess_repo
    ):
        url, first, second = assess_repo
        result = self._run(self._env(drop_in_root, url, first, ASSESS_RFE_REF="main"))
        assert result.returncode == 0, result.stderr
        assert self._marker(workdir) == second

    def test_unresolvable_pin_fails_loudly(self, workdir, drop_in_root, assess_repo):
        url, first, second = assess_repo
        result = self._run(self._env(drop_in_root, url, "0" * 40))
        assert result.returncode == 1
        assert f"could not check out assess-rfe at {'0' * 40}" in result.stderr
        assert "types/memo/type.yaml pipeline.rubric.ref" in result.stderr

    def _vendor(self, workdir, sha):
        """A plain-files tree vendored at ``sha``: the assets the memo run checks, no .git."""
        _add_rfe_assets(workdir / ".context" / "assess-rfe")
        (workdir / ".context" / "assess-rfe.commit").write_text(sha + "\n")

    @staticmethod
    def _dead_pid():
        """The pid of a process that has already exited."""
        return subprocess.run(
            ["sh", "-c", "echo $$"], capture_output=True, text=True, check=True
        ).stdout.strip()

    @staticmethod
    def _add_marker(workdir, sha):
        (workdir / ".context" / "assess-rfe.commit").write_text(sha + "\n")

    def test_a_tree_already_vendored_at_the_pin_needs_no_network(
        self, workdir, drop_in_root, assess_repo
    ):
        """A full-SHA pin already vendored is the no-network fast path: no fetch is tried."""
        url, first, second = assess_repo
        self._vendor(workdir, first)
        result = self._run(self._env(drop_in_root, OFFLINE_REPO, first))
        assert result.returncode == 0, result.stderr
        assert "already vendored" in result.stdout
        assert "fetching assess-rfe" not in result.stdout
        assert "fetch failed" not in result.stderr
        assert self._marker(workdir) == first

    def test_offline_with_the_vendored_tree_at_the_pin_warns_and_keeps_it(
        self, workdir, drop_in_root, assess_repo
    ):
        """An abbreviated pin cannot take the fast path; offline it keeps the tree it has."""
        url, first, second = assess_repo
        self._vendor(workdir, first)
        result = self._run(self._env(drop_in_root, OFFLINE_REPO, first[:12]))
        assert result.returncode == 0, result.stderr
        assert "WARN: assess-rfe fetch failed; using the existing" in result.stderr
        assert (workdir / ".context" / "assess-rfe" / RFE_RUBRIC).is_file()
        assert self._marker(workdir) == first

    def test_offline_with_a_different_vendored_commit_fails(
        self, workdir, drop_in_root, assess_repo
    ):
        """A full pin the vendored tree demonstrably does not satisfy is the positive
        mismatch: offline, that is an error, not a warning."""
        url, first, second = assess_repo
        self._vendor(workdir, second)
        result = self._run(self._env(drop_in_root, OFFLINE_REPO, first))
        assert result.returncode == 1
        assert f"pin {first}" in result.stderr
        assert f"unreachable offline and the vendored tree is at {second}" in result.stderr

    def test_an_offline_run_strips_a_legacy_checkout_and_records_its_head(
        self, workdir, drop_in_root, assess_repo
    ):
        """A tree vendored by the old design is still a checkout: read its HEAD, then strip
        the nested .git the upload rejects, and record the revision for the run report."""
        url, first, second = assess_repo
        os.makedirs(workdir / ".context")
        subprocess.run(["git", "clone", "-q", url, ".context/assess-rfe"], check=True)
        subprocess.run(
            ["git", "-C", ".context/assess-rfe", "checkout", "-q", "--detach", first], check=True
        )
        result = self._run(self._env(drop_in_root, OFFLINE_REPO, first))
        assert result.returncode == 0, result.stderr
        assert self._checkout_heads(workdir) == []
        assert self._marker(workdir) == first
        assert (workdir / ".context" / "assess-rfe" / RFE_RUBRIC).is_file()

    def test_an_offline_marker_write_replaces_a_symlink_instead_of_following_it(
        self, workdir, drop_in_root, assess_repo
    ):
        """As on the success path, the offline marker is unlinked before it is written, so a
        link planted at the marker path never redirects the write outside the workspace."""
        url, first, second = assess_repo
        os.makedirs(workdir / ".context")
        subprocess.run(["git", "clone", "-q", url, ".context/assess-rfe"], check=True)
        subprocess.run(
            ["git", "-C", ".context/assess-rfe", "checkout", "-q", "--detach", first], check=True
        )
        outside = workdir.parent / "outside.txt"
        outside.write_text("keep\n")
        os.symlink(str(outside), str(workdir / ".context" / "assess-rfe.commit"))
        result = self._run(self._env(drop_in_root, OFFLINE_REPO, first))
        assert result.returncode == 0, result.stderr
        assert outside.read_text() == "keep\n"
        assert not (workdir / ".context" / "assess-rfe.commit").is_symlink()
        assert self._marker(workdir) == first

    def test_an_online_marker_write_replaces_a_symlink_instead_of_following_it(
        self, workdir, drop_in_root, assess_repo
    ):
        """The online twin: the path every run takes unlinks the marker before the swap, so
        a link planted at the marker path never redirects the write outside the workspace."""
        url, first, second = assess_repo
        os.makedirs(workdir / ".context")
        outside = workdir.parent / "outside.txt"
        outside.write_text("keep\n")
        os.symlink(str(outside), str(workdir / ".context" / "assess-rfe.commit"))
        result = self._run(self._env(drop_in_root, url, first))
        assert result.returncode == 0, result.stderr
        assert outside.read_text() == "keep\n"
        assert not (workdir / ".context" / "assess-rfe.commit").is_symlink()
        assert self._marker(workdir) == first

    def test_an_offline_run_never_reads_the_enclosing_repositorys_head(
        self, workdir, drop_in_root, assess_repo
    ):
        """#334's latent bug: a plain .context/assess-rfe inside a workspace that is itself a
        git repository makes git walk upward. The script must not record (or trust) the
        workspace's HEAD as the vendored revision, and must leave that repository untouched."""
        url, first, second = assess_repo
        subprocess.run(["git", "init", "-q", str(workdir)], check=True)
        ident = {
            **os.environ,
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@example.com",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.com",
        }
        subprocess.run(
            ["git", "-C", str(workdir), "commit", "-q", "--allow-empty", "-m", "workspace"],
            check=True,
            env=ident,
        )
        workspace_head = self._git(workdir, "rev-parse", "HEAD")
        workspace_refs = self._git(workdir, "for-each-ref")
        workspace_remotes = self._git(workdir, "remote")
        _add_rfe_assets(workdir / ".context" / "assess-rfe")
        result = self._run(self._env(drop_in_root, OFFLINE_REPO, first))
        assert result.returncode == 0, result.stderr
        assert "WARN: assess-rfe fetch failed; using the existing" in result.stderr
        assert not (workdir / ".context" / "assess-rfe.commit").exists()
        assert self._git(workdir, "rev-parse", "HEAD") == workspace_head
        assert self._git(workdir, "rev-parse", "--show-toplevel") == str(workdir.resolve())
        assert self._git(workdir, "for-each-ref") == workspace_refs
        assert self._git(workdir, "remote") == workspace_remotes

    def test_a_symlinked_context_is_refused(self, workdir, drop_in_root, assess_repo):
        """Replacing the tree through a symlinked .context would delete files outside it."""
        url, first, second = assess_repo
        outside = workdir.parent / "outside"
        outside.mkdir()
        (outside / "keep.md").write_text("keep\n")
        os.symlink(str(outside), str(workdir / ".context"))
        result = self._run(self._env(drop_in_root, url, first))
        assert result.returncode == 1
        assert ".context is a symlink" in result.stderr
        assert f"in {workdir.parent.resolve()}, then retry" in result.stderr
        assert (outside / "keep.md").read_text() == "keep\n"
        assert not (outside / "assess-rfe").exists()

    def test_a_symlinked_context_with_a_branch_pin_names_the_full_sha_remedy(
        self, workdir, drop_in_root, assess_repo, tmp_path
    ):
        """Only a full SHA takes the fast path, so re-bootstrapping the checkout cannot help a
        branch pin through a link: the message says to pin the full commit instead."""
        url, first, second = assess_repo
        checkout = tmp_path / "checkout"
        self._vendor(checkout, first)
        os.symlink(str(checkout / ".context"), str(workdir / ".context"))
        result = self._run(self._env(drop_in_root, url, first, ASSESS_RFE_REF="main"))
        assert result.returncode == 1
        assert "branch, tag or abbreviated pin" in result.stderr
        assert f"{checkout.resolve()}/.context/assess-rfe.commit" in result.stderr
        assert "then retry" not in result.stderr

    @pytest.mark.parametrize("with_work_tree", [False, True])
    def test_an_inherited_git_dir_never_reaches_the_callers_repository(
        self, workdir, drop_in_root, assess_repo, tmp_path, with_work_tree
    ):
        """An exported GIT_DIR (and GIT_WORK_TREE) must not redirect the temporary
        repository's init, remote, fetch and checkout into the caller's repository."""
        url, first, second = assess_repo
        caller = tmp_path / "caller"
        subprocess.run(["git", "init", "-q", "-b", "main", str(caller)], check=True)
        (caller / "tracked.txt").write_text("mine\n")
        subprocess.run(["git", "-C", str(caller), "add", "-A"], check=True)
        subprocess.run(
            [
                "git",
                "-C",
                str(caller),
                "-c",
                "user.name=t",
                "-c",
                "user.email=t@example.com",
                "commit",
                "-q",
                "-m",
                "caller",
            ],
            check=True,
        )
        head = self._git(caller, "rev-parse", "HEAD")
        extra = {"GIT_DIR": str(caller / ".git")}
        if with_work_tree:
            extra["GIT_WORK_TREE"] = str(caller)
        result = self._run(self._env(drop_in_root, url, first, **extra))
        assert result.returncode == 0, result.stderr
        assert self._marker(workdir) == first
        assert self._git(caller, "rev-parse", "HEAD") == head
        assert self._git(caller, "symbolic-ref", "HEAD") == "refs/heads/main"
        assert self._git(caller, "remote") == ""
        assert not (caller / ".git" / "shallow").exists()
        assert self._git(caller, "status", "--porcelain") == ""
        assert (caller / "tracked.txt").read_text() == "mine\n"

    def test_a_nested_git_in_the_vendored_tree_forces_a_refetch(
        self, workdir, drop_in_root, assess_repo
    ):
        """A .git that survived an offline strip must not let the fast path keep it."""
        url, first, second = assess_repo
        self._vendor(workdir, first)
        (workdir / ".context" / "assess-rfe" / ".git").mkdir()
        result = self._run(self._env(drop_in_root, url, first))
        assert result.returncode == 0, result.stderr
        assert "already vendored" not in result.stdout
        assert self._checkout_heads(workdir) == []
        assert self._marker(workdir) == first

    def test_a_successful_fallback_fetch_prints_no_git_errors(
        self, workdir, drop_in_root, assess_repo
    ):
        """An abbreviated pin needs the full fetch; the refused shallow want's `fatal:` line
        is noise on a run that succeeded."""
        url, first, second = assess_repo
        result = self._run(self._env(drop_in_root, url, first[:12]))
        assert result.returncode == 0, result.stderr
        assert "fatal:" not in result.stderr
        assert self._marker(workdir) == first

    def test_a_failed_export_keeps_the_previous_tree(
        self, workdir, drop_in_root, assess_repo, tmp_path
    ):
        """A failed archive/export must not leave the workspace without the tree it had."""
        url, first, second = assess_repo
        self._vendor(workdir, second)
        (workdir / ".context" / "assess-rfe" / "old.md").write_text("old\n")
        fakebin = tmp_path / "fakebin"
        fakebin.mkdir()
        tar = fakebin / "tar"
        tar.write_text("#!/bin/sh\nexit 1\n")
        tar.chmod(0o755)
        env = self._env(drop_in_root, url, first)
        env["PATH"] = f"{fakebin}{os.pathsep}{env['PATH']}"
        result = self._run(env)
        assert result.returncode == 1
        assert "could not materialize assess-rfe" in result.stderr
        assert (workdir / ".context" / "assess-rfe" / "old.md").is_file()
        assert self._marker(workdir) == second

    def test_the_per_run_temp_dir_is_removed(self, workdir, drop_in_root, assess_repo, tmp_path):
        """No temporary clone is left behind, on success or on failure."""
        url, first, second = assess_repo
        tmpdir = tmp_path / "run-tmp"
        tmpdir.mkdir()
        env = self._env(drop_in_root, url, first)
        env["TMPDIR"] = str(tmpdir)
        result = self._run(env)
        assert result.returncode == 0, result.stderr
        assert os.listdir(tmpdir) == []
        # Move the marker off the pin, so the failed run fetches and exports (no fast path).
        self._add_marker(workdir, second)
        fakebin = tmp_path / "fakebin"
        fakebin.mkdir()
        tar = fakebin / "tar"
        tar.write_text("#!/bin/sh\nexit 1\n")
        tar.chmod(0o755)
        env["PATH"] = f"{fakebin}{os.pathsep}{env['PATH']}"
        result = self._run(env)
        assert result.returncode == 1
        assert os.listdir(tmpdir) == []

    def test_a_stale_stage_is_swept_and_a_live_ones_is_kept(
        self, workdir, drop_in_root, assess_repo
    ):
        """A killed run's stage must not be uploaded; a concurrently running one is left."""
        url, first, second = assess_repo
        dead_stage = workdir / ".context" / f"assess-rfe.stage.{self._dead_pid()}"
        live_stage = workdir / ".context" / f"assess-rfe.stage.{os.getpid()}"
        odd_stage = workdir / ".context" / "assess-rfe.stage.not-a-pid"
        for stage in (dead_stage, live_stage, odd_stage):
            stage.mkdir(parents=True)
        result = self._run(self._env(drop_in_root, url, first))
        assert result.returncode == 0, result.stderr
        assert not dead_stage.exists()
        assert live_stage.exists()
        assert odd_stage.exists()
        # The fast path is what follows a crash (the old marker still matches the pin), so
        # it must sweep too.
        late_dead = workdir / ".context" / f"assess-rfe.stage.{self._dead_pid()}"
        late_dead.mkdir()
        result = self._run(self._env(drop_in_root, url, first))
        assert result.returncode == 0, result.stderr
        assert "already vendored" in result.stdout
        assert not late_dead.exists()
        assert live_stage.exists()

    def test_a_symlinked_context_is_read_through_on_the_fast_path(
        self, workdir, drop_in_root, assess_repo, tmp_path
    ):
        """The fast path is read-only, so an eval workspace that links the checkout's
        .context still reports the vendored tree instead of failing."""
        url, first, second = assess_repo
        checkout = tmp_path / "checkout"
        self._vendor(checkout, first)
        os.symlink(str(checkout / ".context"), str(workdir / ".context"))
        # The sweep must not reach through the link into the checkout's .context.
        dead_stage = checkout / ".context" / f"assess-rfe.stage.{self._dead_pid()}"
        dead_stage.mkdir()
        result = self._run(self._env(drop_in_root, OFFLINE_REPO, first))
        assert result.returncode == 0, result.stderr
        assert "already vendored" in result.stdout
        assert dead_stage.exists()

    def test_a_stale_marker_without_a_tree_is_not_a_mismatch(
        self, workdir, drop_in_root, assess_repo
    ):
        """A marker left without its tree (removed by hand, or by an update-deps that predates
        the marker) names nothing offline and must not be reported as a vendored tree at the
        wrong commit."""
        url, first, second = assess_repo
        os.makedirs(workdir / ".context")
        self._add_marker(workdir, second)
        result = self._run(self._env(drop_in_root, OFFLINE_REPO, first))
        assert result.returncode == 1  # the rubric itself is gone
        assert "unreachable offline" not in result.stderr
        assert "Rubric file not found" in result.stderr

    def test_an_unwritable_marker_warns(self, workdir, drop_in_root, assess_repo, tmp_path):
        """The marker is the whole provenance record: a failed write must say so. A `mv`
        shim puts a directory at the marker path right after the swap, so only the marker
        write fails — for root too, which a permission-based failure would not stop."""
        url, first, second = assess_repo
        fakebin = tmp_path / "fakebin"
        fakebin.mkdir()
        mv = fakebin / "mv"
        mv.write_text(
            f'#!/bin/sh\n"{shutil.which("mv")}" "$@" || exit $?\n'
            'case "$*" in *assess-rfe.stage.*) mkdir .context/assess-rfe.commit ;; esac\n'
            "exit 0\n"
        )
        mv.chmod(0o755)
        env = self._env(drop_in_root, url, first)
        env["PATH"] = f"{fakebin}{os.pathsep}{env['PATH']}"
        result = self._run(env)
        assert result.returncode == 0, result.stderr
        assert "could not record the vendored assess-rfe revision" in result.stderr
        assert (workdir / ".context" / "assess-rfe" / RFE_RUBRIC).is_file()

    def test_long_hex_tag_that_is_not_its_targets_prefix_is_a_ref(
        self, workdir, drop_in_root, assess_repo
    ):
        """pin_is_commit boundary (CodeRabbit on #198): `deadbeef0` passes the all-hex and
        length checks, so only the resolves-to-itself check makes it a ref name; drop that
        check and the HEAD verification fails here."""
        url, first, second = assess_repo
        repo = url[len("file://") :]
        assert not first.startswith("deadbeef0")
        subprocess.run(["git", "-C", repo, "tag", "deadbeef0", first], check=True)
        result = self._run(self._env(drop_in_root, url, second, ASSESS_RFE_REF="deadbeef0"))
        assert result.returncode == 0, result.stderr
        assert self._marker(workdir) == first
        assert f"assess-rfe at {first[:12]} (ASSESS_RFE_REF)" in result.stdout

    def test_short_hex_tag_that_is_its_targets_prefix_is_still_a_ref(
        self, workdir, drop_in_root, assess_repo
    ):
        """The length check alone: a 4-hex tag named after its target's first four characters
        resolves to a commit that starts with it, so only `>= 7` keeps it a ref name. A
        short tag is never the full-SHA fast path either, so it is always fetched."""
        url, first, second = assess_repo
        repo = url[len("file://") :]
        tag = first[:4]
        subprocess.run(["git", "-C", repo, "tag", tag, first], check=True)
        result = self._run(self._env(drop_in_root, url, second, ASSESS_RFE_REF=tag))
        assert result.returncode == 0, result.stderr
        assert "already vendored" not in result.stdout
        assert f"assess-rfe at {first[:12]} (ASSESS_RFE_REF)" in result.stdout
        assert self._marker(workdir) == first

    def test_hex_named_tag_override_is_a_ref_not_a_sha(self, workdir, drop_in_root, assess_repo):
        """Review finding 2: `cafe` is all-hex but resolves to a commit that does not start
        with it, so it is a ref name and HEAD is not checked against it."""
        url, first, second = assess_repo
        repo = url[len("file://") :]
        subprocess.run(["git", "-C", repo, "tag", "cafe", first], check=True)
        result = self._run(self._env(drop_in_root, url, second, ASSESS_RFE_REF="cafe"))
        assert result.returncode == 0, result.stderr
        assert self._marker(workdir) == first
        assert f"assess-rfe at {first[:12]} (ASSESS_RFE_REF)" in result.stdout

    def test_awk_fallback_pins_without_a_working_registry(self, workdir, tmp_path, assess_repo):
        """Review item 6: no working python3 (the first interactive run) — the type list and the
        pin both come from the descriptor next to the script, and the clone lands on it."""
        url, first, second = assess_repo
        stray = tmp_path / "stray"
        (stray / "scripts").mkdir(parents=True)
        (stray / "types" / "rfe").mkdir(parents=True)
        shutil.copy(SCRIPT, stray / "scripts" / "bootstrap.sh")
        with open(os.path.join(REPO_ROOT, "types", "rfe", "type.yaml")) as f:
            descriptor = f.read()
        shipped_ref = re.search(r'^    ref: "([0-9a-f]{40})"', descriptor, re.M).group(1)
        (stray / "types" / "rfe" / "type.yaml").write_text(descriptor.replace(shipped_ref, first))
        fakebin = tmp_path / "fakebin"
        fakebin.mkdir()
        fake_python = fakebin / "python3"
        fake_python.write_text("#!/bin/sh\necho 'ERROR: fake registry failure' >&2\nexit 1\n")
        fake_python.chmod(0o755)
        env = {
            k: v for k, v in os.environ.items() if k not in ("ASSESS_RFE_REF", "RFE_SKIP_BOOTSTRAP")
        }
        env["PATH"] = f"{fakebin}{os.pathsep}{env['PATH']}"
        env["ASSESS_RFE_REPO"] = url
        result = subprocess.run(
            ["bash", str(stray / "scripts" / "bootstrap.sh"), "--type", "rfe"],
            capture_output=True,
            text=True,
            env=env,
        )
        assert result.returncode == 0, result.stderr
        assert (
            f"assess-rfe at {first[:12]} (types/rfe/type.yaml pipeline.rubric.ref)" in result.stdout
        )
        assert self._marker(workdir) == first

    def test_non_git_checkout_warns_and_continues(self, fake_checkout):
        """A vendored copy (plain files, no marker) cannot be verified offline; the script
        says so and keeps it rather than failing an offline run."""
        _add_rfe_assets(fake_checkout)
        _, stderr, rc = _run()
        assert rc == 0, stderr
        assert "WARN: assess-rfe fetch failed; using the existing .context/assess-rfe" in stderr
        assert "types/rfe/type.yaml pipeline.rubric.ref" in stderr
        assert "not verified" in stderr

    def test_shipped_pins_match_the_fallback_parser(self):
        """The no-Python fallback (the awk programme in the script) must read the same repo and
        ref the registry serves; both shipped descriptors pin one full SHA."""
        with open(SCRIPT) as f:
            script = f.read()
        m = re.search(r"awk -v key=\"\$1\" '((?:[^']|\n)*?)' \"\$TYPES_ROOT", script)
        assert m, "the rubric_field_from_root awk programme moved"
        programme = m.group(1)
        registry_py = os.path.join(REPO_ROOT, "scripts", "type_registry.py")
        for name in ("rfe", "initiative"):
            values = {}
            for field in ("ref", "repo"):
                registry = subprocess.run(
                    [sys.executable, registry_py, "get", name, f"pipeline.rubric.{field}"],
                    capture_output=True,
                    text=True,
                    check=True,
                ).stdout.strip()
                descriptor = os.path.join(REPO_ROOT, "types", name, "type.yaml")
                awk = subprocess.run(
                    ["awk", "-v", f"key={field}", programme, descriptor],
                    capture_output=True,
                    text=True,
                    check=True,
                ).stdout.strip()
                assert registry == awk, (name, field, registry, awk)
                values[field] = registry
            assert re.fullmatch(r"[0-9a-f]{40}", values["ref"]), (name, values)
            assert values["repo"] == "https://github.com/fullsend-ai/assess-rfe", (name, values)


class TestFamilyFallback:
    """The single-member type-family alias in the script's no-registry branches (design
    §3.2.2, AISDLC-851). The shipped-root fallback (``sole_member_from_root``) answers
    ``--type <family>`` only when the registry could not be read at all — a registry that
    answered and refused the name is final — and the awk readers follow a member's ``extends:``
    to the family file that holds the ``rubric:`` block and the ``scorer_agent:`` line
    (``rubric_descriptor_dir``). The reference family minus ``brief-globex`` is the
    single-member root; the fixtures id with ACME-/BRA- only."""

    @staticmethod
    def _single_root(tmp_path):
        root = tmp_path / "single-member"
        shutil.copytree(FAMILIES_ROOT, root)
        shutil.rmtree(root / "brief-globex")
        return root

    @staticmethod
    def _stray(tmp_path, name, root, with_registry=False):
        """A copy of the script beside a types/ root; with ``with_registry`` the registry
        script too (self-contained: stdlib + PyYAML), so ``python3 <scripts>/type_registry.py``
        answers over that root exactly as the shipped checkout's does over types/."""
        stray = tmp_path / name
        (stray / "scripts").mkdir(parents=True)
        shutil.copy(SCRIPT, stray / "scripts" / "bootstrap.sh")
        if with_registry:
            shutil.copy(os.path.join(REPO_ROOT, "scripts", "type_registry.py"), stray / "scripts")
        shutil.copytree(root, stray / "types")
        return stray / "scripts" / "bootstrap.sh"

    @staticmethod
    def _failing_python(tmp_path):
        """A python3 that fails: the registry cannot be read, only the root fallback answers."""
        fakebin = tmp_path / "fakebin"
        fakebin.mkdir()
        shim = fakebin / "python3"
        shim.write_text("#!/bin/sh\necho 'ERROR: fake registry failure' >&2\nexit 1\n")
        shim.chmod(0o755)
        return fakebin

    @staticmethod
    def _env(**extra):
        """The developer's registry seams, pins and skip flag out; ``extra`` in."""
        env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith("RFE_CREATOR_")
            and k not in ("ASSESS_RFE_REF", "ASSESS_RFE_REPO", "RFE_SKIP_BOOTSTRAP", "PYTHONPATH")
        }
        env.update(extra)
        return env

    @staticmethod
    def _run(script, *args, env, cwd):
        return subprocess.run(
            ["bash", str(script), *args], capture_output=True, text=True, env=env, cwd=str(cwd)
        )

    def test_a_registry_that_refuses_the_family_is_final(self, tmp_path):
        """With a readable registry its answer is the last word: ``canonical`` refuses a family
        with two members and the root fallback must not run. First over a two-member shipped
        root; then the case that tells the two apart — a single-member shipped root (the
        fallback alone would answer brief-acme) with the second member registered through the
        RFE_CREATOR_EXTRA_TYPES seam, so the registry sees two members and refuses."""
        two = self._stray(tmp_path, "two", FAMILIES_ROOT, with_registry=True)
        env = self._env(RFE_SKIP_BOOTSTRAP="1")
        result = self._run(two, "--type", "brief", env=env, cwd=tmp_path)
        assert (result.returncode, result.stdout) == (2, "")
        assert result.stderr == (
            "ERROR: unknown --type 'brief' (registered types: brief-acme, brief-globex)\n"
        )
        single = self._stray(tmp_path, "single", self._single_root(tmp_path), with_registry=True)
        extra = tmp_path / "extra"
        shutil.copytree(os.path.join(FAMILIES_ROOT, "brief-globex"), extra / "brief-globex")
        seam = self._env(
            RFE_SKIP_BOOTSTRAP="1",
            RFE_CREATOR_EXTRA_TYPES=str(extra),
            RFE_CREATOR_EXTRA_TYPES_ALLOWLIST=str(extra),
        )
        refused = self._run(single, "--type", "brief", env=seam, cwd=tmp_path)
        assert (refused.returncode, refused.stdout) == (2, "")
        assert refused.stderr == (
            "ERROR: unknown --type 'brief' (registered types: brief-acme, brief-globex)\n"
        )
        # The same stray without the seam: the registry itself answers the member.
        alone = self._run(single, "--type", "brief", env=env, cwd=tmp_path)
        assert (alone.returncode, alone.stdout, alone.stderr) == (0, SKIP_LINE, "")

    def test_an_unreadable_registry_falls_back_to_the_sole_member(self, tmp_path):
        """No working python3 and a single-member shipped root: ``sole_member_from_root``
        answers ``--type brief`` with the member; an unknown name keeps the root's list."""
        script = self._stray(tmp_path, "single", self._single_root(tmp_path))
        fakebin = self._failing_python(tmp_path)
        env = self._env(RFE_SKIP_BOOTSTRAP="1", PATH=f"{fakebin}{os.pathsep}{os.environ['PATH']}")
        result = self._run(script, "--type", "brief", env=env, cwd=tmp_path)
        assert (result.returncode, result.stdout, result.stderr) == (0, SKIP_LINE, "")
        bogus = self._run(script, "--type", "bogus", env=env, cwd=tmp_path)
        assert (bogus.returncode, bogus.stdout) == (2, "")
        assert bogus.stderr == "ERROR: unknown --type 'bogus' (registered types: brief-acme)\n"

    def test_awk_readers_follow_a_members_extends_to_the_family_file(self, tmp_path):
        """``rubric_descriptor_dir`` names the family when the member's own file has no
        ``rubric:`` line, and the two readers then print the family's values; a type with its
        own block (the shipped rfe) is read from its own file. The functions are sourced from
        the script as written."""
        with open(SCRIPT) as f:
            text = f.read()
        start = text.index("family_dir_from_root() {")
        end = text.index("# The repository this checkout is cloned from")
        probe = (
            'TYPES_ROOT="$1"; PIPELINE_TYPE="$2"\n'
            + text[start:end]
            + "\nrubric_descriptor_dir; echo; rubric_field_from_root path; scorer_agent_from_root\n"
        )

        def run(root, type_name):
            return subprocess.run(
                ["bash", "-c", probe, "probe", str(root), type_name],
                capture_output=True,
                text=True,
                check=True,
            ).stdout

        assert run(self._single_root(tmp_path), "brief-acme") == (
            "brief\n.claude/skills/rfe-review/prompts/review-agent.md\nbrief-scorer\n"
        )
        assert run(os.path.join(REPO_ROOT, "types"), "rfe") == (
            "rfe\nskills/assess-rfe/scripts/agent_prompt.md\nrfe-scorer\n"
        )

    def test_awk_readers_resolve_each_field_member_first_then_family(self, tmp_path):
        """A member that overrides ONE rubric field keeps the family's others, and its own
        ``scorer_agent`` wins over the family's: per field, like the registry's merge."""
        root = self._single_root(tmp_path)
        member = os.path.join(root, "brief-acme", "type.yaml")
        with open(member) as f:
            text = f.read()
        text = text.replace(
            "pipeline:\n",
            "pipeline:\n  scorer_agent: acme-scorer\n  rubric:\n    path: own/rubric.md\n",
            1,
        )
        with open(member, "w") as f:
            f.write(text)
        with open(SCRIPT) as f:
            script = f.read()
        start = script.index("family_dir_from_root() {")
        end = script.index("# The repository this checkout is cloned from")
        probe = (
            'TYPES_ROOT="$1"; PIPELINE_TYPE="$2"\n'
            + script[start:end]
            + "\nrubric_field_from_root path; rubric_field_from_root rubric_version; "
            "scorer_agent_from_root\n"
        )
        out = subprocess.run(
            ["bash", "-c", probe, "probe", str(root), "brief-acme"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        # path: the member's own; rubric_version: the family's; scorer_agent: the member's.
        assert out == "own/rubric.md\n0000000\nacme-scorer\n"

    @pytest.fixture
    def family_assess_repo(self, tmp_path):
        """A local assess-rfe stand-in for the brief family: commit one carries the shared
        rubric file and the family's rubric path, commit two adds agents/brief-scorer.md.
        Returns (url, sha_without_scorer, sha_with_scorer)."""
        repo = tmp_path / "assess-origin"
        repo.mkdir()
        subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
        git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com"]
        _touch(str(repo / RFE_RUBRIC))
        _touch(str(repo / FAMILY_RUBRIC))
        subprocess.run([*git, "add", "-A"], check=True)
        subprocess.run([*git, "commit", "-q", "-m", "rubrics"], check=True)
        without_scorer = TestRubricPin._git(repo, "rev-parse", "HEAD")
        _touch(str(repo / "agents" / "brief-scorer.md"))
        subprocess.run([*git, "add", "-A"], check=True)
        subprocess.run([*git, "commit", "-q", "-m", "scorer"], check=True)
        with_scorer = TestRubricPin._git(repo, "rev-parse", "HEAD")
        return f"file://{repo}", without_scorer, with_scorer

    def test_no_python_run_passes_the_rubric_and_scorer_checks_through_extends(
        self, tmp_path, family_assess_repo
    ):
        """The first interactive run of a member whose family holds the rubric block: no
        working python3, the stray script beside a single-member root. ``--type brief`` is
        the root's sole member; the rubric path and the scorer agent are the family's, read
        through ``rubric_descriptor_dir``'s ``extends:`` follow, and both checks pass against
        a clone that has them. The pin is ASSESS_RFE_REF (the fixture family declares no
        ``ref``). A clone at the commit without the scorer agent fails the scorer check for the
        member by its family's agent name — the values were read, not skipped."""
        url, without_scorer, with_scorer = family_assess_repo
        script = self._stray(tmp_path, "stray", self._single_root(tmp_path))
        fakebin = self._failing_python(tmp_path)
        env = self._env(
            PATH=f"{fakebin}{os.pathsep}{os.environ['PATH']}",
            ASSESS_RFE_REPO=url,
            ASSESS_RFE_REF=with_scorer,
        )
        wd = tmp_path / "wd"
        wd.mkdir()
        result = self._run(script, "--type", "brief", env=env, cwd=wd)
        assert result.returncode == 0, result.stderr
        assert f"fetching assess-rfe from {url} (ASSESS_RFE_REPO)" in result.stdout
        assert f"assess-rfe at {with_scorer[:12]} (ASSESS_RFE_REF)" in result.stdout
        assert os.path.isfile(wd / ".context" / "assess-rfe" / FAMILY_RUBRIC)
        assert os.path.isfile(wd / ".claude" / "agents" / "brief-scorer.md")
        assert os.path.islink(wd / "types")
        assert os.path.isfile(wd / "types" / "brief-acme" / "type.yaml")
        other = tmp_path / "wd-no-scorer"
        other.mkdir()
        env["ASSESS_RFE_REF"] = without_scorer
        failed = self._run(script, "--type", "brief", env=env, cwd=other)
        assert failed.returncode == 1, (failed.stdout, failed.stderr)
        assert (
            "ERROR: Agent definition .claude/agents/brief-scorer.md not installed by bootstrap"
        ) in failed.stderr
        assert "The brief-acme assess agent launches with subagent_type: brief-scorer;" in (
            failed.stderr
        )
        assert "ASSESS phase never completes" in failed.stderr
        assert os.path.isfile(other / ".context" / "assess-rfe" / FAMILY_RUBRIC)
