"""The working directory's ``rfe-creator.yaml`` sets the default type and the project of an
interactive run (AISDLC-947).

``default_type:`` is the ``workspace default`` rung of ``type_registry.resolve`` — below every
explicit signal, above the legacy ``rfe`` default — with ``RFE_CREATOR_DEFAULT_TYPE`` as its
environment twin, the only source a headless or CI run honours. ``bindings:`` reach the writers
through the launch block: ``launch-vars --workspace-root`` renders the effective ``PROJECT`` and
``BINDING_ENV``, the typed ``RFE_CREATOR_BINDING_<TYPE>_*`` assignments a prefixing skill writes
before its script commands (``rfe-auto-fix`` and ``rfe-speedrun`` stop on a non-empty block
instead and ask for them exported). Every generic skill's Step 0 passes ``--workspace-root .``
to both.
"""

import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

import type_registry  # noqa: E402
from type_registry import (  # noqa: E402
    RegistryError,
    ResolveError,
    load,
    load_workspace_default_type,
    resolve,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
TYPES_ROOT = REPO_ROOT / "types"
MEMBERS_ROOT = REPO_ROOT / "tests" / "fixtures" / "type-members"
SCRIPT = "scripts/type_registry.py"
MEMBER = "initiative-rhaistrat"
FAMILY = "initiative"
GENERIC_SKILLS = ("create", "review", "split", "submit", "speedrun", "auto-fix")

# The skills that never prefix a command: a prefixed command text matches no
# `Bash(python3 scripts/…)` allow rule, and these skills never wait for an approval, so a
# non-empty BINDING_ENV stops them at Step 0 with the exported-variables remedy instead —
# before their first write, named here.
STOPS_ON_BINDING_ENV = {
    "auto-fix": "python3 scripts/pipeline_state.py init",
    "speedrun": "python3 scripts/state.py clean",
}
PREFIX_RULE = "write its value and a space before every `python3 scripts/` command"
STOP_RULE = "never prefixes a command"

# The file of the issue: an Initiative by default, RFEs written to KONFLUX.
WORKSPACE_YAML = (
    "default_type: initiative\n"
    "bindings:\n"
    "  rfe:\n"
    "    jira: { project: KONFLUX, issue_type: Feature Request }\n"
)
DEFAULT_ONLY_YAML = "default_type: initiative\n"


def _write(root, content):
    (root / "rfe-creator.yaml").write_text(content, encoding="utf-8")
    return root


def _shipped(env=None, **kw):
    return load(root=TYPES_ROOT, extra_roots=[], env={} if env is None else env, **kw)


def _two_members(env=None):
    """The shipped root plus the fixture's second Initiative member: ``initiative`` is then a
    family with two members, the case a ``default_type: initiative`` scopes."""
    return load(root=TYPES_ROOT, extra_roots=[MEMBERS_ROOT], env={} if env is None else env)


def _clean_env(**extra):
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("RFE_CREATOR_")
        and k not in type_registry.HEADLESS_MARKER_VARS
        and k not in ("JIRA_PROJECT", "JIRA_ISSUE_TYPE")
    }
    env.update(extra)
    return env


def _cli(*args, env=None):
    return subprocess.run(
        [sys.executable, SCRIPT, *args],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=_clean_env(**(env or {})),
    )


def _pairs(stdout):
    return dict(line.split("=", 1) for line in stdout.splitlines())


# ── the file's default_type ─────────────────────────────────────────────────────


class TestLoadWorkspaceDefaultType:
    def test_absent_reads_as_none(self, tmp_path):
        assert load_workspace_default_type(None) is None
        assert load_workspace_default_type(tmp_path) is None  # no file
        assert load_workspace_default_type(_write(tmp_path, "")) is None
        assert load_workspace_default_type(_write(tmp_path, "bindings: {}\n")) is None

    def test_value_is_stripped(self, tmp_path):
        assert load_workspace_default_type(_write(tmp_path, "default_type: ' rfe '\n")) == "rfe"

    @pytest.mark.parametrize("value", ["''", "5", "[rfe]", "{a: b}"])
    def test_malformed_value_raises_naming_the_path(self, tmp_path, value):
        _write(tmp_path, f"default_type: {value}\n")
        with pytest.raises(RegistryError, match="default_type: expected a type name") as exc:
            load_workspace_default_type(tmp_path)
        assert str(tmp_path / "rfe-creator.yaml") in str(exc.value)

    def test_unknown_top_level_keys_stay_ignored(self, tmp_path):
        """Adding default_type is backward compatible: the bindings loader ignores it."""
        _write(tmp_path, WORKSPACE_YAML + "something_else: 1\n")
        assert type_registry.load_workspace_bindings(tmp_path) == {
            "rfe": {"jira": {"project": "KONFLUX", "issue_type": "Feature Request"}}
        }


class TestRegistryWorkspaceDefaultType:
    def test_interactive_run_honours_the_file(self, tmp_path, capsys):
        reg = _shipped(workspace_root=_write(tmp_path, DEFAULT_ONLY_YAML))
        name, origin = reg.workspace_default_type()
        assert name == FAMILY
        assert origin == f"{tmp_path / 'rfe-creator.yaml'} default_type"
        assert capsys.readouterr().err == ""

    def test_no_workspace_root_reads_no_file(self, tmp_path):
        _write(tmp_path, DEFAULT_ONLY_YAML)
        assert _shipped().workspace_default_type() == (None, None)

    def test_the_environment_twin_wins_over_the_file(self, tmp_path):
        env = {type_registry.DEFAULT_TYPE_ENV: "rfe"}
        reg = _shipped(env=env, workspace_root=_write(tmp_path, DEFAULT_ONLY_YAML))
        assert reg.workspace_default_type() == ("rfe", "RFE_CREATOR_DEFAULT_TYPE")

    @pytest.mark.parametrize("marker", type_registry.HEADLESS_MARKER_VARS)
    def test_headless_marker_ignores_the_file_with_one_stderr_line(self, tmp_path, marker, capsys):
        reg = _shipped(env={marker: "1"}, workspace_root=_write(tmp_path, DEFAULT_ONLY_YAML))
        assert reg.workspace_default_type() == (None, None)
        err = capsys.readouterr().err
        assert err.count("\n") == 1, err
        assert "headless/CI run" in err and "default_type:" in err
        assert "RFE_CREATOR_DEFAULT_TYPE" in err

    def test_headless_flag_ignores_the_file(self, tmp_path, capsys):
        reg = _shipped(workspace_root=_write(tmp_path, DEFAULT_ONLY_YAML))
        assert reg.workspace_default_type(headless=True) == (None, None)
        assert capsys.readouterr().err.count("\n") == 1
        flagged = _shipped(workspace_root=tmp_path, headless=True)
        assert flagged.workspace_default_type(headless=False) == (None, None)

    def test_headless_run_honours_the_environment_twin(self, tmp_path, capsys):
        env = {"CI": "true", type_registry.DEFAULT_TYPE_ENV: FAMILY}
        reg = _shipped(env=env, workspace_root=_write(tmp_path, DEFAULT_ONLY_YAML))
        assert reg.workspace_default_type() == (FAMILY, "RFE_CREATOR_DEFAULT_TYPE")
        assert capsys.readouterr().err == ""  # the twin decided; the file is not consulted

    def test_one_stderr_line_for_both_keys(self, tmp_path, capsys):
        reg = _shipped(env={"CI": "true"}, workspace_root=_write(tmp_path, WORKSPACE_YAML))
        assert reg.workspace_bindings() == {}
        assert reg.workspace_default_type() == (None, None)
        err = capsys.readouterr().err
        assert err.count("\n") == 1, err
        assert "ignoring the workspace bindings file" in err
        assert "bindings: and default_type: are honoured only in an interactive run" in err

    def test_malformed_value_raises_in_both_modes(self, tmp_path):
        _write(tmp_path, "default_type: 5\n")
        for env in ({}, {"CI": "true"}):
            with pytest.raises(RegistryError, match="default_type"):
                _shipped(env=env, workspace_root=tmp_path).workspace_default_type()

    def test_the_notice_names_only_the_keys_the_twin_did_not_supersede(self, tmp_path, capsys):
        env = {"CI": "true", type_registry.DEFAULT_TYPE_ENV: "rfe"}
        reg = _shipped(env=env, workspace_root=_write(tmp_path, WORKSPACE_YAML))
        assert reg.workspace_bindings() == {}
        err = capsys.readouterr().err
        assert "bindings: is honoured only" in err and "default_type:" not in err


# ── the workspace default rung ──────────────────────────────────────────────────


class TestResolveWorkspaceDefault:
    def test_the_rung_sits_between_the_signals_and_the_legacy_default(self):
        rungs = type_registry.RESOLVE_RUNGS
        assert rungs[-2:] == ("workspace default", "legacy default")
        assert type_registry.WORKSPACE_DEFAULT_RUNG == "workspace default"

    def test_a_concrete_default_resolves(self):
        res = resolve(_shipped(), default_type="rfe", default_origin="x")
        assert (res.type_name, res.rung, res.provisional) == ("rfe", "workspace default", False)
        assert res.line() == "TYPE RESOLVED: rfe (workspace default)"

    def test_a_single_member_family_resolves_to_its_member(self):
        res = resolve(_shipped(), default_type=FAMILY)
        assert res.line() == f"TYPE RESOLVED: {MEMBER} (workspace default)"

    def test_no_default_keeps_the_legacy_default(self):
        assert resolve(_shipped()).rung == "legacy default"
        assert resolve(_shipped(), default_type=None).rung == "legacy default"

    def test_the_environment_alone_is_not_read_by_resolve(self):
        """Entry scripts call resolve() with no default: RFE_CREATOR_DEFAULT_TYPE in their
        environment leaves their legacy default unchanged (the skills pass --type to them)."""
        env = {type_registry.DEFAULT_TYPE_ENV: FAMILY}
        assert resolve(_shipped(env=env), env=env).rung == "legacy default"

    @pytest.mark.parametrize(
        "kwargs, rung",
        [
            ({"explicit_type": "rfe"}, "--type"),
            ({"ids": ["RHAIRFE-1"]}, "id grammar"),
            ({"ids": ["RFE-001"]}, "id grammar"),
            ({"project": "RHAIRFE"}, "--project"),
            ({"jql": "project = RHAIRFE"}, "jql project"),
        ],
    )
    def test_an_explicit_signal_wins_silently(self, kwargs, rung, capsys):
        res = resolve(_shipped(), default_type=FAMILY, **kwargs)
        assert (res.type_name, res.rung) == ("rfe", rung)
        assert capsys.readouterr().err == ""

    def test_an_unknown_default_is_an_error_whatever_decides(self):
        for kwargs in ({}, {"explicit_type": "rfe"}, {"ids": ["RHAIRFE-1"]}):
            with pytest.raises(ResolveError) as exc:
                resolve(
                    _shipped(),
                    default_type="epic",
                    default_origin="RFE_CREATOR_DEFAULT_TYPE",
                    **kwargs,
                )
            assert exc.value.exit_code == 1
            assert exc.value.args[0] == (
                f"unknown type 'epic' (RFE_CREATOR_DEFAULT_TYPE); registered types: rfe, {MEMBER}, "
                "react-shopping-cart"
            )

    def test_a_two_member_family_is_ambiguous_interactively(self):
        reg = _two_members()
        res = resolve(reg, default_type=FAMILY, default_origin="RFE_CREATOR_DEFAULT_TYPE")
        assert res.ambiguous and res.family == FAMILY
        assert res.candidates == reg.members(FAMILY)

    def test_a_two_member_family_is_exit_3_headless(self):
        with pytest.raises(ResolveError) as exc:
            resolve(
                _two_members(),
                default_type=FAMILY,
                default_origin="RFE_CREATOR_DEFAULT_TYPE",
                headless=True,
            )
        assert exc.value.exit_code == type_registry.EXIT_AMBIGUOUS
        message = exc.value.args[0]
        assert message.startswith("ambiguous type for RFE_CREATOR_DEFAULT_TYPE: initiative:")
        assert message.endswith("pass --type <member> or --project <KEY>")

    def test_a_two_member_family_takes_its_member_from_a_project(self):
        """A family name resolves through the member rungs as --type <family> does: the
        member's project decides it (the --project rung, exact)."""
        reg = _two_members()
        res = resolve(reg, default_type=FAMILY, project="RHAISTRAT")
        assert (res.type_name, res.rung) == (MEMBER, "--project")

    def test_a_default_family_reads_a_batch_entrys_parent_key_like_type_family(self):
        """The workspace default family behaves as an explicit ``--type <family>`` does for a
        batch entry's parent_key: it picks the member (here the fixture member)."""
        reg = _two_members()
        member = [n for n in reg.members(FAMILY) if n != MEMBER][0]
        items = [{"prompt": "x", "parent_key": "HOOLI-1"}]
        explicit = resolve(
            reg, explicit_type=FAMILY, batch="b.yaml", batch_items=(None, None, items)
        )
        via_default = resolve(
            reg,
            default_type=FAMILY,
            default_origin="RFE_CREATOR_DEFAULT_TYPE",
            batch="b.yaml",
            batch_items=(None, None, items),
        )
        assert explicit.type_name == via_default.type_name == member
        assert via_default.rung == "parent key"

    def test_a_default_family_ignores_a_parent_key_no_member_admits(self):
        """Soft, unlike --type <family>: the default is the lowest rung, so a key no member
        admits is no signal and the run stays the scoped family nothing decided."""
        res = resolve(
            _two_members(),
            default_type=FAMILY,
            default_origin="RFE_CREATOR_DEFAULT_TYPE",
            batch="b.yaml",
            batch_items=(None, None, [{"prompt": "x", "parent_key": "NOPE-1"}]),
        )
        assert res.ambiguous and res.family == FAMILY

    @pytest.mark.parametrize(
        "signal, expected",
        [
            ({"ids": ["RHAIRFE-1"]}, ("rfe", "id grammar")),
            ({"artifact": "rfe-tasks/RHAIRFE-1.md"}, ("rfe", "artifact dir")),
            ({"jql": "project = RHAISTRAT"}, (MEMBER, "jql project")),
        ],
        ids=["ids", "artifact", "jql"],
    )
    def test_a_default_family_reads_batch_parent_keys_after_the_stronger_signals(
        self, tmp_path, signal, expected
    ):
        """The default-derived parent_key is the lowest rung: ids, an artifact and the JQL
        project decide the run silently, never a "conflicting type signals" error."""
        if "artifact" in signal:
            artifact = tmp_path / signal["artifact"]
            artifact.parent.mkdir(parents=True)
            artifact.write_text("body\n", encoding="utf-8")
            signal = {"artifact": str(artifact)}
        res = resolve(
            _two_members(),
            default_type=FAMILY,
            default_origin="RFE_CREATOR_DEFAULT_TYPE",
            batch="b.yaml",
            batch_items=(None, None, [{"prompt": "x", "parent_key": "HOOLI-1"}]),
            **signal,
        )
        assert (res.type_name, res.rung) == expected

    def test_an_explicit_parent_still_decides_before_the_default_batch_parent_keys(self):
        reg = _two_members()
        member = [n for n in reg.members(FAMILY) if n != MEMBER][0]
        res = resolve(
            reg,
            default_type=FAMILY,
            default_origin="RFE_CREATOR_DEFAULT_TYPE",
            parent=("HOOLI-1",),
            batch="b.yaml",
            batch_items=(None, None, [{"prompt": "x", "parent_key": "HOOLI-2"}]),
        )
        assert (res.type_name, res.rung) == (member, "parent key")

    def test_an_explicit_type_leaves_batch_parent_keys_to_the_default_alone(self):
        res = resolve(
            _two_members(),
            explicit_type="rfe",
            default_type=FAMILY,
            default_origin="RFE_CREATOR_DEFAULT_TYPE",
            batch="b.yaml",
            batch_items=(None, None, [{"prompt": "x", "parent_key": "HOOLI-1"}]),
        )
        assert (res.type_name, res.rung) == ("rfe", "--type")

    @pytest.mark.parametrize("registry", [_shipped, _two_members])
    def test_a_parent_no_default_type_admits_is_the_error_type_gives(self, registry):
        """--parent is read within the scope the workspace default opens, as under --type: a
        parent no type of that scope admits is the same error, not a value that only fails at
        write time (the batch entries' parents stay soft, the lowest rung)."""
        with pytest.raises(ResolveError) as explicit:
            resolve(registry(), explicit_type=FAMILY, parent=["BOGUS-1"])
        with pytest.raises(ResolveError) as default:
            resolve(
                registry(),
                default_type=FAMILY,
                default_origin="RFE_CREATOR_DEFAULT_TYPE",
                parent=["BOGUS-1"],
            )
        assert default.value.args[0] == explicit.value.args[0]
        assert default.value.exit_code == 1

    @pytest.mark.parametrize(
        "kwargs, rung",
        [
            ({"project": "RHAIRFE"}, "--project"),
            ({"ids": ["RFE-001"]}, "id grammar"),
            ({"jql": "project = RHAIRFE"}, "jql project"),
        ],
    )
    def test_an_explicit_signal_still_wins_before_the_parent_pass(self, kwargs, rung):
        res = resolve(
            _shipped(),
            default_type=FAMILY,
            default_origin="RFE_CREATOR_DEFAULT_TYPE",
            parent=["BOGUS-1"],
            **kwargs,
        )
        assert (res.type_name, res.rung) == ("rfe", rung)


# ── the resolve CLI─────────────────────────────────────────────────────────────


class TestResolveCli:
    def test_no_flags_runs_the_workspace_default(self, tmp_path):
        _write(tmp_path, WORKSPACE_YAML)
        result = _cli("resolve", "--workspace-root", str(tmp_path))
        assert result.returncode == 0, result.stderr
        assert result.stdout == f"TYPE RESOLVED: {MEMBER} (workspace default)\n"
        assert result.stderr == ""

    def test_a_workspace_binding_shows_on_the_resolved_rfe(self, tmp_path):
        _write(tmp_path, WORKSPACE_YAML)
        result = _cli("resolve", "--workspace-root", str(tmp_path), "RHAIRFE-1")
        assert result.stdout == (
            "TYPE RESOLVED: rfe (id grammar; binding override project=KONFLUX "
            "issue_type=Feature Request)\n"
        )

    @pytest.mark.parametrize(
        "args, rung",
        [
            (("--type", "rfe"), "--type"),
            (("RFE-001",), "id grammar"),
            (("--project", "RHAIRFE"), "--project"),
            (("--jql", "project = RHAIRFE"), "jql project"),
        ],
    )
    def test_an_explicit_signal_wins_without_an_error(self, tmp_path, args, rung):
        _write(tmp_path, DEFAULT_ONLY_YAML)
        result = _cli("resolve", "--workspace-root", str(tmp_path), *args)
        assert (result.returncode, result.stderr) == (0, "")
        assert result.stdout == f"TYPE RESOLVED: rfe ({rung})\n"

    @pytest.mark.parametrize("args, env", [(("--headless",), {}), ((), {"CI": "true"})])
    def test_headless_ignores_the_file(self, tmp_path, args, env):
        _write(tmp_path, WORKSPACE_YAML)
        result = _cli("resolve", *args, "--workspace-root", str(tmp_path), env=env)
        assert result.returncode == 0, result.stderr
        assert result.stdout == "TYPE RESOLVED: rfe (legacy default)\n"
        assert result.stderr.count("\n") == 1
        assert "ignoring the workspace bindings file" in result.stderr
        assert "default_type:" in result.stderr

    @pytest.mark.parametrize("args, env", [(("--headless",), {}), ((), {"CI": "true"})])
    def test_headless_honours_the_environment_twin(self, tmp_path, args, env):
        _write(tmp_path, WORKSPACE_YAML)
        env = dict(env, RFE_CREATOR_DEFAULT_TYPE=FAMILY)
        result = _cli("resolve", *args, "--workspace-root", str(tmp_path), env=env)
        assert result.returncode == 0, result.stderr
        assert result.stdout == f"TYPE RESOLVED: {MEMBER} (workspace default)\n"
        assert result.stderr.count("\n") == 1, result.stderr
        assert "ignoring the workspace bindings file" in result.stderr

    def test_an_unknown_default_is_one_error_line(self, tmp_path):
        _write(tmp_path, "default_type: epic\n")
        result = _cli("resolve", "--workspace-root", str(tmp_path))
        assert (result.returncode, result.stdout) == (1, "")
        assert result.stderr == (
            f"ERROR: unknown type 'epic' ({tmp_path / 'rfe-creator.yaml'} default_type); "
            f"registered types: rfe, {MEMBER}, react-shopping-cart\n"
        )
        explicit = _cli("resolve", "--workspace-root", str(tmp_path), "--type", "rfe")
        assert explicit.returncode == 1 and explicit.stderr.startswith("ERROR: unknown type")

    def test_the_cwd_is_never_probed(self, tmp_path):
        _write(tmp_path, DEFAULT_ONLY_YAML)
        result = subprocess.run(
            [sys.executable, str(REPO_ROOT / SCRIPT), "resolve"],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=_clean_env(),
        )
        assert result.stdout == "TYPE RESOLVED: rfe (legacy default)\n"

    def test_a_parent_wins_over_the_workspace_default(self, tmp_path):
        _write(tmp_path, "default_type: rfe\n")
        result = _cli("resolve", "--workspace-root", str(tmp_path), "--parent", "RHAISTRAT-10")
        assert (result.returncode, result.stderr) == (0, "")
        assert result.stdout == f"TYPE RESOLVED: {MEMBER} (parent key)\n"


# ── launch-vars: the effective PROJECT and BINDING_ENV ──────────────────────────


class TestLaunchVars:
    def test_the_workspace_binding_renders_project_and_binding_env(self, tmp_path):
        _write(tmp_path, WORKSPACE_YAML)
        result = _cli("launch-vars", "rfe", "submit", "--workspace-root", str(tmp_path))
        assert (result.returncode, result.stderr) == (0, "")
        pairs = _pairs(result.stdout)
        assert pairs["PROJECT"] == "KONFLUX"
        assert pairs["BINDING_ENV"] == (
            "RFE_CREATOR_BINDING_RFE_PROJECT=KONFLUX "
            "RFE_CREATOR_BINDING_RFE_ISSUE_TYPE='Feature Request'"
        )
        # the other type keeps its own project and gets no prefix
        member = _pairs(
            _cli("launch-vars", FAMILY, "create", "--workspace-root", str(tmp_path)).stdout
        )
        assert (member["PROJECT"], member["BINDING_ENV"]) == ("RHAISTRAT", "")

    def test_without_the_file_nothing_changes(self, tmp_path):
        for args in ((), ("--workspace-root", str(tmp_path))):
            pairs = _pairs(_cli("launch-vars", "rfe", "submit", *args).stdout)
            assert (pairs["PROJECT"], pairs["BINDING_ENV"]) == ("RHAIRFE", "")

    @pytest.mark.parametrize("args, env", [(("--headless",), {}), ((), {"CI": "true"})])
    def test_headless_does_not_read_the_file(self, tmp_path, args, env):
        _write(tmp_path, WORKSPACE_YAML)
        result = _cli(
            "launch-vars", "rfe", "submit", *args, "--workspace-root", str(tmp_path), env=env
        )
        assert (result.returncode, result.stderr) == (0, "")
        pairs = _pairs(result.stdout)
        assert (pairs["PROJECT"], pairs["BINDING_ENV"]) == ("RHAIRFE", "")

    def test_an_environment_override_wins_and_is_not_repeated(self, tmp_path):
        _write(tmp_path, WORKSPACE_YAML)
        env = {"RFE_CREATOR_BINDING_RFE_PROJECT": "ACME"}
        pairs = _pairs(
            _cli("launch-vars", "rfe", "submit", "--workspace-root", str(tmp_path), env=env).stdout
        )
        assert pairs["PROJECT"] == "ACME"
        assert pairs["BINDING_ENV"] == "RFE_CREATOR_BINDING_RFE_ISSUE_TYPE='Feature Request'"

    def test_the_shorthand_outranks_the_file_as_the_resolve_line_says(self, tmp_path):
        _write(tmp_path, WORKSPACE_YAML)
        root, env = str(tmp_path), {"JIRA_PROJECT": "ACME"}
        line = _cli("resolve", "--workspace-root", root, "RFE-001", env=env).stdout
        assert "binding override project=ACME" in line
        block = _cli("launch-vars", "rfe", "submit", "--workspace-root", root, env=env)
        assert _pairs(block.stdout)["BINDING_ENV"] == (
            "RFE_CREATOR_BINDING_RFE_ISSUE_TYPE='Feature Request'"
        )

    def test_the_function_without_a_workspace(self):
        reg = _shipped(env={"RFE_CREATOR_BINDING_RFE_PROJECT": "ACME"})
        block = dict(type_registry.launch_vars(reg.get("rfe"), "submit"))
        assert (block["PROJECT"], block["BINDING_ENV"]) == ("ACME", "")
        assert "BINDING_ENV" in type_registry.LAUNCH_KEYS

    def test_help_lists_the_options(self):
        result = _cli("launch-vars", "--help")
        assert "--workspace-root" in result.stdout and "--headless" in result.stdout


# ── end to end: the file moves submit.py to KONFLUX ─────────────────────────────

TASK = """\
---
rfe_id: RFE-001
title: Test RFE
priority: Major
status: Ready
---

## Problem Statement

Users need better logging for compliance audits.
"""

REVIEW = """\
---
rfe_id: RFE-001
score: 9
pass: true
recommendation: submit
feasibility: feasible
auto_revised: false
needs_attention: false
scores:
  what: 2
  why: 2
  open_to_how: 2
  not_a_task: 2
  right_sized: 1
---

Looks good.
"""


def test_submit_writes_where_the_workspace_binds(tmp_path):
    """/rfe-submit with no flags in a directory holding the file: Step 0 resolves rfe (an id
    names it here, as the legacy-default run would), the launch block's BINDING_ENV prefixes
    submit.py, and the dry-run plan creates under KONFLUX."""
    _write(tmp_path, WORKSPACE_YAML)
    arts = tmp_path / "artifacts"
    (arts / "rfe-tasks").mkdir(parents=True)
    (arts / "rfe-reviews").mkdir()
    (arts / "rfe-tasks" / "RFE-001.md").write_text(TASK, encoding="utf-8")
    (arts / "rfe-reviews" / "RFE-001-review.md").write_text(REVIEW, encoding="utf-8")
    block = _pairs(_cli("launch-vars", "rfe", "submit", "--workspace-root", str(tmp_path)).stdout)
    prefix = dict(word.split("=", 1) for word in shlex.split(block["BINDING_ENV"]))
    creds = {"JIRA_SERVER": "https://fake.atlassian.net", "JIRA_USER": "u", "JIRA_TOKEN": "t"}
    result = subprocess.run(
        [sys.executable, "scripts/submit.py", "--dry-run", "--type", "rfe"]
        + ["--artifacts-dir", str(arts)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=_clean_env(**creds, **prefix),
    )
    assert result.returncode == 0, result.stderr
    assert "binding override project=KONFLUX issue_type=Feature Request" in result.stderr
    assert "Would create KONFLUX Feature Request: Test RFE" in result.stdout


# ── the skills ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("stage", GENERIC_SKILLS)
def test_every_step_zero_passes_the_workspace_root(stage):
    body = (REPO_ROOT / ".claude" / "skills" / f"rfe-{stage}" / "SKILL.md").read_text()
    resolve_lines = [
        ln for ln in body.splitlines() if ln.startswith("python3 scripts/type_registry.py resolve ")
    ]
    assert resolve_lines and all(
        ln.startswith("python3 scripts/type_registry.py resolve --workspace-root . ")
        for ln in resolve_lines
    ), resolve_lines
    # the classification re-runs of rfe-create carry the flag too (every `resolve --…` does)
    assert body.count("resolve --") == body.count("resolve --workspace-root . "), stage
    launch = [
        ln
        for ln in body.splitlines()
        if ln.startswith("python3 scripts/type_registry.py launch-vars <type> ")
    ]
    assert launch == [
        f"python3 scripts/type_registry.py launch-vars <type> {stage} --workspace-root . "
        "[--headless]"
    ]
    assert "`BINDING_ENV=` line is not empty" in body
    assert "run every command exactly as written" in body
    if stage in STOPS_ON_BINDING_ENV:
        # never a prefix: the stop rule, its remedy before the first write, no `--headless` way
        # around it, and no copy of the prefixing sentence
        assert STOP_RULE in body and PREFIX_RULE not in body, stage
        assert "export the `BINDING_ENV` assignments" in body, stage
        assert body.index("stop here") < body.index(STOPS_ON_BINDING_ENV[stage]), stage
        assert "or pass `--headless`" not in body, stage
    else:
        assert PREFIX_RULE in body and STOP_RULE not in body, stage
    if stage == "create":
        # the idea classification runs on `legacy default` only: the file chose the type
        assert "A `workspace default` line is not the legacy default" in body
        assert "so this step does not run" in body


@pytest.mark.parametrize("prompt", ("fetch-agent", "review-agent", "revise-agent"))
def test_every_delegated_agent_prompt_applies_the_binding_prefix(prompt):
    """The launch block is only prompt text for a delegated agent, so each prompt that runs
    ``python3 scripts/`` commands tells its agent to prefix them with ``BINDING_ENV``."""
    prompts = REPO_ROOT / ".claude" / "skills" / "rfe-review" / "prompts"
    body = (prompts / f"{prompt}.md").read_text()
    assert "python3 scripts/" in body
    assert "`BINDING_ENV=` line is not empty" in body
    assert "before every `python3 scripts/` command" in body
    assert "run every command exactly as written" in body


@pytest.mark.parametrize(
    "skill, read_line",
    [
        ("split", "Read {SPLIT_RULES_PATH} and follow all instructions exactly."),
        ("review", "Read the file at <DIMENSION_<NAME>_PROMPT>"),
    ],
)
def test_every_launch_template_of_a_typed_prompt_hands_over_the_binding_rule(skill, read_line):
    """The split agents and the dimension agents run the type's own files, which carry no
    workspace-binding paragraph: the launch template that names the file hands them the rule."""
    body = (REPO_ROOT / ".claude" / "skills" / f"rfe-{skill}" / "SKILL.md").read_text()
    start = body.index(read_line)
    rule = body.index("before every `python3 scripts/` command that file names", start)
    assert rule - start < 400, skill
    assert "run every command exactly as written" in body[rule : rule + 200], skill


def test_an_entry_script_ignores_the_environment_twin(tmp_path):
    """submit.py run without --type (a production job) keeps the legacy default whatever
    RFE_CREATOR_DEFAULT_TYPE says: the rung lives in the resolve CLI only."""
    arts = tmp_path / "artifacts"
    (arts / "rfe-tasks").mkdir(parents=True)
    (arts / "rfe-reviews").mkdir()
    (arts / "rfe-tasks" / "RFE-001.md").write_text(TASK, encoding="utf-8")
    (arts / "rfe-reviews" / "RFE-001-review.md").write_text(REVIEW, encoding="utf-8")
    creds = {"JIRA_SERVER": "https://fake.atlassian.net", "JIRA_USER": "u", "JIRA_TOKEN": "t"}
    result = subprocess.run(
        [sys.executable, "scripts/submit.py", "--dry-run", "--artifacts-dir", str(arts)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=_clean_env(**creds, RFE_CREATOR_DEFAULT_TYPE=FAMILY),
    )
    assert result.returncode == 0, result.stderr
    assert "Would create RHAIRFE Feature Request: Test RFE" in result.stdout
    assert "workspace default" not in result.stdout + result.stderr
