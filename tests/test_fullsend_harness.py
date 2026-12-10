"""Pins the fullsend harness (``.fullsend/rfe-creator/``) to what CI can check before merge.

Nothing else in CI reads the YAML under ``.fullsend/``, so two mistakes reached a PR review
there (PR #229, issue #232):

* the harness models drifted off the eval pins. ``rfe-creator.yaml`` runs the pipeline with
  ``model:`` (the orchestrator) and ``env.sandbox.CLAUDE_CODE_SUBAGENT_MODEL`` (its
  subagents), and the evaluated configuration is ``models.skill`` / ``models.subagent`` in
  ``eval/config/skeleton.yaml`` (rendered into ``eval.yaml`` and ``eval-initiative.yaml``).
  The harness model changes only together with the eval configs. fullsend does not resolve
  aliases in ``CLAUDE_CODE_SUBAGENT_MODEL``, so an alias in ``model:`` next to a hard pin in
  the subagents lets the two diverge: both fields are full model ids;
* a provider supplied a credential that its openshell profile did not declare, which
  OpenShell rejects at ``provider create``, before the sandbox starts.

The checks are pure functions over the loaded YAML, so the negative cases feed them
modified copies of the real files.
"""

import copy
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parent.parent
FULLSEND_DIR = REPO / ".fullsend"
HARNESS = FULLSEND_DIR / "rfe-creator" / "rfe-creator.yaml"
SKELETON = REPO / "eval" / "config" / "skeleton.yaml"

MODEL_ALIASES = frozenset({"sonnet", "opus", "haiku"})

SYNC_HINT = (
    "The harness model and CLAUDE_CODE_SUBAGENT_MODEL move together with the eval configs "
    "(models.skill / models.subagent in eval/config/skeleton.yaml; see the comment above "
    "model: in .fullsend/rfe-creator/rfe-creator.yaml). fullsend does not alias-resolve "
    "CLAUDE_CODE_SUBAGENT_MODEL, so both fields must be full model ids."
)


def _load(path):
    return yaml.safe_load(Path(path).read_text())


def _harness_models(harness):
    return harness.get("model"), harness.get("env", {}).get("sandbox", {}).get(
        "CLAUDE_CODE_SUBAGENT_MODEL"
    )


def model_pin_problems(harness, skeleton):
    """Mismatches between the harness models and the eval pins."""
    model, subagent = _harness_models(harness)
    pins = skeleton["models"]
    problems = []
    if model != pins["skill"]:
        problems.append(f"model: {model!r} != skeleton models.skill {pins['skill']!r}")
    if subagent != pins["subagent"]:
        problems.append(
            f"env.sandbox.CLAUDE_CODE_SUBAGENT_MODEL: {subagent!r} "
            f"!= skeleton models.subagent {pins['subagent']!r}"
        )
    return problems


def model_alias_problems(harness):
    """Harness model fields that are missing or a bare alias."""
    model, subagent = _harness_models(harness)
    problems = []
    for field, value in (
        ("model", model),
        ("env.sandbox.CLAUDE_CODE_SUBAGENT_MODEL", subagent),
    ):
        if not isinstance(value, str) or not value:
            problems.append(f"{field} is not set")
        elif value.strip().lower() in MODEL_ALIASES:
            problems.append(f"{field} is the bare alias {value!r}")
    return problems


def _is_local(entry):
    """A provider/profile entry that names a file (``vertex-ai`` and the like are built-ins)."""
    return "/" in entry or entry.endswith((".yaml", ".yml"))


def credential_problems(harness, load=_load, base=FULLSEND_DIR):
    """Provider credentials that their openshell profile does not declare."""
    profiles = {}
    for entry in harness.get("openshell", {}).get("profiles", []) or []:
        profile = load(base / entry)
        profiles[profile["id"]] = profile
    problems = []
    for entry in harness.get("providers", []) or []:
        if not _is_local(entry):
            continue
        provider = load(base / entry)
        profile = profiles.get(provider.get("type"))
        if profile is None:
            problems.append(
                f"{entry}: no openshell profile with id {provider.get('type')!r} "
                f"(listed profiles: {sorted(profiles)})"
            )
            continue
        declared = {
            var
            for credential in profile.get("credentials", []) or []
            for var in credential.get("env_vars", []) or []
        }
        for key in provider.get("credentials", {}) or {}:
            if key not in declared:
                problems.append(
                    f"{entry}: credential {key!r} is not in any credentials[].env_vars "
                    f"of profile {profile['id']!r} (declared: {sorted(declared)})"
                )
    return problems


@pytest.fixture(scope="module")
def harness():
    return _load(HARNESS)


@pytest.fixture(scope="module")
def skeleton():
    return _load(SKELETON)


@pytest.fixture
def pinned(harness, skeleton):
    """The real harness with both models on the eval pins: the negative cases' baseline."""
    pinned = copy.deepcopy(harness)
    pinned["model"] = skeleton["models"]["skill"]
    pinned["env"]["sandbox"]["CLAUDE_CODE_SUBAGENT_MODEL"] = skeleton["models"]["subagent"]
    return pinned


class TestHarnessModels:
    def test_harness_models_match_eval_pins(self, harness, skeleton):
        problems = model_pin_problems(harness, skeleton)
        assert not problems, "\n".join(problems + [SYNC_HINT])

    def test_harness_models_not_aliases(self, harness):
        problems = model_alias_problems(harness)
        assert not problems, "\n".join(problems + [SYNC_HINT])

    def test_mismatched_model_fails(self, pinned, skeleton):
        changed = copy.deepcopy(pinned)
        changed["model"] = "claude-other-model"
        assert model_pin_problems(changed, skeleton) == [
            f"model: 'claude-other-model' != skeleton models.skill {skeleton['models']['skill']!r}"
        ]

    def test_mismatched_subagent_model_fails(self, pinned, skeleton):
        changed = copy.deepcopy(pinned)
        changed["env"]["sandbox"]["CLAUDE_CODE_SUBAGENT_MODEL"] = "claude-other-model"
        problems = model_pin_problems(changed, skeleton)
        assert len(problems) == 1
        assert "CLAUDE_CODE_SUBAGENT_MODEL" in problems[0]

    @pytest.mark.parametrize("alias", sorted(MODEL_ALIASES))
    def test_alias_model_fails(self, pinned, alias):
        changed = copy.deepcopy(pinned)
        changed["model"] = alias
        assert model_alias_problems(changed) == [f"model is the bare alias {alias!r}"]

    def test_alias_subagent_model_fails(self, pinned):
        changed = copy.deepcopy(pinned)
        changed["env"]["sandbox"]["CLAUDE_CODE_SUBAGENT_MODEL"] = "sonnet"
        assert model_alias_problems(changed) == [
            "env.sandbox.CLAUDE_CODE_SUBAGENT_MODEL is the bare alias 'sonnet'"
        ]

    def test_missing_subagent_model_fails(self, pinned):
        changed = copy.deepcopy(pinned)
        del changed["env"]["sandbox"]["CLAUDE_CODE_SUBAGENT_MODEL"]
        assert model_alias_problems(changed) == [
            "env.sandbox.CLAUDE_CODE_SUBAGENT_MODEL is not set"
        ]


BASH_BUDGET_VARS = ("BASH_DEFAULT_TIMEOUT_MS", "BASH_MAX_TIMEOUT_MS")


def bash_budget_problems(harness):
    """The sandbox's Bash budget: both variables set, positive millisecond integers, equal
    to each other. The production agentic-ci job forwards the same pair (rfe-autofixer's
    .claude template, 600000); the barrier (wait-for-wave) blocks for the default minus a
    margin, capped by the max, so an absent or unequal pair changes how often the
    orchestrator returns to the model, and with it the cost and the trace (AISDLC-662).
    Positive, because the barrier treats a non-positive budget as unset and falls back to
    its 90-second block: "0" would pass a digits-only check and lose the 570 seconds."""
    sandbox = harness.get("env", {}).get("sandbox", {})
    problems = []
    for name in BASH_BUDGET_VARS:
        value = sandbox.get(name)
        if not isinstance(value, str) or not value.isdigit() or int(value) <= 0:
            problems.append(
                f"env.sandbox.{name} is not a positive millisecond integer string: {value!r}"
            )
    if not problems and sandbox[BASH_BUDGET_VARS[0]] != sandbox[BASH_BUDGET_VARS[1]]:
        problems.append(
            "env.sandbox.BASH_DEFAULT_TIMEOUT_MS and BASH_MAX_TIMEOUT_MS differ: "
            f"{sandbox[BASH_BUDGET_VARS[0]]!r} != {sandbox[BASH_BUDGET_VARS[1]]!r}"
        )
    return problems


class TestBashBudget:
    def test_harness_forwards_the_bash_budget(self, harness):
        problems = bash_budget_problems(harness)
        assert not problems, "\n".join(problems)

    def test_missing_budget_fails(self, harness):
        changed = copy.deepcopy(harness)
        del changed["env"]["sandbox"]["BASH_MAX_TIMEOUT_MS"]
        assert bash_budget_problems(changed) == [
            "env.sandbox.BASH_MAX_TIMEOUT_MS is not a positive millisecond integer string: None"
        ]

    def test_unequal_budget_fails(self, harness):
        changed = copy.deepcopy(harness)
        changed["env"]["sandbox"]["BASH_MAX_TIMEOUT_MS"] = "120000"
        problems = bash_budget_problems(changed)
        assert len(problems) == 1 and "differ" in problems[0]

    def test_non_integer_budget_fails(self, harness):
        changed = copy.deepcopy(harness)
        changed["env"]["sandbox"]["BASH_DEFAULT_TIMEOUT_MS"] = 600000
        assert bash_budget_problems(changed) == [
            "env.sandbox.BASH_DEFAULT_TIMEOUT_MS is not a positive millisecond integer string:"
            " 600000"
        ]

    def test_zero_budget_fails(self, harness):
        # The barrier reads a non-positive budget as unset: "0" would keep the 90-second block.
        changed = copy.deepcopy(harness)
        for name in BASH_BUDGET_VARS:
            changed["env"]["sandbox"][name] = "0"
        problems = bash_budget_problems(changed)
        assert len(problems) == 2 and all("positive" in p for p in problems)


class TestProviderCredentials:
    def test_provider_credentials_declared(self, harness):
        problems = credential_problems(harness)
        assert not problems, "\n".join(problems)

    def test_harness_lists_a_local_provider(self, harness):
        # Guards the check above against passing vacuously.
        assert any(_is_local(entry) for entry in harness["providers"])

    def _loader_with(self, mutate):
        """A loader returning the real files, with ``mutate(path, data)`` applied."""

        def load(path):
            data = copy.deepcopy(_load(path))
            mutate(Path(path).relative_to(FULLSEND_DIR).as_posix(), data)
            return data

        return load

    def test_removed_profile_credentials_fails(self, harness):
        profiles = set(harness["openshell"]["profiles"])

        def mutate(entry, data):
            if entry in profiles:
                data.pop("credentials", None)

        problems = credential_problems(harness, load=self._loader_with(mutate))
        assert problems
        assert all("is not in any credentials[].env_vars" in p for p in problems)

    def test_undeclared_provider_credential_fails(self, harness):
        def mutate(entry, data):
            if entry == "rfe-creator/jira-provider.yaml":
                data["credentials"]["JIRA_OTHER_TOKEN"] = "${JIRA_OTHER_TOKEN}"

        problems = credential_problems(harness, load=self._loader_with(mutate))
        assert any("'JIRA_OTHER_TOKEN'" in p for p in problems)

    def test_provider_without_matching_profile_fails(self, harness):
        def mutate(entry, data):
            if entry == "rfe-creator/jira-provider.yaml":
                data["type"] = "not-a-profile"

        problems = credential_problems(harness, load=self._loader_with(mutate))
        assert len(problems) == 1
        assert "no openshell profile with id 'not-a-profile'" in problems[0]

    def test_builtin_providers_are_skipped(self):
        assert not _is_local("vertex-ai")
        assert _is_local("rfe-creator/jira-provider.yaml")


class TestPreScriptRegistryFailure:
    """``pre-rfe-creator.sh`` must fail when the type registry cannot be read.

    The script used to run ``for t in $(python3 scripts/type_registry.py list)``: a
    command substitution inside a ``for`` list does not trip ``set -e``, so a registry
    failure ran the loop zero times, vendored nothing and still exited 0. The sandbox
    (``RFE_SKIP_BOOTSTRAP=1``) then failed on every typed launch with no useful error at
    the pre-script. Both cases run the real script against a temp checkout whose
    ``scripts/`` is a copy of ``type_registry.py`` with no (or an empty) ``types/`` beside
    it, which is the observed workspace shape.
    """

    PRE_SCRIPT = FULLSEND_DIR / "rfe-creator" / "pre-rfe-creator.sh"

    @staticmethod
    def _checkout(tmp_path, with_types_dir):
        scripts = tmp_path / "scripts"
        scripts.mkdir()
        shutil.copy(REPO / "scripts" / "type_registry.py", scripts / "type_registry.py")
        if with_types_dir:
            (tmp_path / "types").mkdir()
        return tmp_path

    def _run(self, checkout):
        env = {**os.environ, "TARGET_REPO_DIR": str(checkout)}
        return subprocess.run(
            ["bash", str(self.PRE_SCRIPT)], capture_output=True, text=True, env=env
        )

    def test_registry_error_aborts_with_its_message(self, tmp_path):
        result = self._run(self._checkout(tmp_path, with_types_dir=False))
        assert result.returncode != 0
        assert "type root not found" in result.stderr
        assert "pre-script: complete" not in result.stdout

    def test_empty_registry_aborts_naming_the_likely_cause(self, tmp_path):
        result = self._run(self._checkout(tmp_path, with_types_dir=True))
        assert result.returncode != 0
        assert "listed no types" in result.stderr
        assert "no types/ directory beside scripts/" in result.stderr
        assert "pre-script: complete" not in result.stdout

    def test_an_optional_architecture_fetch_failure_does_not_abort(self, tmp_path):
        """The architecture context is required: false: a transient GitHub failure keeps the
        run going (the script may exit non-zero, the host pre-script must not)."""
        checkout = self._checkout(tmp_path, with_types_dir=True)
        shutil.copytree(REPO / "types" / "rfe", checkout / "types" / "rfe")
        (checkout / "scripts" / "bootstrap.sh").write_text("#!/bin/sh\nexit 0\n")
        fetch = checkout / "scripts" / "fetch-architecture-context.sh"
        fetch.write_text('#!/bin/sh\necho "ERROR: could not fetch" >&2\nexit 1\n')
        result = self._run(checkout)
        assert result.returncode == 0, result.stderr
        assert "WARN: architecture context unavailable" in result.stderr
        assert "pre-script: complete" in result.stdout


class TestPreScriptArchitectureFetch:
    """The sandbox skips every fetch (``RFE_SKIP_BOOTSTRAP=1``), so the host pre-script must
    fetch each type's own architecture context (``pipeline.context_sources`` with
    ``--repo/--path/--dest``), not only the RHOAI default. Stub bootstrap and fetch scripts
    record their argv; the real registry and descriptors decide what runs."""

    PRE_SCRIPT = FULLSEND_DIR / "rfe-creator" / "pre-rfe-creator.sh"

    def test_each_types_own_source_is_fetched_once(self, tmp_path):
        scripts = tmp_path / "scripts"
        scripts.mkdir()
        shutil.copy(REPO / "scripts" / "type_registry.py", scripts / "type_registry.py")
        shutil.copytree(REPO / "types", tmp_path / "types")
        log = tmp_path / "calls.log"
        for name in ("bootstrap.sh", "fetch-architecture-context.sh"):
            (scripts / name).write_text(f'echo "{name} $*" >> "{log}"\n')
        env = {**os.environ, "TARGET_REPO_DIR": str(tmp_path)}
        result = subprocess.run(
            ["bash", str(self.PRE_SCRIPT)], capture_output=True, text=True, env=env
        )
        assert result.returncode == 0, result.stderr
        calls = log.read_text().splitlines()
        assert calls.count("fetch-architecture-context.sh ") == 1  # the RHOAI default
        assert (
            calls.count(
                "fetch-architecture-context.sh --repo https://github.com/fullsend-ai/react-shopping-cart"
                " --path docs/architecture --dest .context/react-shopping-cart-architecture"
            )
            == 1
        )
        # one bootstrap per REGISTERED type: a type family (abstract: true) is never run
        types = sorted(
            path.parent.name
            for path in (tmp_path / "types").glob("*/type.yaml")
            if not yaml.safe_load(path.read_text(encoding="utf-8")).get("abstract")
        )
        assert sorted(c.split()[-1] for c in calls if c.startswith("bootstrap.sh ")) == types


class TestFetchArchitectureContextGuards:
    """fetch-architecture-context.sh with arguments is allowlisted in .claude/settings.json, so
    it refuses anything but a source a registered type declares, before any git command."""

    SCRIPT = REPO / "scripts" / "fetch-architecture-context.sh"

    def _run(self, *args):
        env = {k: v for k, v in os.environ.items() if k != "RFE_SKIP_BOOTSTRAP"}
        return subprocess.run(
            ["bash", str(self.SCRIPT), *args], capture_output=True, text=True, env=env, cwd=REPO
        )

    @pytest.mark.parametrize(
        "args, message",
        [
            (["--dest"], "--dest needs a value"),
            (["--repo", "x", "--path"], "--path needs a value"),
            (["--repo", "x", "--path", "d", "--dest", ".context/../x"], "must not contain '..'"),
            (["--repo", "x", "--path", "../d", "--dest", ".context/x"], "--path must be relative"),
            (["--repo", "-u", "--path", "d", "--dest", ".context/x"], "must not start with '-'"),
            (
                [
                    "--repo",
                    "https://github.com/example/other",
                    "--path",
                    "docs",
                    "--dest",
                    ".context/x",
                ],
                "no registered type declares this architecture source",
            ),
        ],
    )
    def test_refused_before_any_git_command(self, args, message):
        result = self._run(*args)
        assert result.returncode == 2, result.stderr
        assert message in result.stderr
