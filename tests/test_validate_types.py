#!/usr/bin/env python3
"""Tests for scripts/validate_types.py — the descriptor contract enforcer (design §3.3).

Gate 1 (always): JSON Schema, repo-relative references exist, score_fields, the
verify_phase error stub, cross-type invariants on EFFECTIVE bindings (§3.2.1).
Gate 2 (--with-deps): rubric path and scorer agent inside the assess checkout.
Gate 3 (--verify --type T): gate 1 for one type, one-line diagnosis (unwired in PR-1).

Mutation tests copy the shipped descriptors into a tmp root and drive the Python
API (``validate_all``); repo-relative references still resolve against this checkout
via ``repo_root``. The CLI is exercised by ``python3 scripts/validate_types.py`` from
the repo root and by ``main()`` in-process where cwd matters (--assess-dir default).

Also here: the paper epic descriptor (Q18: schema-valid, never registered) and the
design's "extra types" CI test (a drop-in third type discovered by the registry AND
passing every gate-1 check).
"""

import copy
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import jsonschema
import pytest
import yaml

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

import generate_eval_config  # noqa: E402
import type_registry  # noqa: E402
import validate_types  # noqa: E402
import verify_phase  # noqa: E402
from validate_types import (  # noqa: E402
    Finding,
    MissingDependencyError,
    Report,
    build_error_stub,
    validate_all,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
TYPES_ROOT = REPO_ROOT / "types"
SCHEMA_PATH = TYPES_ROOT / "_schema" / "type.schema.json"
SCRIPT = "scripts/validate_types.py"
EPIC_FIXTURE = REPO_ROOT / "tests" / "fixtures" / "types" / "epic" / "type.yaml"
FIXTURES_TYPES_ROOT = EPIC_FIXTURE.parent.parent
STRAT_INPUTS_FIXTURE = FIXTURES_TYPES_ROOT / "strategy-inputs.yaml"
# A live repo file to stand in for an embedded (repo: self) rubric in D3 tests.
SELF_RUBRIC_PATH = ".claude/skills/rfe-review/prompts/review-agent.md"
# The shipped registry (AISDLC-851): `initiative` is a type FAMILY (abstract: checked, never
# a registered type) and `initiative-rhaistrat` its sole member. A member-own key (identity,
# dirs, query, results_subdir, eval.config, the alignment condition) is mutated on the MEMBER
# file, an inherited one on the FAMILY file; every finding is asserted under the member.
MEMBER = "initiative-rhaistrat"
FAMILY = "initiative"
SHIPPED = ("rfe", MEMBER)  # registered names
SHIPPED_DIRS = ("rfe", FAMILY, MEMBER)  # descriptor directories a copied root needs
RSC = "react-shopping-cart"  # the Shop RFE type, shipped beside the two above
OK_LINE = (
    "OK: 3 type(s) valid: rfe, initiative-rhaistrat, react-shopping-cart; "
    "1 family(ies) checked: initiative\n"
)

RFE_RUBRIC = "skills/assess-rfe/scripts/agent_prompt.md"
INITIATIVE_RUBRIC = "skills/assess-initiative/scripts/agent_prompt.md"


# ── helpers ──────────────────────────────────────────────────────────────────────


@pytest.fixture(autouse=True)
def _no_binding_env(monkeypatch):
    """In-process main() reads os.environ: keep the developer's seams out."""
    for key in list(os.environ):
        if key.startswith("RFE_CREATOR_"):
            monkeypatch.delenv(key)


def _read_yaml(path):
    with open(path, encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def _write_yaml(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        yaml.safe_dump(data, fh, sort_keys=False, allow_unicode=True)
    return path


def _copy_types(dest, names=SHIPPED_DIRS, with_schema=True):
    dest.mkdir(parents=True, exist_ok=True)
    for name in names:
        shutil.copytree(TYPES_ROOT / name, dest / name)
    if with_schema:
        shutil.copytree(TYPES_ROOT / "_schema", dest / "_schema")
    return dest


def _mutate(root, name, fn):
    """Load <root>/<name>/type.yaml, apply fn(data) in place, write it back."""
    path = root / name / "type.yaml"
    data = _read_yaml(path)
    fn(data)
    _write_yaml(path, data)
    return path


def _validate(root, **kw):
    kw.setdefault("extra_roots", [])
    kw.setdefault("env", {})
    kw.setdefault("repo_root", REPO_ROOT)
    return validate_all(root=root, **kw)


def _messages(report, type_=None):
    return [f.message for f in report.findings if type_ is None or f.type == type_]


def _find(report, stem, type_=None):
    """The findings whose message contains ``stem`` (optionally under one type)."""
    return [f for f in report.findings if stem in f.message and (type_ is None or f.type == type_)]


def _assert_finding(report, stem, type_=None):
    hits = _find(report, stem, type_)
    assert hits, (
        f"no finding containing {stem!r}"
        + (f" under type {type_!r}" if type_ else "")
        + f"; got: {report.lines()}"
    )
    assert not report.ok
    return hits


def _clean_env(**extra):
    """Developer seams and the headless/CI markers (which gate RFE_CREATOR_EXTRA_TYPES)
    stay out of subprocess tests."""
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("RFE_CREATOR_") and k not in type_registry.HEADLESS_MARKER_VARS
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


@pytest.fixture
def types_copy(tmp_path):
    return _copy_types(tmp_path / "types")


def _touch(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("# stub\n")


def _fake_assess_checkout(base, rfe=True, initiative_rubric=True, initiative_agent=True):
    """A .context/assess-rfe-shaped tree (pattern of tests/test_bootstrap_assess.py)."""
    ctx = base / ".context" / "assess-rfe"
    ctx.mkdir(parents=True, exist_ok=True)
    if rfe:
        _touch(ctx / RFE_RUBRIC)
        _touch(ctx / "agents" / "rfe-scorer.md")
    if initiative_rubric:
        _touch(ctx / INITIATIVE_RUBRIC)
    if initiative_agent:
        _touch(ctx / "agents" / "initiative-scorer.md")
    return ctx


def _third_type(root, name="docs"):
    """A complete drop-in descriptor derived from rfe with a disjoint identity.

    Every cross-type invariant is satisfied: its own (project, issue_type), local
    prefix/pattern/id field, dirs, poll/state/report prefixes, snapshot prefix and
    classification signals.
    Prompt/eval references stay rfe's live files, which exist in this checkout.
    """
    data = _read_yaml(TYPES_ROOT / "rfe" / "type.yaml")
    data["type"] = name
    data["display"] = {"entity": "Doc", "entity_plural": "Docs"}
    data["identity"] = {
        "tracker": "jira",
        "jira": {
            "project": "RHAIDOCS",
            "issue_type": "Documentation Request",
            "key_prefixes": ["RHAIDOCS-"],
        },
        "local_prefix": "DOC-",
        "local_id_pattern": r"^DOC-\d+$",
        "id_field": "doc_id",
    }
    data["dirs"] = {
        "tasks": "artifacts/doc-tasks",
        "originals": "artifacts/doc-originals",
        "reviews": "artifacts/doc-reviews",
    }
    conv = data["conventions"]
    conv["type_label"] = "Doc"
    conv["label_prefix"] = "docs-creator"
    conv["labels"] = {
        key: value.replace("rfe-creator", "docs-creator")
        if isinstance(value, str)
        else {k: v.replace("rfe-creator", "docs-creator") for k, v in value.items()}
        for key, value in conv["labels"].items()
    }
    conv["comment_prefix"] = "[Docs Creator]"
    conv["query_default"] = 'project = RHAIDOCS AND issuetype = "Documentation Request"'
    conv["parent_key_patterns"] = [r"DOC-\d+", r"RHAIDOCS-\d+"]
    data["pipeline"]["poll_prefix"] = "docs-"
    data["pipeline"]["state_prefix"] = "docs-"
    data["pipeline"]["rubric"]["export"] = "artifacts/docs-rubric.md"
    data["snapshot"] = {
        "prefix": "docs-snapshot-",
        "report_prefix": "docs-run-",
        "results_subdir": "docs",
    }
    data["reporting"]["item_key"] = "per_doc"
    data["eval"]["mlflow_experiment"] = "docs-speedrun-eval"
    # Its own classification block (AISDLC-189): a copied one would share every signal with
    # rfe, which cross rule 7 refuses, as it should for a real copy.
    data["classification"] = {
        "summary": "A request for product documentation: a page, a guide or a reference that "
        "readers of the product are missing",
        "driver": "a technical writer or a support engineer relaying readers",
        "signals": [
            "a missing or outdated page, guide or reference",
            "readers cannot find how to do something that the product supports",
            "a docs portal, a book or a release note as the deliverable",
        ],
        "counter_signals": ["a product capability that does not exist yet"],
        "examples": ["Readers need a how-to for serving a model from a private registry"],
    }
    # The quality judge is named <type>_quality (generate_eval_config); a copied rfe_quality
    # threshold would be a gate-1 finding ("thresholds name judges the config does not define").
    data["eval"]["thresholds"][f"{name}_quality"] = data["eval"]["thresholds"].pop("rfe_quality")
    _write_yaml(root / name / "type.yaml", data)
    # The eval fragment and pairwise prompt are gate-1 inputs since PR-4 (the fragment renders
    # with the shared skeleton; the in-sync check is CLI-only, so no committed config is needed).
    shutil.copytree(TYPES_ROOT / "rfe" / "eval", root / name / "eval")
    return root


# ── shipped descriptors ──────────────────────────────────────────────────────────


class TestShipped:
    def test_python_api_ok(self):
        report = _validate(TYPES_ROOT)
        assert report.ok, report.lines()
        assert report.types == ["rfe", MEMBER, RSC]
        assert report.findings == []

    def test_cli_exit_0_and_ok_line(self):
        result = _cli()
        assert result.returncode == 0, result.stdout + result.stderr
        assert result.stdout == OK_LINE
        assert result.stderr == ""

    def test_cli_json_shape_ok(self):
        result = _cli("--json")
        assert result.returncode == 0
        assert json.loads(result.stdout) == {
            "ok": True,
            "types": ["rfe", MEMBER, RSC],
            "families": [FAMILY],
            "errors": [],
        }

    def test_default_root_is_the_shipped_types_dir(self):
        assert validate_all(extra_roots=[], env={}).ok

    def test_report_to_dict_and_lines_shape(self):
        report = Report(
            ["rfe"], [Finding("rfe", "boom"), Finding("*", "cross", 1, frozenset({"rfe"}))]
        )
        assert not report.ok
        assert report.lines() == ["ERROR rfe: boom", "ERROR *: cross"]
        assert report.to_dict() == {
            "ok": False,
            "types": ["rfe"],
            "errors": [{"type": "rfe", "message": "boom"}, {"type": "*", "message": "cross"}],
        }

    def test_cli_json_on_failure_lists_errors(self, types_copy):
        _mutate(types_copy, FAMILY, lambda d: d["pipeline"].__setitem__("poll_prefix", ""))
        result = _cli("--root", str(types_copy), "--json")
        assert result.returncode == 1
        payload = json.loads(result.stdout)
        assert payload["ok"] is False
        assert payload["types"] == ["rfe", MEMBER]
        assert payload["errors"] == [
            {
                "type": "*",
                "message": "pipeline.poll_prefix is empty for type 'initiative-rhaistrat' (an "
                "empty "
                "prefix is grandfathered for type 'rfe' only)",
            }
        ]

    def test_cli_text_on_failure_prints_error_lines_and_summary(self, types_copy):
        _mutate(types_copy, FAMILY, lambda d: d["pipeline"].__setitem__("poll_prefix", ""))
        result = _cli("--root", str(types_copy))
        assert result.returncode == 1
        assert result.stdout.startswith(
            "ERROR *: pipeline.poll_prefix is empty for type 'initiative-rhaistrat'"
        )
        assert "validate_types: 1 finding(s) across 2 type(s)" in result.stderr


# ── gate 1: JSON Schema ──────────────────────────────────────────────────────────


class TestSchemaGate:
    def test_shipped_schema_is_a_valid_draft_2020_12_schema(self):
        with open(SCHEMA_PATH, encoding="utf-8") as fh:
            schema = json.load(fh)
        jsonschema.Draft202012Validator.check_schema(schema)
        assert schema["$schema"].startswith("https://json-schema.org/draft/2020-12")

    def test_unknown_top_level_key(self, types_copy):
        _mutate(types_copy, "rfe", lambda d: d.__setitem__("bogus", 1))
        report = _validate(types_copy)
        hits = _assert_finding(report, "schema: $: Additional properties are not allowed", "rfe")
        assert "'bogus' was unexpected" in hits[0].message

    def test_missing_required_block(self, types_copy):
        _mutate(types_copy, FAMILY, lambda d: d.pop("reporting"))
        _assert_finding(_validate(types_copy), "'reporting' is a required property", MEMBER)

    def test_schema_version_is_pinned_to_1(self, types_copy):
        _mutate(types_copy, "rfe", lambda d: d.__setitem__("schema_version", 2))
        _assert_finding(_validate(types_copy), "schema: $.schema_version: 1 was expected", "rfe")

    def test_tmp_root_without_schema_falls_back_to_the_shipped_one(self, tmp_path):
        root = _copy_types(tmp_path / "types", with_schema=False)
        assert _validate(root).ok
        _mutate(root, "rfe", lambda d: d.__setitem__("schema_version", 2))
        assert validate_types.find_schema_file(root) == SCHEMA_PATH
        _assert_finding(_validate(root), "schema_version: 1 was expected", "rfe")

    def test_root_schema_takes_precedence(self, types_copy):
        assert (
            validate_types.find_schema_file(types_copy)
            == types_copy / "_schema" / "type.schema.json"
        )

    def test_invalid_schema_file_is_a_registry_level_finding(self, types_copy):
        (types_copy / "_schema" / "type.schema.json").write_text(json.dumps({"type": "nope"}))
        report = _validate(types_copy)
        hits = _assert_finding(report, "is not a valid JSON Schema", "*")
        assert len(hits) == 1

    def test_both_binding_blocks_violate_one_of(self, types_copy):
        def both(d):
            d["identity"]["github"] = {"repo": "acme/x", "kind": "issue", "alias_prefix": "GH-"}

        _mutate(types_copy, "rfe", both)
        hits = _assert_finding(_validate(types_copy), "schema: $.identity: violates oneOf", "rfe")
        assert "closest sub-error" in hits[0].message

    def test_type_field_mismatch_is_a_load_failure(self, tmp_path):
        root = tmp_path / "types"
        shutil.copytree(TYPES_ROOT / "rfe", root / "feature")
        report = _validate(root)
        assert report.types == []
        hits = _assert_finding(report, "cannot load type registry", "*")
        assert "does not match its directory name 'feature'" in hits[0].message

    def test_duplicate_type_across_roots_is_a_load_failure(self, tmp_path):
        extra = _copy_types(tmp_path / "extra", names=("rfe",), with_schema=False)
        report = _validate(TYPES_ROOT, extra_roots=[extra])
        _assert_finding(report, "cannot load type registry: duplicate type 'rfe'", "*")

    def test_root_without_descriptors_is_a_finding_not_a_vacuous_pass(self, tmp_path):
        """make lint / lint.yml depend on the exit code: a mis-set --root or a checkout
        without types/ must fail, never print 'OK: 0 type(s) valid:'."""
        root = tmp_path / "types"
        shutil.copytree(TYPES_ROOT / "_schema", root / "_schema")
        report = _validate(root)
        assert report.ok is False
        assert report.types == []
        assert report.lines() == [
            f"ERROR *: no type descriptors found under {root} (expected <root>/<name>/type.yaml)"
        ]
        result = _cli("--root", str(root))
        assert result.returncode == 1
        assert result.stdout.startswith("ERROR *: no type descriptors found under")
        empty = tmp_path / "empty"
        empty.mkdir()
        assert _cli("--root", str(empty)).returncode == 1

    def test_empty_key_prefixes_is_rejected(self, types_copy):
        """PR1-03: the write prefix is key_prefixes[0]; an empty list has none."""
        _mutate(types_copy, "rfe", lambda d: d["identity"]["jira"].__setitem__("key_prefixes", []))
        _assert_finding(
            _validate(types_copy),
            "schema: $.identity.jira.key_prefixes: [] should be non-empty",
            "rfe",
        )

    def test_missing_local_id_pattern_is_rejected(self, types_copy):
        """PR1-03: local_id_pattern is the authoritative local-id grammar, never optional."""
        _mutate(types_copy, "rfe", lambda d: d["identity"].pop("local_id_pattern"))
        _assert_finding(
            _validate(types_copy),
            "schema: $.identity: 'local_id_pattern' is a required property",
            "rfe",
        )

    def test_github_binding_sample_validates_and_passes_gate_1(self, tmp_path):
        """PR1-12: the design §8.6 GitHub-backed 'docs request' sample (completed with the
        two identity fields §8.6 elides) is schema-valid and passes every gate-1 rule."""
        extra = _third_type(tmp_path / "extra")

        def to_github(d):
            d["identity"] = {
                "tracker": "github",
                "github": {
                    "repo": "opendatahub-io/model-registry",
                    "kind": {"type_label": "type: docs-request"},
                    "alias_prefix": "MRDOC-",
                    "labels_defined": [{"name": "docs-request-ignore", "color": "ededed"}],
                    "state_map": {
                        "approved": "docs-request-approved",
                        "close_superseded": "not_planned",
                    },
                    "priority": "omit",
                },
                "local_prefix": "DOC-",
                "local_id_pattern": r"^DOC-\d+$",
                "id_field": "doc_id",
            }
            d["conventions"]["query_default"] = (
                'repo:opendatahub-io/model-registry is:issue label:"type: docs-request"'
            )

        _mutate(extra, "docs", to_github)
        report = _validate(TYPES_ROOT, extra_roots=[extra])
        assert report.ok, report.lines()
        binding = (
            type_registry.load(root=TYPES_ROOT, extra_roots=[extra], env={}).get("docs").binding()
        )
        assert binding["tracker"] == "github"
        assert binding["key_prefixes"] == ["MRDOC-"]  # alias_prefix is the single read/write prefix
        assert binding["priority"] == "omit"

    def test_context_exists_dimension_and_extra_scores_are_accepted(self, types_copy):
        """PR1-18: PR #100's JTBD dimension shape — condition {context_exists}, setup,
        skip_stub — and schema.review.extra_scores are schema-valid and pass gate 1."""

        def add_jtbd(d):
            prompt = d["pipeline"]["dimensions"][0]["prompt"]  # a live file: gate 1 checks it
            d["pipeline"]["dimensions"].append(
                {
                    "name": "jtbd",
                    "prompt": prompt,
                    "blocking": False,
                    "condition": {"context_exists": ".context/jtbd-registry/index.yaml"},
                    "setup": "scripts/fetch-jtbd-registry.sh",
                    "skip_stub": {"result": "skipped", "reason": "no JTBD registry"},
                }
            )
            d["schema"]["review"]["extra_scores"] = ["jtbd_alignment"]

        _mutate(types_copy, "rfe", add_jtbd)
        report = _validate(types_copy)
        assert report.ok, report.lines()

    def test_missing_root_is_a_load_failure(self, tmp_path):
        report = _validate(tmp_path / "nope")
        _assert_finding(report, "cannot load type registry: type root not found", "*")


# ── gate 1: per-type checks ──────────────────────────────────────────────────────


class TestPerTypeGate:
    def test_every_stage_needs_its_generic_skill(self, types_copy):
        """PR-5c: `pipeline.stages` is an OPEN list validated against the generic skill tree —
        an entry without `.claude/skills/rfe-<stage>/SKILL.md` is a gate-1 finding (the shipped
        lists pass: one body per stage)."""
        _mutate(types_copy, "rfe", lambda d: d["pipeline"]["stages"].append("decompose"))
        report = _validate(types_copy)
        hits = _assert_finding(
            report, "pipeline.stages[6]: no generic skill for stage 'decompose'", "rfe"
        )
        assert ".claude/skills/rfe-decompose/SKILL.md not found" in hits[0].message
        assert not _find(report, "no generic skill", MEMBER)
        assert not _find(_validate(types_copy, repo_root=REPO_ROOT), "no generic skill", MEMBER)

    def test_stage_skill_gate_reads_the_plugin_tree_not_the_descriptor_root(self, types_copy):
        """The generic bodies live under the plugin root even for a drop-in root: a copy of the
        shipped descriptors under tmp validates against the checkout's skill tree."""
        assert (
            validate_types.stage_skill_messages(
                type_registry.load(root=types_copy, extra_roots=[], env={}).get("rfe"), REPO_ROOT
            )
            == []
        )
        stages = ["create", "review", "submit", "split", "auto-fix", "speedrun"]
        assert validate_types.stage_skill_messages(
            type_registry.load(root=types_copy, extra_roots=[], env={}).get("rfe"), types_copy
        ) == [
            f"pipeline.stages[{i}]: no generic skill for stage {s!r}: "
            f".claude/skills/rfe-{s}/SKILL.md not found (relative to {types_copy})"
            for i, s in enumerate(stages)
        ]

    def test_a_concrete_type_without_org_fails(self, types_copy):
        """Every concrete type declares its owning org: the telemetry bundler writes it as
        usage.json org. The finding names the type and stays on it."""
        _mutate(types_copy, "rfe", lambda d: d.pop("org"))
        report = _validate(types_copy)
        _assert_finding(report, "org is required on concrete type 'rfe'", "rfe")
        assert not _find(report, "org is required", MEMBER)

    def test_a_member_inherits_its_familys_org(self, types_copy):
        """The member file declares no org and passes on the family's; dropping the family's
        fails the member (the family itself may leave it out)."""
        assert "org" not in _read_yaml(types_copy / MEMBER / "type.yaml")
        assert (
            type_registry.load(root=types_copy, extra_roots=[], env={}).get(MEMBER).data["org"]
            == "rhai"
        )
        _mutate(types_copy, FAMILY, lambda d: d.pop("org"))
        report = _validate(types_copy)
        _assert_finding(report, f"org is required on concrete type {MEMBER!r}", MEMBER)
        assert not _find(report, "org is required", FAMILY)
        assert not _find(report, "org is required", "rfe")

    def test_a_members_own_org_beats_its_familys(self, types_copy):
        """The family keeps rhai; the member's own value wins the merge and passes gate 1."""
        assert _read_yaml(types_copy / FAMILY / "type.yaml")["org"] == "rhai"
        _mutate(types_copy, MEMBER, lambda d: d.__setitem__("org", "other-org"))
        registry = type_registry.load(root=types_copy, extra_roots=[], env={})
        assert registry.get(MEMBER).data["org"] == "other-org"
        assert _read_yaml(types_copy / FAMILY / "type.yaml")["org"] == "rhai"
        report = _validate(types_copy)
        assert report.ok, report.lines()

    def test_an_org_outside_the_grammar_is_a_schema_finding(self, types_copy):
        _mutate(types_copy, "rfe", lambda d: d.__setitem__("org", "Red Hat AI"))
        _assert_finding(_validate(types_copy), "Red Hat AI", "rfe")

    @pytest.mark.parametrize("org", ["Red Hat AI", "a" * 65, 42, "rhai\n", "-rhai", ""], ids=repr)
    def test_the_full_gate_refuses_a_malformed_org(self, types_copy, org):
        """With jsonschema the rule still reports (the schema's re.search would let a trailing
        newline through; the rule's fullmatch does not)."""
        _mutate(types_copy, "rfe", lambda d: d.__setitem__("org", org))
        _assert_finding(
            _validate(types_copy), f"org must match {validate_types.ORG_RE.pattern}", "rfe"
        )

    def test_an_org_longer_than_64_characters_is_a_schema_finding(self, types_copy):
        """The bundler's grammar is ^[a-z][a-z0-9-]{0,63}$: a longer org would be written as
        usage.json null, so gate 1 refuses it; 64 characters is the bound and passes."""
        _mutate(types_copy, "rfe", lambda d: d.__setitem__("org", "a" * 64))
        assert _validate(types_copy).ok
        _mutate(types_copy, "rfe", lambda d: d.__setitem__("org", "a" * 65))
        _assert_finding(_validate(types_copy), "a" * 65, "rfe")

    def test_missing_prompt_file(self, types_copy):
        _mutate(
            types_copy,
            "rfe",
            lambda d: d["pipeline"]["prompts"].__setitem__(
                "review_rules", ".claude/skills/nope.md"
            ),
        )
        hits = _assert_finding(
            _validate(types_copy), "pipeline.prompts.review_rules: file not found:", "rfe"
        )
        assert ".claude/skills/nope.md" in hits[0].message
        # a typed file resolves through Descriptor.typed_path: a path outside the type's own
        # directory resolves against the plugin root
        assert f"(resolved to {type_registry.PLUGIN_ROOT / '.claude/skills/nope.md'})" in (
            hits[0].message
        )

    def test_missing_dimension_prompt(self, types_copy):
        _mutate(
            types_copy,
            FAMILY,
            lambda d: d["pipeline"]["dimensions"][1].__setitem__("prompt", "no/such/SKILL.md"),
        )
        _assert_finding(
            _validate(types_copy), "pipeline.dimensions[1].prompt: file not found:", "initiative"
        )

    def test_missing_eval_dataset_and_config(self, types_copy):
        def bogus(d):
            d["eval"]["dataset"] = "eval/nope/cases"
            d["eval"]["config"] = "eval-nope.yaml"

        _mutate(types_copy, "rfe", bogus)
        report = _validate(types_copy)
        _assert_finding(report, "eval.dataset: path not found: eval/nope/cases", "rfe")
        _assert_finding(report, "eval.config: file not found: eval-nope.yaml", "rfe")

    @pytest.mark.parametrize("arg", ["has space", "../up", ".context/a;rm", "{state}"])
    def test_context_source_args_are_plain_words(self, types_copy, arg):
        """A context-source arg reaches a shell (ARCH_FETCH) and SETUP's format_map, so the
        schema allows one plain word: no whitespace, metacharacters, braces or '..'."""
        _mutate(
            types_copy,
            "rfe",
            lambda d: d["pipeline"]["context_sources"][1].__setitem__("args", ["--dest", arg]),
        )
        _assert_finding(_validate(types_copy), "does not match", "rfe")

    def test_a_type_without_an_eval_block_has_no_eval_gate(self, types_copy):
        """`eval` is optional (a demo type omits it): no schema finding, and the eval gate
        (config, dataset, fragment, sync) is skipped for that type only."""
        _mutate(types_copy, "rfe", lambda d: d.pop("eval"))
        shutil.rmtree(types_copy / "rfe" / "eval")
        report = _validate(types_copy, eval_sync=True)
        assert report.ok, [f.message for f in report.findings]
        assert not validate_types.has_eval(
            type_registry.load(root=types_copy, extra_roots=[], env={}).get("rfe")
        )

    def test_missing_eval_config_key_is_a_finding_not_a_crash(self, types_copy):
        """A descriptor without eval.config (a required field) fails through the report: the
        schema finding, and — for the shipped descriptor, the only one the eval-sync gate
        compares — the gate saying why it could not compare. Before, the sync gate raised the
        registry's KeyError out of the generator's config_path and the CLI exited 1 with a
        traceback instead of the findings (noticed on rfe-creator #217)."""
        _mutate(types_copy, MEMBER, lambda d: d["eval"].pop("config"))
        report = _validate(types_copy, eval_sync=True)
        assert not report.ok
        _assert_finding(report, "'config' is a required property", MEMBER)
        # The sync comparison only runs for a descriptor inside the repo root, so take the
        # shipped one's data and path, minus the field.
        shipped = type_registry.load(root=TYPES_ROOT, extra_roots=[], env={}).get(MEMBER)
        data = copy.deepcopy(shipped.data)
        data["eval"].pop("config")
        desc = type_registry.Descriptor(MEMBER, data, path=shipped.path, family=shipped.family)
        skeleton = (REPO_ROOT / "eval/config/skeleton.yaml").read_text(encoding="utf-8")
        messages = validate_types.eval_fragment_messages(
            desc, None, skeleton, REPO_ROOT, eval_sync=True
        )
        assert len(messages) == 1, messages
        assert messages[0].startswith(
            "eval config cannot be compared: initiative-rhaistrat: descriptor has no 'eval.config'"
        ), messages

    def test_references_resolve_against_repo_root_not_cwd(self, types_copy, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)  # no .claude/, eval.yaml, ... here
        assert _validate(types_copy).ok
        assert _validate(types_copy, repo_root=REPO_ROOT).ok
        assert not _validate(types_copy, repo_root=tmp_path).ok

    def test_rubric_export_is_not_required_to_exist(self, types_copy):
        _mutate(
            types_copy,
            "rfe",
            lambda d: d["pipeline"]["rubric"].__setitem__("export", "artifacts/never-written.md"),
        )
        assert _validate(types_copy).ok

    def test_rubric_path_is_gate_2_not_gate_1(self, types_copy):
        _mutate(
            types_copy,
            "rfe",
            lambda d: d["pipeline"]["rubric"].__setitem__("path", "skills/nope/agent_prompt.md"),
        )
        assert _validate(types_copy).ok  # Q24: checked only under --with-deps

    def test_empty_score_fields(self, types_copy):
        _mutate(
            types_copy,
            FAMILY,
            lambda d: d["schema"]["review"].__setitem__("score_fields", []),
        )
        report = _validate(types_copy)
        _assert_finding(report, "schema.review.score_fields must be a non-empty list", MEMBER)
        _assert_finding(report, "schema: $.schema.review.score_fields: [] should be non-empty")

    @pytest.mark.parametrize(
        "ref, shown",
        [("e27d7", "'e27d7'"), ("E27D7AC", "'E27D7AC'"), (1234567, "1234567"), (None, "None")],
    )
    def test_bad_rubric_ref(self, types_copy, ref, shown):
        _mutate(types_copy, "rfe", lambda d: d["pipeline"]["rubric"].__setitem__("ref", ref))
        hits = _assert_finding(
            _validate(types_copy),
            "pipeline.rubric.ref must be a 7-40 character lowercase hex commit SHA, got " + shown,
            "rfe",
        )
        assert len(hits) == 1

    def test_full_length_sha_is_accepted(self, types_copy):
        # Both shipped types share the assess-rfe checkout, so a new pin moves both (rule 6).
        for name in ("rfe", FAMILY):  # the Initiative rubric pin lives on the family file
            _mutate(
                types_copy, name, lambda d: d["pipeline"]["rubric"].__setitem__("ref", "a" * 40)
            )
        assert _validate(types_copy).ok

    def test_shipped_pins_are_one_full_sha(self):
        """bootstrap.sh checks out pipeline.rubric.ref and verifies the checkout,
        so the shipped pins are the immutable full form (design §7.3) and, sharing one
        repo, identical."""
        refs = {
            name: _read_yaml(TYPES_ROOT / name / "type.yaml")["pipeline"]["rubric"]["ref"]
            for name in ("rfe", FAMILY)  # the pin lives on the family file
        }
        assert all(re.fullmatch(r"[0-9a-f]{40}", ref) for ref in refs.values()), refs
        assert len(set(refs.values())) == 1, refs

    def test_shared_repo_with_two_refs_is_a_cross_finding(self, types_copy):
        """Rule 6: one vendored tree per external rubric repo — two pins cannot both be honoured."""
        _mutate(types_copy, "rfe", lambda d: d["pipeline"]["rubric"].__setitem__("ref", "a" * 40))
        report = _validate(types_copy)
        hits = _assert_finding(
            report, "pipeline.rubric.ref differs across the types sharing rubric repo", "*"
        )
        assert len(hits) == 1 and len(report.findings) == 1, report.lines()
        assert hits[0].types == frozenset({"rfe", MEMBER})
        assert "bootstrap.sh vendors one rubric tree per repo" in hits[0].message

    @pytest.mark.parametrize(
        "spelling",
        [
            "fullsend-ai/assess-rfe",
            "https://github.com/FullSend-ai/Assess-RFE",
            "https://github.com/fullsend-ai/assess-rfe.git",
            "fullsend-ai/assess-rfe.git",
        ],
    )
    def test_shared_repo_rule_canonicalizes_the_repo_spelling(self, types_copy, spelling):
        """The schema accepts a slug or the https URL, with or without .git: the same
        repository in two spellings is still one checkout, so two refs are a finding and
        one ref is clean."""

        def respell(d):
            d["pipeline"]["rubric"]["repo"] = spelling

        _mutate(types_copy, "rfe", respell)
        assert _validate(types_copy).ok, _validate(types_copy).lines()
        _mutate(types_copy, "rfe", lambda d: d["pipeline"]["rubric"].__setitem__("ref", "a" * 40))
        report = _validate(types_copy)
        hits = _assert_finding(report, "sharing rubric repo 'fullsend-ai/assess-rfe'", "*")
        assert len(hits) == 1 and len(report.findings) == 1, report.lines()

    def test_two_external_rubric_repos_are_a_cross_finding(self, types_copy):
        """Rule 6a (CodeRabbit on #198, CWE-345): the bootstrap clones the descriptor's repo
        into the one checkout, so a second external repository would load the wrong rubric
        at the shared path; the lint refuses it until the bootstrap keeps one per repo."""
        _mutate(
            types_copy,
            "rfe",
            lambda d: d["pipeline"]["rubric"].__setitem__(
                "repo", "https://github.com/other-org/other-rubrics"
            ),
        )
        report = _validate(types_copy)
        hits = _assert_finding(report, "external rubric repositories differ across types", "*")
        assert len(hits) == 1 and len(report.findings) == 1, report.lines()
        assert hits[0].types == frozenset({"rfe", MEMBER})
        assert "fullsend-ai/assess-rfe (initiative-rhaistrat)" in hits[0].message
        assert "other-org/other-rubrics (rfe)" in hits[0].message
        assert "needs bootstrap support" in hits[0].message

    def test_userinfo_in_a_repo_url_reaches_no_finding(self, types_copy):
        """No Sensitive Data In Logs: a credential in the URL is neither part of the rule-6 key
        nor echoed by any finding — including the schema's, which quotes the instance (the
        schema rejects such a URL; the canonicalizer and the redaction hold regardless)."""
        token = "s3cr3t-t0ken"
        _mutate(
            types_copy,
            "rfe",
            lambda d: d["pipeline"]["rubric"].__setitem__(
                "repo", f"https://alice:{token}@github.com/fullsend-ai/assess-rfe.git"
            ),
        )
        report = _validate(types_copy)
        assert not report.ok
        for finding in report.findings:
            assert token not in finding.message, finding.message
            assert "alice" not in finding.message, finding.message
        # Same repository as the initiative descriptor once canonicalized: no rule-6 finding.
        assert not _find(report, "rubric repositories differ")
        assert not _find(report, "differs across the types sharing")

    def test_redact_userinfo(self):
        """The schema's oneOf message does not quote the instance today; a message that did
        (a plain pattern error) is redacted before it becomes a finding."""
        redact = validate_types._redact_userinfo
        assert redact("'https://alice:tok@host/x.git' does not match") == (
            "'https://***@host/x.git' does not match"
        )
        assert redact("plain text, no url") == "plain text, no url"

    @pytest.mark.parametrize(
        "repo, key",
        [
            ("fullsend-ai/assess-rfe", "fullsend-ai/assess-rfe"),
            (
                "https://alice:token@github.com/fullsend-ai/assess-rfe.git",
                "fullsend-ai/assess-rfe",
            ),
            (
                "https://alice:token@gitlab.example.com/Group/Rubrics.git",
                "https://gitlab.example.com/group/rubrics",
            ),
            ("https://github.com/FullSend-AI/Assess-RFE.git/", "fullsend-ai/assess-rfe"),
            ("git@github.com:fullsend-ai/assess-rfe.git", "fullsend-ai/assess-rfe"),
            ("ssh://git@github.com/fullsend-ai/assess-rfe", "fullsend-ai/assess-rfe"),
            (
                "https://gitlab.example.com/Group/Rubrics.git/",
                "https://gitlab.example.com/group/rubrics",
            ),
            ("self", None),
            (None, None),
        ],
    )
    def test_canonical_rubric_repo(self, repo, key):
        assert validate_types.canonical_rubric_repo(repo) == key

    def test_shared_repo_rule_skips_malformed_refs_and_self_rubrics(self, types_copy):
        """A malformed ref is the per-type finding only (never doubled by rule 6), and a D3
        embedded rubric has no checkout to share."""
        # A trailing newline passes the schema's `$` but fails the full-matching lint.
        _mutate(
            types_copy, "rfe", lambda d: d["pipeline"]["rubric"].__setitem__("ref", "e27d7ac\n")
        )
        report = _validate(types_copy)
        assert len(report.findings) == 1, report.lines()
        assert not _find(report, "differs across the types sharing")
        _mutate(types_copy, "rfe", self._self_rubric())
        assert _validate(types_copy).ok

    def test_rubric_ref_regex_is_q9(self):
        assert validate_types.RUBRIC_REF_RE.pattern == r"^[0-9a-f]{7,40}$"
        assert validate_types.RUBRIC_VERSION_RE.pattern == r"^[0-9a-f]{7,64}$"

    def test_rubric_ref_with_a_trailing_newline_is_rejected(self, types_copy):
        """`$` alone tolerates a trailing newline (and so does the schema pattern);
        the lint full-matches."""
        _mutate(
            types_copy, "rfe", lambda d: d["pipeline"]["rubric"].__setitem__("ref", "e27d7ac\n")
        )
        report = _validate(types_copy)
        hits = _assert_finding(report, "pipeline.rubric.ref must be a 7-40 character", "rfe")
        assert len(hits) == 1 and len(report.findings) == 1, report.lines()

    def _self_rubric(self, version="1c2be0522738", path=SELF_RUBRIC_PATH):
        def mutate(d):
            d["pipeline"]["rubric"] = {"repo": "self", "path": path, "rubric_version": version}

        return mutate

    def test_self_rubric_is_accepted(self, types_copy):
        """D3 (design §11): an embedded rubric is pinned by rubric_version, not ref — the
        schema's second oneOf branch and the lint must agree (the epic fixture's shape)."""
        _mutate(types_copy, "rfe", self._self_rubric())
        report = _validate(types_copy)
        assert report.ok, report.lines()

    def test_self_rubric_accepts_a_full_sha256(self, types_copy):
        _mutate(types_copy, "rfe", self._self_rubric(version="a" * 64))
        assert _validate(types_copy).ok

    @pytest.mark.parametrize(
        "version, shown",
        [
            ("abc", "'abc'"),
            ("ABCDEF1234", "'ABCDEF1234'"),
            (None, "None"),
            ("g" * 12, "'gggggggggggg'"),
        ],
    )
    def test_self_rubric_bad_version(self, types_copy, version, shown):
        _mutate(types_copy, "rfe", self._self_rubric(version=version))
        report = _validate(types_copy)
        hits = _assert_finding(
            report,
            "pipeline.rubric.rubric_version must be a 7-64 character lowercase hex content hash "
            "when pipeline.rubric.repo is 'self' (D3), got " + shown,
            "rfe",
        )
        assert len(hits) == 1
        assert not _find(report, "pipeline.rubric.ref must be")  # never the wrong branch

    def test_self_rubric_ignores_the_ref_rule(self, types_copy):
        """A self rubric carries no ref; the schema forbids one (additionalProperties)
        and the lint must not demand it."""
        _mutate(types_copy, "rfe", self._self_rubric())
        assert not _find(_validate(types_copy), "pipeline.rubric.ref must be")

    @pytest.mark.parametrize("kind", ["strategy", "decomposition"])
    def test_registered_descriptor_must_be_of_the_work_item_kind(self, types_copy, kind):
        """Design §3.2: the schema enum admits the sibling kinds (so the epic fixture
        validates schema-only) but the v1 engine has a phase table for work-item only."""
        _mutate(types_copy, "rfe", lambda d: d.__setitem__("kind", kind))
        report = _validate(types_copy)
        hits = _assert_finding(
            report,
            f"kind {kind!r} cannot be registered: the v1 engine runs the 'work-item' kind only",
            "rfe",
        )
        assert len(hits) == 1
        assert _messages(report, MEMBER) == []

    def test_kind_defaults_to_work_item_when_absent(self, types_copy):
        _mutate(types_copy, "rfe", lambda d: d.pop("kind"))
        assert _validate(types_copy).ok

    def test_unknown_kind_is_a_schema_finding_only(self, types_copy):
        _mutate(types_copy, "rfe", lambda d: d.__setitem__("kind", "Work-Item"))
        report = _validate(types_copy)
        _assert_finding(report, "schema: $.kind:", "rfe")
        assert not _find(report, "cannot be registered")

    def test_executable_code_under_a_descriptor_root_is_a_finding(self, types_copy):
        """PR1-21 / design §3.5.1: descriptor roots are data only. Suffix-based (.py/.sh/
        .bash/.zsh) plus shebang files, so a git checkout's mode bits never matter."""
        (types_copy / "rfe" / "helper.py").write_text("print('no')\n")
        (types_copy / "_schema" / "gen.sh").write_text("echo no\n")
        (types_copy / "hook").write_text("#!/usr/bin/env bash\necho no\n")
        (types_copy / "notes.txt").write_text("#not a shebang\n")
        report = _validate(types_copy)
        hits = _assert_finding(report, "executable code under the descriptor root", "*")
        flagged = sorted(str(Path(h.message.split(": ", 1)[1].split(" (")[0]).name) for h in hits)
        assert flagged == ["gen.sh", "helper.py", "hook"]
        assert not _find(report, "notes.txt")
        # --verify keeps only the finding under the verified type's own directory
        rfe_only = _validate(types_copy, only="rfe")
        assert [h.message for h in _find(rfe_only, "executable code")] == [
            h.message for h in hits if "helper.py" in h.message
        ]
        assert not _find(_validate(types_copy, only=MEMBER), "executable code")

    def test_shipped_roots_are_data_only(self):
        reg = type_registry.load(root=TYPES_ROOT, extra_roots=[], env={})
        assert validate_types.data_only_findings(reg) == []
        fixtures = type_registry.load(root=FIXTURES_TYPES_ROOT, extra_roots=[], env={})
        assert validate_types.data_only_findings(fixtures) == []

    def test_unanchored_local_id_pattern(self, types_copy):
        _mutate(
            types_copy, "rfe", lambda d: d["identity"].__setitem__("local_id_pattern", r"RFE-\d+")
        )
        report = _validate(types_copy)
        _assert_finding(report, "must be anchored with ^ and $", "rfe")
        _assert_finding(report, "schema: $.identity.local_id_pattern", "rfe")

    def test_invalid_local_id_regex(self, types_copy):
        _mutate(
            types_copy,
            "rfe",
            lambda d: d["identity"].__setitem__("local_id_pattern", r"^RFE-(\d+$"),
        )
        hits = _assert_finding(_validate(types_copy), "is not a valid regex:", "rfe")
        assert len(hits) == 1

    def test_alignment_labels_without_alignment_dimension(self, types_copy):
        labels = {"strong": "rfe-creator-alignment-strong", "partial": "x", "weak": "y"}
        _mutate(
            types_copy, "rfe", lambda d: d["conventions"]["labels"].__setitem__("alignment", labels)
        )
        _assert_finding(
            _validate(types_copy),
            "conventions.labels.alignment is declared but no pipeline.dimensions[] entry is "
            "named 'alignment'",
            "rfe",
        )

    def test_alignment_dimension_without_labels_is_not_flagged(self, types_copy):
        # One direction only (design §3.2 text): labels require a dimension, not vice versa.
        _mutate(types_copy, FAMILY, lambda d: d["conventions"]["labels"].pop("alignment"))
        assert _validate(types_copy).ok

    def test_error_stub_missing_score_field(self, types_copy):
        fields = ["what", "why", "open_to_how", "right_sized"]  # scope dropped
        _mutate(
            types_copy,
            FAMILY,
            lambda d: d["schema"]["review"].__setitem__("score_fields", fields),
        )
        hits = _assert_finding(
            _validate(types_copy),
            "review error stub (verify_phase.py:105-127) is rejected by "
            "artifact_utils.SCHEMAS['initiative-rhaistrat-review']: Missing required field: "
            "scores.scope",
            MEMBER,
        )
        assert len(hits) == 1

    @pytest.mark.parametrize("name", SHIPPED)
    def test_error_stub_mirrors_verify_phase(self, name):
        """The stub the validator checks is exactly what verify_phase writes."""
        desc = type_registry.load(root=TYPES_ROOT, extra_roots=[], env={}).get(name)
        tc = verify_phase._TYPE_CONFIG[name]
        stub = build_error_stub(desc)
        assert stub[tc["id_field"]].startswith(desc.local_prefix)
        assert stub["error"] == "assess_failed"
        assert stub["needs_attention_reason"] == "Agent failed: assess_failed"
        for key, value in validate_types.ERROR_STUB_CONSTANTS.items():
            assert stub[key] == value
        assert [f"scores.{f}=0" for f in desc.score_fields] == tc["score_fields"]
        assert stub["scores"] == {f: 0 for f in desc.score_fields}
        # PR-3c: the self-describing `type` is the last stub field (D7: appended, never
        # reordered), and the validator's stub equals verify_phase's replace-path record
        # field for field, in order — the two writers and gate 1 describe one stub.
        assert stub["type"] == name and list(stub)[-1] == "type"
        record = verify_phase._stub_record(stub[tc["id_field"]], "assess_failed", name)
        assert record == stub and list(record) == list(stub)
        assert tc["review_schema"] == f"{name}-review"
        assert tc["reviews_dir"] == desc.dirs()["reviews"]
        assert tc["id_field"] == desc.id_field

    def test_error_stub_check_skipped_without_artifact_utils(self):
        desc = type_registry.load(root=TYPES_ROOT, extra_roots=[], env={}).get("rfe")
        assert validate_types.error_stub_messages(desc, None) == []

    def test_error_stub_check_skipped_for_types_without_a_review_schema(self, tmp_path):
        root = _third_type(tmp_path / "extra")
        desc = type_registry.load(root=root, extra_roots=[], env={}).get("docs")
        import artifact_utils

        assert "docs-review" not in artifact_utils.SCHEMAS
        assert validate_types.error_stub_messages(desc, artifact_utils) == []


# ── gate 1: cross-type invariants on effective bindings ──────────────────────────


class TestCrossTypeGate:
    def test_duplicate_binding_via_descriptor(self, types_copy):
        _mutate(
            types_copy,
            MEMBER,
            lambda d: d["identity"]["jira"].update(project="RHAIRFE", issue_type="Feature Request"),
        )
        report = _validate(types_copy)
        hits = _assert_finding(
            report,
            "duplicate effective binding (jira, RHAIRFE, Feature Request) shared by types: "
            "initiative-rhaistrat, rfe",
            "*",
        )
        assert hits[0].types == frozenset({"rfe", MEMBER})
        assert report.lines() == [
            "ERROR *: duplicate effective binding (jira, RHAIRFE, Feature Request) shared by "
            "types: initiative-rhaistrat, rfe"
        ]

    def test_duplicate_binding_via_env_override_is_effective(self, types_copy):
        env = {
            "RFE_CREATOR_BINDING_INITIATIVE_RHAISTRAT_PROJECT": "RHAIRFE",
            "RFE_CREATOR_BINDING_INITIATIVE_RHAISTRAT_ISSUE_TYPE": "Feature Request",
        }
        assert _validate(types_copy).ok
        _assert_finding(
            _validate(types_copy, env=env),
            "duplicate effective binding (jira, RHAIRFE, Feature Request)",
            "*",
        )

    def test_same_project_different_issue_type_is_fine(self, types_copy):
        env = {"RFE_CREATOR_BINDING_INITIATIVE_RHAISTRAT_PROJECT": "RHAIRFE"}
        assert _validate(types_copy, env=env).ok

    def test_duplicate_local_prefix(self, types_copy):
        _mutate(types_copy, MEMBER, lambda d: d["identity"].__setitem__("local_prefix", "RFE-"))
        _assert_finding(
            _validate(types_copy),
            "duplicate identity.local_prefix 'RFE-' shared by types: initiative-rhaistrat, rfe",
            "*",
        )

    def test_duplicate_local_prefix_via_env_override(self, types_copy):
        env = {"RFE_CREATOR_BINDING_INITIATIVE_RHAISTRAT_LOCAL_PREFIX": "RFE-"}
        _assert_finding(
            _validate(types_copy, env=env), "duplicate identity.local_prefix 'RFE-'", "*"
        )

    def test_duplicate_local_id_pattern(self, types_copy):
        _mutate(
            types_copy,
            MEMBER,
            lambda d: d["identity"].__setitem__("local_id_pattern", r"^RFE-\d+$"),
        )
        _assert_finding(
            _validate(types_copy),
            "duplicate identity.local_id_pattern '^RFE-\\\\d+$' shared by types: "
            "initiative-rhaistrat, rfe",
            "*",
        )

    def test_duplicate_id_field(self, types_copy):
        _mutate(types_copy, MEMBER, lambda d: d["identity"].__setitem__("id_field", "rfe_id"))
        _assert_finding(
            _validate(types_copy),
            "duplicate identity.id_field 'rfe_id' shared by types: initiative-rhaistrat, rfe",
            "*",
        )

    @pytest.mark.parametrize(
        "dotted, setter",
        [
            ("pipeline.poll_prefix", lambda d: d["pipeline"].__setitem__("poll_prefix", "")),
            ("pipeline.state_prefix", lambda d: d["pipeline"].__setitem__("state_prefix", "")),
            ("snapshot.report_prefix", lambda d: d["snapshot"].__setitem__("report_prefix", "")),
            (
                "snapshot.results_subdir",
                lambda d: d["snapshot"].__setitem__("results_subdir", ""),
            ),
        ],
    )
    def test_empty_prefix_is_grandfathered_for_rfe_only(self, types_copy, dotted, setter):
        # results_subdir is member-own; the three prefixes are the family's, inherited
        _mutate(types_copy, MEMBER if dotted == "snapshot.results_subdir" else FAMILY, setter)
        report = _validate(types_copy)
        hits = _assert_finding(
            report,
            f"{dotted} is empty for type 'initiative-rhaistrat' (an empty prefix is grandfathered "
            "for "
            "type 'rfe' only)",
            "*",
        )
        assert hits[0].types == frozenset({MEMBER})
        if dotted == "snapshot.results_subdir":
            # a member's results_subdir must also equal its name (gate 1): a second finding
            _assert_finding(report, "must equal the member name", MEMBER)
            assert len(report.findings) == 2
        else:
            assert len(report.findings) == 1

    def test_rfe_empty_prefixes_stay_grandfathered(self):
        desc = type_registry.load(root=TYPES_ROOT, extra_roots=[], env={}).get("rfe")
        assert desc.get("pipeline.poll_prefix") == ""
        assert desc.get("pipeline.state_prefix") == ""
        assert desc.get("snapshot.report_prefix") == ""
        # AISDLC-202: rfe's runs stay at the root of the shared results repository.
        assert desc.get("snapshot.results_subdir") == ""
        assert validate_types.GRANDFATHERED_EMPTY_PREFIX_TYPE == "rfe"
        assert _validate(TYPES_ROOT).ok

    def test_duplicate_non_empty_poll_prefix(self, types_copy):
        _mutate(
            types_copy, "rfe", lambda d: d["pipeline"].__setitem__("poll_prefix", "initiative-")
        )
        _assert_finding(
            _validate(types_copy),
            "duplicate pipeline.poll_prefix 'initiative-' shared by types: initiative-rhaistrat, "
            "rfe",
            "*",
        )

    def test_duplicate_report_prefix(self, types_copy):
        _mutate(
            types_copy,
            "rfe",
            lambda d: d["snapshot"].__setitem__("report_prefix", "initiative-run-"),
        )
        _assert_finding(
            _validate(types_copy), "duplicate snapshot.report_prefix 'initiative-run-'", "*"
        )

    def test_duplicate_results_subdir(self, types_copy):
        """AISDLC-202: two types in one results subtree would read and move each other's
        `latest`; a second type reusing 'initiative-rhaistrat' is a cross-type finding."""
        _mutate(
            types_copy,
            "rfe",
            lambda d: d["snapshot"].__setitem__("results_subdir", "initiative-rhaistrat"),
        )
        hits = _assert_finding(
            _validate(types_copy),
            "duplicate snapshot.results_subdir 'initiative-rhaistrat' "
            "shared by types: initiative-rhaistrat, rfe",
            "*",
        )
        assert hits[0].types == frozenset({"rfe", MEMBER})

    def test_shipped_results_subdirs(self):
        """The decision record: rfe at the root (grandfathered); every other type under
        `<type>-<project lowercased>`, so a second deployment of the type against another Jira
        project (AISDLC-8) never shares a subtree — initiative under initiative-rhaistrat/. A
        member of a type family names its subtree after itself: its name already carries the
        project (gate 1 enforces it: the shipped member is the case)."""
        reg = type_registry.load(root=TYPES_ROOT, extra_roots=[], env={})
        assert reg.get("rfe").get("snapshot.results_subdir") == ""
        assert reg.get(MEMBER).get("snapshot.results_subdir") == "initiative-rhaistrat"
        for name in reg.names():
            if name == "rfe":
                continue
            desc = reg.get(name)
            if desc.family is not None:
                assert desc.get("snapshot.results_subdir") == name, name
                continue
            project = desc.binding(env={})["project"].lower()
            assert desc.get("snapshot.results_subdir") == f"{name}-{project}", name

    @pytest.mark.parametrize("value", ["20260101-000000", "Initiative", "-initiative", "a/b"])
    def test_results_subdir_grammar(self, types_copy, value):
        """A subtree name starts with a letter and is one path segment, so it can never
        parse as a YYYYMMDD-HHMMSS run name (the readers' timestamp filter) nor nest."""
        _mutate(types_copy, MEMBER, lambda d: d["snapshot"].__setitem__("results_subdir", value))
        _assert_finding(_validate(types_copy), "schema: $.snapshot.results_subdir", MEMBER)

    @pytest.mark.parametrize("value", ["latest", "test-data", "test-run"])
    def test_results_subdir_reserved_names(self, types_copy, value):
        """Names that pass the grammar but the readers treat specially: `latest` is every
        subtree's symlink, `test-data` is what the sparse clone excludes and the readers
        skip by name, `test-run` the hand-made fixture directory. No type may claim them."""
        assert validate_types.RESERVED_RESULTS_SUBDIRS == {"latest", "test-data", "test-run"}
        _mutate(types_copy, MEMBER, lambda d: d["snapshot"].__setitem__("results_subdir", value))
        report = _validate(types_copy)
        hits = _assert_finding(
            report,
            f"snapshot.results_subdir {value!r} is reserved (type 'initiative-rhaistrat')",
            "*",
        )
        assert hits[0].types == frozenset({MEMBER})
        # a member's results_subdir must also equal its name (gate 1): a second finding
        _assert_finding(report, "must equal the member name", MEMBER)
        assert len(report.findings) == 2

    def test_results_subdir_is_required(self, types_copy):
        """A drop-in must say where its results live (next to prefix / report_prefix)."""
        _mutate(types_copy, MEMBER, lambda d: d["snapshot"].pop("results_subdir"))
        _assert_finding(
            _validate(types_copy),
            "schema: $.snapshot: 'results_subdir' is a required property",
            MEMBER,
        )

    @pytest.mark.parametrize("prefix", ["issue-snapshot-initiative-", "issue-"])
    def test_snapshot_prefix_collision_both_directions(self, types_copy, prefix):
        _mutate(types_copy, FAMILY, lambda d: d["snapshot"].__setitem__("prefix", prefix))
        hits = _assert_finding(_validate(types_copy), "snapshot.prefix collision:", "*")
        assert hits[0].types == frozenset({"rfe", MEMBER})
        assert "one is a prefix of the other" in hits[0].message

    def test_empty_snapshot_prefix(self, types_copy):
        _mutate(types_copy, FAMILY, lambda d: d["snapshot"].__setitem__("prefix", ""))
        report = _validate(types_copy)
        _assert_finding(report, "snapshot.prefix is empty for type 'initiative-rhaistrat'", "*")
        _assert_finding(report, "schema: $.snapshot.prefix", MEMBER)

    def test_local_prefix_stem_equal_to_own_project_key(self, types_copy):
        _mutate(
            types_copy,
            MEMBER,
            lambda d: d["identity"].__setitem__("local_prefix", "RHAISTRAT-"),
        )
        hits = _assert_finding(
            _validate(types_copy),
            "identity.local_prefix 'RHAISTRAT-' of type 'initiative-rhaistrat' has the same stem "
            "as the "
            "effective project key 'RHAISTRAT' of type 'initiative-rhaistrat'",
            "*",
        )
        assert hits[0].types == frozenset({MEMBER})

    def test_local_prefix_stem_equal_to_another_effective_project_key(self, types_copy):
        env = {"RFE_CREATOR_BINDING_INITIATIVE_RHAISTRAT_LOCAL_PREFIX": "RHAIRFE-"}
        hits = _assert_finding(
            _validate(types_copy, env=env),
            "identity.local_prefix 'RHAIRFE-' of type 'initiative-rhaistrat' has the same stem as "
            "the "
            "effective project key 'RHAIRFE' of type 'rfe'",
            "*",
        )
        assert hits[0].types == frozenset({"rfe", MEMBER})

    def test_project_override_moving_onto_a_local_prefix_stem(self, types_copy):
        env = {"RFE_CREATOR_BINDING_RFE_PROJECT": "INIT"}
        _assert_finding(
            _validate(types_copy, env=env),
            "identity.local_prefix 'INIT-' of type 'initiative-rhaistrat' has the same stem as the "
            "effective project key 'INIT' of type 'rfe'",
            "*",
        )

    def test_invalid_override_value_is_a_finding_not_a_crash(self, types_copy):
        env = {"RFE_CREATOR_BINDING_RFE_PROJECT": "acme"}
        report = _validate(types_copy, env=env)
        hits = _assert_finding(report, "effective binding cannot be computed:", "rfe")
        assert "RFE_CREATOR_BINDING_RFE_PROJECT='acme'" in hits[0].message
        assert len(report.findings) == 1

    def test_valid_override_without_collision_passes(self, types_copy):
        env = {
            "RFE_CREATOR_BINDING_RFE_PROJECT": "ACME",
            "RFE_CREATOR_BINDING_RFE_ISSUE_TYPE": "Story",
            "RFE_CREATOR_BINDING_RFE_LOCAL_PREFIX": "REQ-",
        }
        assert _validate(types_copy, env=env).ok

    def test_cli_reads_overrides_from_the_environment(self, types_copy):
        env = {"RFE_CREATOR_BINDING_INITIATIVE_RHAISTRAT_LOCAL_PREFIX": "RHAIRFE-"}
        result = _cli("--root", str(types_copy), env=env)
        assert result.returncode == 1
        assert "has the same stem as the effective project key 'RHAIRFE'" in result.stdout

    def test_cross_type_findings_are_reported_under_star(self, types_copy):
        _mutate(types_copy, MEMBER, lambda d: d["identity"].__setitem__("id_field", "rfe_id"))
        report = _validate(types_copy)
        cross = [f for f in report.findings if f.type == "*"]
        assert cross and all(f.types for f in cross)
        assert all(f.gate == 1 for f in report.findings)

    def test_binding_error_surfaces_as_a_finding_not_a_traceback(self, types_copy, monkeypatch):
        """The D13 hard error (an overridden local prefix whose descriptor pattern does not
        start with the descriptor prefix) is raised by Descriptor.binding(); the lint reports
        it under the type and the remaining checks still run on the descriptor values."""
        original = type_registry.Descriptor.binding

        def failing(self, env=None):
            if self.name == "rfe":
                raise type_registry.RegistryError(
                    "RFE_CREATOR_BINDING_RFE_LOCAL_PREFIX='REQ-': identity.local_id_pattern "
                    "'^X-\\d+$' does not start with the descriptor prefix 'RFE-'"
                )
            return original(self, env)

        monkeypatch.setattr(type_registry.Descriptor, "binding", failing)
        report = _validate(types_copy, env={"RFE_CREATOR_BINDING_RFE_LOCAL_PREFIX": "REQ-"})
        hits = _assert_finding(report, "effective binding cannot be computed:", "rfe")
        assert "RFE_CREATOR_BINDING_RFE_LOCAL_PREFIX='REQ-'" in hits[0].message
        assert hits[0].types == frozenset({"rfe"})
        assert not _find(report, "local id collision:")
        assert len(report.findings) == 1


class TestLocalIdCollisionGate:
    """Rule (6), PR-3 D13: the ids type a mints under its EFFECTIVE local prefix must not
    full-match any other type's EFFECTIVE local_id_pattern — detect() tries every type's
    pattern before any prefix rung, so such an id would be routed to the other type."""

    STEM = "local id collision:"

    def test_shipped_pair_passes(self):
        report = validate_all(root=TYPES_ROOT, extra_roots=[], env={})
        assert report.ok
        assert not _find(report, self.STEM)

    def test_shipped_pair_passes_with_rfe_moved_to_req(self, types_copy):
        env = {"RFE_CREATOR_BINDING_RFE_LOCAL_PREFIX": "REQ-"}
        assert _validate(types_copy).ok
        assert _validate(types_copy, env=env).ok

    def test_pattern_admitting_another_types_ids_is_a_finding(self, types_copy):
        _mutate(
            types_copy,
            MEMBER,
            lambda d: d["identity"].__setitem__("local_id_pattern", r"^[A-Z]+-\d+$"),
        )
        report = _validate(types_copy)
        hits = _assert_finding(report, self.STEM, "*")
        assert len(hits) == 1
        message = hits[0].message
        assert "identity.local_prefix 'RFE-' of type 'rfe'" in message
        assert "'RFE-1'" in message
        assert (
            "identity.local_id_pattern '^[A-Z]+-\\\\d+$' of type 'initiative-rhaistrat'" in message
        )
        assert "route type rfe's local ids to type initiative-rhaistrat" in message
        assert hits[0].types == frozenset({"rfe", MEMBER})
        assert report.lines() == [f"ERROR *: {message}"]

    def test_every_ordered_pair_is_checked(self, types_copy):
        _mutate(
            types_copy,
            "rfe",
            lambda d: d["identity"].__setitem__("local_id_pattern", r"^(RFE|INIT)-\d+$"),
        )
        hits = _assert_finding(_validate(types_copy), self.STEM, "*")
        assert len(hits) == 1
        assert "identity.local_prefix 'INIT-' of type 'initiative-rhaistrat'" in hits[0].message
        assert "of type 'rfe'" in hits[0].message

    def test_collision_via_local_prefix_override_is_effective(self, types_copy):
        """An overridden prefix that mints ids inside another type's grammar collides
        (alongside rule (2)'s duplicate-prefix finding for this particular value)."""
        env = {"RFE_CREATOR_BINDING_INITIATIVE_RHAISTRAT_LOCAL_PREFIX": "RFE-"}
        report = _validate(types_copy, env=env)
        hits = _find(report, self.STEM, "*")
        assert any(
            "identity.local_prefix 'RFE-' of type 'initiative-rhaistrat'" in h.message
            and "'RFE-1'" in h.message
            and "of type 'rfe'" in h.message
            for h in hits
        ), report.lines()
        assert _validate(types_copy).ok

    def test_effective_local_id_pattern_is_read_from_the_binding(self, types_copy, monkeypatch):
        """D13 registry side: when binding() carries a re-rendered local_id_pattern the lint
        reads it (descriptor pattern only as the fallback for a registry without the key)."""
        original = type_registry.Descriptor.binding

        def widened(self, env=None):
            binding = original(self, env)
            if self.name == MEMBER:
                binding["local_id_pattern"] = r"^(RFE|INIT)-\d+$"
            return binding

        monkeypatch.setattr(type_registry.Descriptor, "binding", widened)
        hits = _assert_finding(_validate(types_copy), self.STEM, "*")
        assert len(hits) == 1
        assert "identity.local_id_pattern '^(RFE|INIT)-\\\\d+$' of type 'initiative-rhaistrat'" in (
            hits[0].message
        )

    def test_duplicate_effective_patterns_are_rule_2_findings(self, types_copy, monkeypatch):
        original = type_registry.Descriptor.binding

        def same(self, env=None):
            binding = original(self, env)
            binding["local_id_pattern"] = r"^(RFE|INIT)-\d+$"
            return binding

        monkeypatch.setattr(type_registry.Descriptor, "binding", same)
        _assert_finding(
            _validate(types_copy),
            "duplicate identity.local_id_pattern '^(RFE|INIT)-\\\\d+$' shared by types: "
            "initiative-rhaistrat, rfe",
            "*",
        )

    def test_uncompilable_pattern_is_the_per_type_finding_only(self, types_copy):
        _mutate(
            types_copy,
            MEMBER,
            lambda d: d["identity"].__setitem__("local_id_pattern", r"^[A-Z]+-(\d+$"),
        )
        report = _validate(types_copy)
        assert not _find(report, self.STEM)
        _assert_finding(report, "is not a valid regex", MEMBER)

    def test_missing_or_empty_local_prefix_is_skipped(self, types_copy):
        _mutate(types_copy, MEMBER, lambda d: d["identity"].__setitem__("local_prefix", ""))
        report = _validate(types_copy)
        assert not _find(report, self.STEM)

    def test_cli_reports_the_collision(self, types_copy):
        _mutate(
            types_copy,
            MEMBER,
            lambda d: d["identity"].__setitem__("local_id_pattern", r"^[A-Z]+-\d+$"),
        )
        result = _cli("--root", str(types_copy))
        assert result.returncode == 1
        assert "ERROR *: local id collision:" in result.stdout


# ── gate 2: --with-deps ──────────────────────────────────────────────────────────


class TestWithDeps:
    def test_complete_fake_checkout_passes(self, tmp_path):
        ctx = _fake_assess_checkout(tmp_path)
        report = _validate(TYPES_ROOT, with_deps=True, assess_dir=ctx)
        assert report.ok, report.lines()
        result = _cli("--with-deps", "--assess-dir", str(ctx))
        assert result.returncode == 0, result.stdout + result.stderr
        assert result.stdout == OK_LINE

    def test_missing_initiative_rubric(self, tmp_path):
        ctx = _fake_assess_checkout(tmp_path, initiative_rubric=False)
        report = _validate(TYPES_ROOT, with_deps=True, assess_dir=ctx)
        hits = _assert_finding(
            report,
            f"with-deps: pipeline.rubric.path '{INITIATIVE_RUBRIC}' not found under {ctx}",
            MEMBER,
        )
        assert hits[0].gate == 2
        assert len(report.findings) == 1

    def test_missing_scorer_agent(self, tmp_path):
        ctx = _fake_assess_checkout(tmp_path, initiative_agent=False)
        report = _validate(TYPES_ROOT, with_deps=True, assess_dir=ctx)
        hits = _assert_finding(
            report,
            f"with-deps: scorer agent file {ctx / 'agents' / 'initiative-scorer.md'} not found "
            "(pipeline.scorer_agent='initiative-scorer')",
            MEMBER,
        )
        assert hits[0].gate == 2

    def test_self_rubric_path_resolves_against_the_repo_root(self, tmp_path):
        """D3: an embedded rubric is not in the assess checkout; gate 2 looks for it in
        this repo (the scorer-agent check is unchanged)."""
        ctx = _fake_assess_checkout(tmp_path)
        root = _copy_types(tmp_path / "types")

        def self_rubric(path):
            def mutate(d):
                d["pipeline"]["rubric"] = {
                    "repo": "self",
                    "path": path,
                    "rubric_version": "abcdef1",
                }

            return mutate

        _mutate(root, "rfe", self_rubric(SELF_RUBRIC_PATH))
        report = _validate(root, with_deps=True, assess_dir=ctx)
        assert report.ok, report.lines()

        _mutate(root, "rfe", self_rubric("types/rfe/rubric/agent_prompt.md"))
        report = _validate(root, with_deps=True, assess_dir=ctx)
        hits = _assert_finding(
            report,
            "with-deps: pipeline.rubric.path 'types/rfe/rubric/agent_prompt.md' not found",
            "rfe",
        )
        assert len(hits) == 1 and hits[0].gate == 2
        assert f"under {REPO_ROOT} (rubric.repo is 'self')" in hits[0].message

    def test_missing_checkout(self, tmp_path):
        missing = tmp_path / "nowhere"
        report = _validate(TYPES_ROOT, with_deps=True, assess_dir=missing)
        hits = _assert_finding(report, f"with-deps: assess checkout not found at {missing}", "*")
        assert hits[0].gate == 2
        assert len(report.findings) == 1

    def test_gate_2_is_opt_in(self, tmp_path, monkeypatch, capsys):
        monkeypatch.chdir(tmp_path)  # no .context/assess-rfe here
        assert validate_types.main([]) == 0
        assert capsys.readouterr().out == OK_LINE
        assert validate_types.main(["--with-deps"]) == 1
        out = capsys.readouterr().out
        assert "with-deps: assess checkout not found at .context/assess-rfe" in out

    def test_default_assess_dir_is_cwd_relative(self, tmp_path, monkeypatch, capsys):
        _fake_assess_checkout(tmp_path)
        monkeypatch.chdir(tmp_path)
        assert validate_types.main(["--with-deps"]) == 0
        assert capsys.readouterr().out == OK_LINE
        assert validate_types.DEFAULT_ASSESS_DIR == Path(".context") / "assess-rfe"

    def test_assess_dir_without_with_deps_is_a_usage_error(self, tmp_path):
        result = _cli("--assess-dir", str(tmp_path))
        assert result.returncode == 2
        assert "--assess-dir is only meaningful with --with-deps" in result.stderr

    def test_verify_keeps_only_gate_2_findings_for_that_type(self, tmp_path):
        ctx = _fake_assess_checkout(tmp_path, initiative_rubric=False, initiative_agent=False)
        assert _validate(TYPES_ROOT, with_deps=True, assess_dir=ctx, only="rfe").ok
        report = _validate(TYPES_ROOT, with_deps=True, assess_dir=ctx, only=MEMBER)
        assert len(report.findings) == 2


# ── gate 3: --verify --type ──────────────────────────────────────────────────────


class TestVerify:
    def test_unknown_type(self):
        result = _cli("--verify", "--type", "nope")
        assert result.returncode == 1
        assert result.stdout == (
            "VERIFY FAILED: type 'nope' — unknown type 'nope' (available: rfe, "
            "initiative-rhaistrat, react-shopping-cart)\n"
        )

    def test_verify_requires_type(self):
        result = _cli("--verify")
        assert result.returncode == 2
        assert "--verify requires --type T" in result.stderr

    def test_type_requires_verify(self):
        result = _cli("--type", "rfe")
        assert result.returncode == 2
        assert "--type is only meaningful with --verify" in result.stderr

    @pytest.mark.parametrize("name", SHIPPED)
    def test_shipped_types_verify_ok(self, name):
        result = _cli("--verify", "--type", name)
        assert result.returncode == 0, result.stdout
        assert result.stdout == f"VERIFY OK: type {name!r} passes gate 1\n"

    def test_verify_isolates_per_type_findings(self, types_copy):
        _mutate(types_copy, "rfe", lambda d: d["pipeline"]["rubric"].__setitem__("ref", "short"))
        ok = _cli("--root", str(types_copy), "--verify", "--type", "initiative")
        assert ok.returncode == 0, ok.stdout
        bad = _cli("--root", str(types_copy), "--verify", "--type", "rfe")
        assert bad.returncode == 1
        assert bad.stdout.startswith("VERIFY FAILED: type 'rfe' — ")
        assert "pipeline.rubric.ref must be a 7-40 character lowercase hex commit SHA" in bad.stdout
        assert bad.stdout.count("\n") == 1  # one-line diagnosis

    def test_verify_keeps_cross_type_findings_involving_the_type(self, types_copy):
        _mutate(
            types_copy,
            MEMBER,
            lambda d: d["identity"]["jira"].update(project="RHAIRFE", issue_type="Feature Request"),
        )
        for name in SHIPPED:
            report = _validate(types_copy, only=name)
            assert report.types == [name]
            assert [f.type for f in report.findings] == ["*"]
            assert "duplicate effective binding" in report.findings[0].message

    def test_verify_drops_cross_type_findings_not_involving_the_type(self, tmp_path):
        root = _copy_types(tmp_path / "types")
        _third_type(root, "dup")
        _mutate(root, "dup", lambda d: d["identity"].__setitem__("local_prefix", "RFE-"))
        assert _validate(root, only=MEMBER).ok
        assert not _validate(root, only="dup").ok
        assert not _validate(root, only="rfe").ok

    def test_verify_json(self, types_copy):
        result = _cli("--root", str(types_copy), "--verify", "--type", "rfe", "--json")
        assert result.returncode == 0
        assert json.loads(result.stdout) == {"ok": True, "types": ["rfe"], "errors": []}

    def test_verify_leaves_out_the_eval_gate(self, types_copy):
        """Gate 3 decides what the pipeline needs. The eval pointers and the fragment/skeleton
        render belong to the eval harness and the full lint: a descriptor whose eval tree is
        broken still verifies, and the full lint still reports it."""

        def break_eval(d):
            d["eval"]["config"] = "eval-nope.yaml"
            d["eval"]["dataset"] = "eval/nope/cases"

        _mutate(types_copy, "rfe", break_eval)
        full = _validate(types_copy)
        _assert_finding(full, "eval.config: file not found: eval-nope.yaml", "rfe")
        _assert_finding(full, "eval.dataset: path not found: eval/nope/cases", "rfe")
        verify = _validate(types_copy, only="rfe", eval_gate=False)
        assert verify.ok, verify.lines()
        assert verify.warnings == []  # by design, not a degraded run
        result = _cli("--root", str(types_copy), "--verify", "--type", "rfe")
        assert result.returncode == 0, result.stdout
        assert result.stdout == "VERIFY OK: type 'rfe' passes gate 1\n"
        assert result.stderr == ""

    def test_verify_does_not_read_the_eval_fragment_schema(self, types_copy):
        """The eval gate's own inputs are left out with it: an invalid eval-fragment JSON
        Schema is a full-lint finding (registry level) and no verdict for --verify."""
        (types_copy / "_schema" / "eval-fragment.schema.json").write_text(
            json.dumps({"type": "nope"})
        )
        full = _validate(types_copy)
        _assert_finding(full, "eval-fragment.schema.json is not a valid JSON Schema", "*")
        verify = _validate(types_copy, only="rfe", eval_gate=False)
        assert verify.ok, verify.lines()
        result = _cli("--root", str(types_copy), "--verify", "--type", "rfe")
        assert result.returncode == 0, result.stdout
        assert result.stdout == "VERIFY OK: type 'rfe' passes gate 1\n"

    @pytest.mark.parametrize("name", SHIPPED)
    def test_verify_passes_from_a_staged_eval_workspace(self, tmp_path, name):
        """The shape of the directory the pipeline runs in under the eval harness: scripts/,
        types/ and the skills staged as copies (the fullsend runner materialises the
        workspace symlinks), no eval.yaml, no eval/. REPO_ROOT is then that directory. The
        2026-10-28 fullsend eval run failed SETUP there on eval.config, eval.dataset and
        the skeleton; the claude-code runner never saw it because its scripts/ symlink
        resolved REPO_ROOT to the full checkout."""
        staged = tmp_path / "workspace"
        ignore = shutil.ignore_patterns("__pycache__", "*.pyc")
        shutil.copytree(REPO_ROOT / "scripts", staged / "scripts", ignore=ignore)
        shutil.copytree(REPO_ROOT / "types", staged / "types", ignore=ignore)
        shutil.copytree(REPO_ROOT / ".claude" / "skills", staged / ".claude" / "skills")
        assert not (staged / "eval.yaml").exists() and not (staged / "eval").exists()
        result = subprocess.run(
            [sys.executable, "scripts/validate_types.py", "--verify", "--type", name],
            cwd=staged,
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=_clean_env(),
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert result.stdout == f"VERIFY OK: type {name!r} passes gate 1\n"
        # The full lint from the same directory does see the missing eval tree.
        full = subprocess.run(
            [sys.executable, "scripts/validate_types.py"],
            cwd=staged,
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=_clean_env(),
        )
        assert full.returncode == 1
        assert "eval.config: file not found: eval.yaml" in full.stdout

    def test_multiple_findings_are_joined_with_pipes(self, types_copy, capsys):
        def two(d):
            d["pipeline"]["rubric"]["ref"] = "short"
            d["schema"]["review"]["score_fields"] = []

        _mutate(types_copy, FAMILY, two)  # both keys are inherited by the member
        assert validate_types.main(["--root", str(types_copy), "--verify", "--type", MEMBER]) == 1
        out = capsys.readouterr().out
        assert out.startswith("VERIFY FAILED: type 'initiative-rhaistrat' — ")
        assert " | " in out


# ── jsonschema is a lazy dev dependency (Q5) ─────────────────────────────────────


class TestMissingJsonschema:
    def test_api_raises_missing_dependency_error(self, monkeypatch):
        monkeypatch.setitem(sys.modules, "jsonschema", None)
        with pytest.raises(MissingDependencyError, match="pip install -r requirements-dev.txt"):
            _validate(TYPES_ROOT)

    def test_cli_exits_2_on_stderr(self, monkeypatch, capsys):
        monkeypatch.setitem(sys.modules, "jsonschema", None)
        assert validate_types.main([]) == 2
        captured = capsys.readouterr()
        assert captured.out == ""
        assert captured.err.startswith(
            "ERROR *: jsonschema is required by scripts/validate_types.py"
        )

    def test_registry_does_not_need_jsonschema(self, monkeypatch):
        monkeypatch.setitem(sys.modules, "jsonschema", None)
        assert type_registry.load(root=TYPES_ROOT, extra_roots=[], env={}).names() == [
            "rfe",
            MEMBER,
            RSC,
        ]

    # Gate 3 runs in the pipeline's sandbox, which has PyYAML and no dev dependency: the
    # 2026-10-27 stage dry run showed the gate exiting 2 there and the run continuing with
    # no verdict. --verify now skips only the JSON-Schema shape check and decides on the
    # structural rules; the full lint keeps requiring jsonschema.
    def test_verify_decides_on_the_structural_rules_without_jsonschema(self, monkeypatch, capsys):
        monkeypatch.setitem(sys.modules, "jsonschema", None)
        assert validate_types.main(["--verify", "--type", "rfe", "--no-eval-sync"]) == 0
        captured = capsys.readouterr()
        assert captured.out.startswith(
            "VERIFY OK: type 'rfe' passes gate 1 (JSON-Schema shape check skipped: jsonschema"
        )
        assert captured.err.startswith(
            "WARN *: JSON-Schema shape check skipped: jsonschema is not installed"
        )

    def test_verify_without_jsonschema_still_catches_a_bad_rubric_pin(
        self, monkeypatch, capsys, types_copy
    ):
        monkeypatch.setitem(sys.modules, "jsonschema", None)
        _mutate(types_copy, "rfe", lambda d: d["pipeline"]["rubric"].__setitem__("ref", "e27d7"))
        rc = validate_types.main(
            ["--verify", "--type", "rfe", "--root", str(types_copy), "--no-eval-sync"]
        )
        assert rc == 1
        out = capsys.readouterr().out
        assert out.startswith("VERIFY FAILED: type 'rfe' — ")
        assert "pipeline.rubric.ref must be a 7-40 character lowercase hex commit SHA" in out
        assert out.rstrip().endswith("(JSON-Schema shape check skipped: jsonschema not installed)")

    @pytest.mark.parametrize("org", ["Red Hat AI", "a" * 65, 42, "rhai\n", "-rhai", ""], ids=repr)
    def test_verify_without_jsonschema_refuses_a_malformed_org(
        self, monkeypatch, capsys, types_copy, org
    ):
        monkeypatch.setitem(sys.modules, "jsonschema", None)
        _mutate(types_copy, "rfe", lambda d: d.__setitem__("org", org))
        rc = validate_types.main(
            ["--verify", "--type", "rfe", "--root", str(types_copy), "--no-eval-sync"]
        )
        assert rc == 1
        out = capsys.readouterr().out
        assert out.startswith("VERIFY FAILED: type 'rfe' — ")
        assert f"org must match {validate_types.ORG_RE.pattern}" in out
        assert repr(org) in out

    def test_verify_without_jsonschema_accepts_a_64_character_org(
        self, monkeypatch, capsys, types_copy
    ):
        monkeypatch.setitem(sys.modules, "jsonschema", None)
        _mutate(types_copy, "rfe", lambda d: d.__setitem__("org", "a" * 64))
        rc = validate_types.main(
            ["--verify", "--type", "rfe", "--root", str(types_copy), "--no-eval-sync"]
        )
        assert rc == 0, capsys.readouterr().out

    def test_api_degraded_report_names_the_skipped_check(self, monkeypatch):
        monkeypatch.setitem(sys.modules, "jsonschema", None)
        report = _validate(TYPES_ROOT, allow_missing_jsonschema=True)
        assert report.ok
        assert report.warnings == [validate_types.SHAPE_CHECK_SKIPPED]
        assert report.to_dict()["warnings"] == [validate_types.SHAPE_CHECK_SKIPPED]

    def test_a_rule_that_raises_without_the_shape_check_is_a_finding_not_a_traceback(
        self, monkeypatch, types_copy
    ):
        """Every structural rule reads the descriptor through _opt and tolerates a bad shape
        on its own; this pins the isolation for a rule that does raise: one finding naming
        the rule, the others still decide, never a traceback."""
        monkeypatch.setitem(sys.modules, "jsonschema", None)

        def boom(*args, **kwargs):
            raise TypeError("unhashable type: 'list'")

        monkeypatch.setattr(validate_types, "error_stub_messages", boom)
        report = _validate(types_copy, allow_missing_jsonschema=True, only="rfe")
        assert report.warnings == [validate_types.SHAPE_CHECK_SKIPPED]
        hits = _assert_finding(
            report,
            "review error stub: could not be checked without the JSON-Schema shape check: "
            "TypeError: unhashable type: 'list'",
            "rfe",
        )
        assert len(hits) == 1 and len(report.findings) == 1  # the other rules passed

    def test_the_full_lint_still_requires_jsonschema(self, monkeypatch):
        monkeypatch.setitem(sys.modules, "jsonschema", None)
        assert validate_types.main(["--no-eval-sync"]) == 2

    @pytest.mark.parametrize(
        "dotted, value",
        [
            ("identity.local_prefix", []),
            ("identity.jira.project", ["RHAIRFE"]),
            ("identity.id_field", ""),
        ],
    )
    def test_a_malformed_identity_string_is_a_finding_not_a_traceback(
        self, monkeypatch, types_copy, dotted, value
    ):
        """The cross-type rules hash these; without the shape check a list or an empty
        string reached _duplicates as a TypeError (fullsend and Qodo on #266)."""
        monkeypatch.setitem(sys.modules, "jsonschema", None)

        def set_dotted(d):
            node = d
            parts = dotted.split(".")
            for part in parts[:-1]:
                node = node[part]
            node[parts[-1]] = value

        _mutate(types_copy, "rfe", set_dotted)
        report = _validate(types_copy, allow_missing_jsonschema=True, only="rfe")
        assert not report.ok
        _assert_finding(report, f"{dotted} must be a non-empty string, got {value!r}", "rfe")
        assert not _find(report, "could not be checked")  # every rule ran to a verdict

    @pytest.mark.parametrize(
        "dotted, how",
        [
            ("identity.jira.project", "missing"),
            ("identity.jira.issue_type", "null"),
            ("identity.local_prefix", "missing"),
            ("identity.id_field", "null"),
        ],
    )
    def test_a_missing_or_null_identity_string_is_a_finding_without_jsonschema(
        self, monkeypatch, types_copy, dotted, how
    ):
        """The schema requires these; without it a None slipped through the string check
        (fullsend on #266, round 2)."""
        monkeypatch.setitem(sys.modules, "jsonschema", None)

        def drop(d):
            node = d
            parts = dotted.split(".")
            for part in parts[:-1]:
                node = node[part]
            if how == "missing":
                del node[parts[-1]]
            else:
                node[parts[-1]] = None

        _mutate(types_copy, "rfe", drop)
        report = _validate(types_copy, allow_missing_jsonschema=True, only="rfe")
        _assert_finding(report, f"{dotted} is required, got None", "rfe")

    def test_one_failing_rule_does_not_hide_the_rubric_pin_diagnosis(self, monkeypatch, types_copy):
        """Rules run on their own without the shape check: a rule that raises on a malformed
        shape is its own finding and the bad pin is still diagnosed (Qodo on #266)."""
        monkeypatch.setitem(sys.modules, "jsonschema", None)

        def boom(*args, **kwargs):
            raise AttributeError("'list' object has no attribute 'get'")

        monkeypatch.setattr(validate_types, "alignment_labels_messages", boom)
        _mutate(types_copy, "rfe", lambda d: d["pipeline"]["rubric"].__setitem__("ref", "e27d7"))
        report = _validate(types_copy, allow_missing_jsonschema=True, only="rfe")
        _assert_finding(
            report, "pipeline.rubric.ref must be a 7-40 character lowercase hex commit SHA", "rfe"
        )
        _assert_finding(
            report,
            "conventions.labels.alignment: could not be checked without the JSON-Schema shape "
            "check: AttributeError",
            "rfe",
        )
        assert len(report.findings) == 2

    def test_an_unsupported_schema_version_is_caught_without_jsonschema(
        self, monkeypatch, types_copy
    ):
        monkeypatch.setitem(sys.modules, "jsonschema", None)
        _mutate(types_copy, "rfe", lambda d: d.__setitem__("schema_version", 2))
        report = _validate(types_copy, allow_missing_jsonschema=True, only="rfe")
        _assert_finding(report, "schema_version must be 1 (the v1 descriptor shape), got 2", "rfe")

    def test_a_boolean_schema_version_is_caught_without_jsonschema(self, monkeypatch, types_copy):
        monkeypatch.setitem(sys.modules, "jsonschema", None)
        _mutate(types_copy, "rfe", lambda d: d.__setitem__("schema_version", True))
        report = _validate(types_copy, allow_missing_jsonschema=True, only="rfe")
        hits = _assert_finding(report, "schema_version must be 1", "rfe")
        assert all(h.message.endswith("got True") for h in hits)

    @pytest.mark.parametrize("kind", ["Work-Item", 3])
    def test_an_unknown_or_non_string_kind_is_caught_without_jsonschema(
        self, monkeypatch, types_copy, kind
    ):
        monkeypatch.setitem(sys.modules, "jsonschema", None)
        _mutate(types_copy, "rfe", lambda d: d.__setitem__("kind", kind))
        report = _validate(types_copy, allow_missing_jsonschema=True, only="rfe")
        _assert_finding(
            report,
            f"kind must be 'work-item' (the v1 engine's kind), got {kind!r}",
            "rfe",
        )

    def test_a_reserved_sibling_kind_is_reported_once_without_jsonschema(
        self, monkeypatch, types_copy
    ):
        monkeypatch.setitem(sys.modules, "jsonschema", None)
        _mutate(types_copy, "rfe", lambda d: d.__setitem__("kind", "strategy"))
        report = _validate(types_copy, allow_missing_jsonschema=True, only="rfe")
        _assert_finding(report, "kind 'strategy' cannot be registered", "rfe")
        assert not _find(report, "kind must be", "rfe")
        assert len(_find(report, "kind", "rfe")) == 1

    def test_an_absent_kind_keeps_the_default_without_jsonschema(self, monkeypatch, types_copy):
        monkeypatch.setitem(sys.modules, "jsonschema", None)
        _mutate(types_copy, "rfe", lambda d: d.pop("kind", None))
        report = _validate(types_copy, allow_missing_jsonschema=True, only="rfe")
        assert report.ok and report.warnings == [validate_types.SHAPE_CHECK_SKIPPED]

    @pytest.mark.parametrize(
        "section, key, value",
        [
            ("snapshot", "prefix", "*"),
            ("snapshot", "prefix", "issue-snapshot"),  # no trailing dash
            ("snapshot", "report_prefix", "Report-"),
            ("snapshot", "results_subdir", "../escape"),
            ("pipeline", "poll_prefix", "rfe"),  # no trailing dash
            ("pipeline", "state_prefix", "Initiative-"),
            ("pipeline", "scorer_agent", "a/b"),
            ("pipeline", "scorer_agent", 7),  # not a string
        ],
    )
    def test_a_path_bound_value_outside_the_schema_grammar_is_a_finding_without_jsonschema(
        self, monkeypatch, types_copy, section, key, value
    ):
        """snapshot.prefix '*' reached snapshot_fetch's {prefix}*.yaml glob when --verify ran
        without the shape check (fullsend on #266, round 3)."""
        monkeypatch.setitem(sys.modules, "jsonschema", None)
        dotted = f"{section}.{key}"
        _mutate(types_copy, "rfe", lambda d: d.setdefault(section, {}).__setitem__(key, value))
        report = _validate(types_copy, allow_missing_jsonschema=True, only="rfe")
        hits = _assert_finding(report, f"{dotted} must ", "rfe")
        assert validate_types.PATH_VALUE_PATTERNS[dotted] in hits[0].message
        assert hits[0].message.endswith(f"got {value!r}")

    @pytest.mark.parametrize("dotted", ["pipeline.poll_prefix", "pipeline.state_prefix"])
    def test_an_empty_poll_or_state_prefix_passes_without_jsonschema(
        self, monkeypatch, types_copy, dotted
    ):
        """The schema allows '' for both (grandfathered for rfe)."""
        monkeypatch.setitem(sys.modules, "jsonschema", None)
        section, key = dotted.split(".")
        _mutate(types_copy, "rfe", lambda d: d.setdefault(section, {}).__setitem__(key, ""))
        report = _validate(types_copy, allow_missing_jsonschema=True, only="rfe")
        assert not _find(report, f"{dotted} must", "rfe")
        assert report.ok

    def test_a_lowercase_local_prefix_is_a_grammar_finding_without_jsonschema(
        self, monkeypatch, types_copy
    ):
        monkeypatch.setitem(sys.modules, "jsonschema", None)
        _mutate(types_copy, "rfe", lambda d: d["identity"].__setitem__("local_prefix", "rfe-"))
        report = _validate(types_copy, allow_missing_jsonschema=True, only="rfe")
        _assert_finding(
            report,
            "identity.local_prefix must match "
            + validate_types.PATH_VALUE_PATTERNS["identity.local_prefix"]
            + ", got 'rfe-'",
            "rfe",
        )

    def test_an_empty_local_prefix_is_reported_once_without_jsonschema(
        self, monkeypatch, types_copy
    ):
        """The required check owns the empty case; the grammar check does not repeat it."""
        monkeypatch.setitem(sys.modules, "jsonschema", None)
        _mutate(types_copy, "rfe", lambda d: d["identity"].__setitem__("local_prefix", ""))
        report = _validate(types_copy, allow_missing_jsonschema=True, only="rfe")
        assert len(_find(report, "identity.local_prefix", "rfe")) == 1

    def test_path_value_patterns_equal_the_schemas_own(self):
        """Drift pin: every PATH_VALUE_PATTERNS regex is the pattern the schema carries for
        that field, so a schema change cannot silently diverge from the degraded check."""
        schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
        found = {}  # property/def names from the root (structure keys omitted) -> patterns

        def walk(node, names):
            if not isinstance(node, dict):
                return
            if "pattern" in node and isinstance(node["pattern"], str) and names:
                found.setdefault(tuple(names), set()).add(node["pattern"])
            for container in ("properties", "$defs"):
                children = node.get(container)
                if isinstance(children, dict):
                    for name, child in children.items():
                        walk(child, names + [name])
            walk(node.get("items"), names)
            for combinator in ("allOf", "anyOf", "oneOf"):
                for child in node.get(combinator) or []:
                    walk(child, names)

        walk(schema, [])
        for dotted, pattern in validate_types.PATH_VALUE_PATTERNS.items():
            parts = tuple(dotted.split("."))
            # A single name is a root property; otherwise the dotted tail ends the path.
            tails = {
                names: patterns
                for names, patterns in found.items()
                if (names == parts if len(parts) == 1 else names[-len(parts) :] == parts)
            }
            assert tails, f"no schema pattern found for {dotted}"
            for names, patterns in tails.items():
                assert patterns == {pattern}, f"{dotted} drifted from the schema at {names}"

    @pytest.mark.parametrize("dotted", ["snapshot.prefix", "pipeline.scorer_agent"])
    def test_an_explicit_null_path_value_is_a_finding_without_jsonschema(
        self, monkeypatch, types_copy, dotted
    ):
        monkeypatch.setitem(sys.modules, "jsonschema", None)
        section, key = dotted.split(".")
        _mutate(types_copy, "rfe", lambda d: d[section].__setitem__(key, None))
        report = _validate(types_copy, allow_missing_jsonschema=True, only="rfe")
        _assert_finding(
            report,
            f"{dotted} must be a string matching {validate_types.PATH_VALUE_PATTERNS[dotted]}, "
            "got None",
            "rfe",
        )

    def test_an_absent_path_value_is_still_skipped_without_jsonschema(
        self, monkeypatch, types_copy
    ):
        """Absent is the schema's call (required or optional), not this loop's."""
        monkeypatch.setitem(sys.modules, "jsonschema", None)
        _mutate(types_copy, "rfe", lambda d: d["snapshot"].pop("prefix"))
        report = _validate(types_copy, allow_missing_jsonschema=True, only="rfe")
        assert not _find(report, "snapshot.prefix", "rfe")

    @pytest.mark.parametrize(
        "path, value",
        [
            (("dirs", "tasks"), "rfe-tasks"),  # no artifacts/ prefix
            (("dirs", "reviews"), "artifacts/a/b"),
            (("pipeline", "prompts", "template"), "/etc/passwd"),
            (("pipeline", "prompts", "review_rules"), "../outside.md"),
            (("pipeline", "dimensions", 0, "prompt"), "typed prompt.md"),  # whitespace
            (("pipeline", "dimensions", 0, "name"), "Feasibility"),
            (("pipeline", "dimensions", 0, "setup"), "/abs/setup.sh"),
            (("pipeline", "context_sources", 0, "bootstrap"), "a/../../b.sh"),
            (("pipeline", "context_sources", 0, "args", 1), "{tmp}"),  # format_map would raise
            (("pipeline", "context_sources", 0, "args", 1), "rfe; rm -rf ."),
            (("pipeline", "context_sources", 0, "args", 1), "../outside"),
            (("pipeline", "rubric", "path"), "../etc/rubric.md"),
            (("pipeline", "rubric", "export"), "rubric.md"),
            (("eval", "config"), "/tmp/eval.yaml"),
            (("eval", "dataset"), "eval/dataset/../.."),
            (("dirs", "tasks"), None),  # explicit null
            (("pipeline", "dimensions", 0, "prompt"), 7),  # not a string
        ],
    )
    def test_a_path_bound_value_outside_the_containment_grammar_is_a_finding(
        self, monkeypatch, types_copy, path, value
    ):
        """Every value the schema binds to repo_path / artifact_dir / the dimension name
        grammar is checked without jsonschema, so none can be absolute or escape the root."""
        monkeypatch.setitem(sys.modules, "jsonschema", None)

        def mutate(d):
            node = d
            for part in path[:-1]:
                node = node[part]
            node[path[-1]] = value

        _mutate(types_copy, "rfe", mutate)
        label = "".join(f"[{p}]" if isinstance(p, int) else f".{p}" for p in path).lstrip(".")
        report = _validate(types_copy, allow_missing_jsonschema=True, only="rfe")
        hits = _assert_finding(report, f"{label} must ", "rfe")
        assert hits[0].message.endswith(f"got {value!r}")

    def test_a_condition_context_exists_outside_the_grammar_is_a_finding(
        self, monkeypatch, types_copy
    ):
        monkeypatch.setitem(sys.modules, "jsonschema", None)
        _mutate(
            types_copy,
            "rfe",
            lambda d: d["pipeline"]["dimensions"][0].__setitem__(
                "condition", {"context_exists": "/abs/context"}
            ),
        )
        report = _validate(types_copy, allow_missing_jsonschema=True, only="rfe")
        _assert_finding(
            report,
            "pipeline.dimensions[0].condition.context_exists must match "
            + validate_types.REPO_PATH_PATTERN
            + ", got '/abs/context'",
            "rfe",
        )

    def test_a_null_rubric_export_is_valid_without_jsonschema(self, monkeypatch, types_copy):
        """pipeline.rubric.export may be null (nothing exports the rubric)."""
        monkeypatch.setitem(sys.modules, "jsonschema", None)
        _mutate(types_copy, "rfe", lambda d: d["pipeline"]["rubric"].__setitem__("export", None))
        report = _validate(types_copy, allow_missing_jsonschema=True, only="rfe")
        assert not _find(report, "pipeline.rubric.export", "rfe")

    @pytest.mark.parametrize(
        "dotted, value",
        [
            ("dirs", ["artifacts/x"]),
            ("pipeline.prompts", "types/rfe/template.md"),
            ("pipeline.dimensions", {"name": "feasibility"}),
            ("pipeline.context_sources", "scripts/bootstrap.sh"),
            ("pipeline.context_sources.0.args", "--type rfe"),
            ("pipeline.dimensions.0", "feasibility"),
        ],
    )
    def test_a_malformed_container_is_one_finding_naming_the_field(
        self, monkeypatch, types_copy, dotted, value
    ):
        monkeypatch.setitem(sys.modules, "jsonschema", None)

        def mutate(d):
            parts = dotted.split(".")
            node = d
            for part in parts[:-1]:
                node = node[int(part)] if isinstance(node, list) else node[part]
            last = parts[-1]
            if isinstance(node, list):
                node[int(last)] = value
            else:
                node[last] = value

        _mutate(types_copy, "rfe", mutate)
        report = _validate(types_copy, allow_missing_jsonschema=True, only="rfe")
        label = dotted.replace(".0", "[0]")
        hits = _find(report, f"{label} must be a ", "rfe")
        assert len(hits) == 1

    def test_containment_patterns_equal_the_schemas_own(self):
        """Drift pin: the containment grammars are the schema's $defs patterns."""
        defs = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))["$defs"]
        assert validate_types.REPO_PATH_PATTERN == defs["repo_path"]["pattern"]
        assert validate_types.ARTIFACT_DIR_PATTERN == defs["artifact_dir"]["pattern"]
        assert (
            validate_types.DIMENSION_NAME_PATTERN
            == defs["dimension"]["properties"]["name"]["pattern"]
        )
        schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
        pipeline = defs[schema["properties"]["pipeline"]["$ref"].rsplit("/", 1)[1]]
        sources = pipeline["properties"]["context_sources"]
        args = sources["items"]["properties"]["args"]["items"]["pattern"]
        assert validate_types.CONTEXT_ARG_PATTERN == args

    def test_what_degraded_mode_does_not_catch_is_documented(self, monkeypatch, types_copy):
        """An unknown top-level key is a schema finding only: without jsonschema it passes.
        Pinned so the limit stays deliberate (and the full lint still catches it)."""
        monkeypatch.setitem(sys.modules, "jsonschema", None)
        _mutate(types_copy, "rfe", lambda d: d.__setitem__("bogus_key", 1))
        report = _validate(types_copy, allow_missing_jsonschema=True, only="rfe")
        assert report.ok and report.warnings == [validate_types.SHAPE_CHECK_SKIPPED]

    def test_jsonschema_is_listed_in_requirements_dev(self):
        text = (REPO_ROOT / "requirements-dev.txt").read_text(encoding="utf-8")
        assert re.search(r"^jsonschema\b", text, re.MULTILINE)


# ── the paper epic descriptor (Q18) ──────────────────────────────────────────────


@pytest.fixture(scope="module")
def epic():
    """The paper epic descriptor, parsed once per module (a class-scoped fixture defined
    as an instance method is deprecated in pytest 9 and an error in pytest 10)."""
    return _read_yaml(EPIC_FIXTURE)


class TestEpicFixture:
    def test_validates_against_the_shipped_schema(self, epic):
        with open(SCHEMA_PATH, encoding="utf-8") as fh:
            schema = json.load(fh)
        errors = list(jsonschema.Draft202012Validator(schema).iter_errors(epic))
        assert errors == [], [e.message for e in errors]

    def test_schema_messages_helper_agrees(self, epic):
        with open(SCHEMA_PATH, encoding="utf-8") as fh:
            schema = json.load(fh)
        desc = type_registry.Descriptor("epic", epic, path=EPIC_FIXTURE)
        assert validate_types.schema_messages(desc, schema) == []

    def test_is_not_registered(self):
        reg = type_registry.load(root=TYPES_ROOT, extra_roots=[], env={})
        assert "epic" not in reg.names()
        assert not (TYPES_ROOT / "epic").exists()

    def test_loads_from_the_fixtures_root(self):
        reg = type_registry.load(root=FIXTURES_TYPES_ROOT, extra_roots=[], env={})
        assert reg.names() == ["epic"]
        binding = reg.get("epic").binding()
        assert (binding["project"], binding["issue_type"]) == ("RHAI", "Epic")
        assert binding["key_prefixes"] == ["RHAI-"]

    def test_composite_local_id_matches_epic_only(self, epic):
        reg = type_registry.load(root=TYPES_ROOT, extra_roots=[], env={})
        pattern = epic["identity"]["local_id_pattern"]
        assert re.fullmatch(pattern, "RHAISTRAT-1234-E001")
        assert re.fullmatch(pattern, "RHAISTRAT-1234-BRANCH-A-E002")
        for name in SHIPPED:
            assert re.fullmatch(reg.get(name).local_id_pattern, "RHAISTRAT-1234-E001") is None
        assert re.fullmatch(pattern, "RFE-001") is None
        assert re.fullmatch(pattern, "INIT-001") is None

    def test_gate_1_refuses_to_register_it(self):
        """Schema-valid, never runnable here: the fixtures root as a registry trips the
        kind rule (and its epic-creator-relative paths), which is exactly Q18's point."""
        report = validate_all(root=FIXTURES_TYPES_ROOT, extra_roots=[], env={}, repo_root=REPO_ROOT)
        assert not report.ok
        _assert_finding(report, "kind 'decomposition' cannot be registered", "epic")
        assert not _find(report, "pipeline.rubric.ref must be")  # D3 branch, not a ref

    def test_reserved_vocabulary_is_exercised(self, epic):
        assert epic["kind"] == "decomposition"
        assert epic["snapshot"] == {"mode": "none", "processed_gate": "remote_children"}
        assert epic["pipeline"]["rubric"]["repo"] == "self"
        assert epic["inputs"][0]["from_type"] == "strategy"
        assert epic["schema"]["task"]["priority"]["map_to_tracker"] == {
            "P0": "Critical",
            "P1": "Major",
            "P2": "Minor",
        }


# ── the design's "extra types" CI test ───────────────────────────────────────────


def _third_type_with_own_files(root, name="docs"):
    """``_third_type`` whose typed files live under ITS root (``types/<name>/...`` paths,
    copies of the shipped rfe files), the layout a real drop-in ships."""
    extra = _third_type(root, name)
    data = _read_yaml(extra / name / "type.yaml")
    for key, rel in list(data["pipeline"]["prompts"].items()):
        data["pipeline"]["prompts"][key] = rel.replace("types/rfe/", f"types/{name}/")
    for dim in data["pipeline"]["dimensions"]:
        dim["prompt"] = dim["prompt"].replace("types/rfe/", f"types/{name}/")
    _write_yaml(extra / name / "type.yaml", data)
    shutil.copy(TYPES_ROOT / "rfe" / "template.md", extra / name / "template.md")
    shutil.copytree(TYPES_ROOT / "rfe" / "prompts", extra / name / "prompts")
    shutil.copytree(TYPES_ROOT / "rfe" / "dimensions", extra / name / "dimensions")
    return extra


class TestDropInTypedFiles:
    """CodeRabbit on #200: gate 1 resolves typed files through Descriptor.typed_path — the
    absolute form Descriptor.launch_path falls back to off the checkout — so a drop-in root's
    own files are the ones checked and linted, and a missing one is reported against its root,
    never masked by a repository file of the same relative path."""

    def test_own_files_pass_gate_1_and_match_the_launch_block(self, tmp_path):
        extra = _third_type_with_own_files(tmp_path / "extra")
        report = _validate(TYPES_ROOT, extra_roots=[extra])
        assert report.ok, report.lines()
        desc = type_registry.load(root=TYPES_ROOT, extra_roots=[extra], env={}).get("docs")
        block = dict(type_registry.launch_vars(desc, "split"))
        assert block["SPLIT_RULES_PATH"] == str((extra / "docs/prompts/split-rules.md").resolve())
        assert block["TEMPLATE_PATH"].startswith(str(extra.resolve()))

    def test_own_split_rules_are_token_linted(self, tmp_path):
        extra = _third_type_with_own_files(tmp_path / "extra")
        own = extra / "docs" / "prompts" / "split-rules.md"
        own.write_text(own.read_text(encoding="utf-8").replace("{TEMPLATE_PATH}", ""), "utf-8")
        report = _validate(TYPES_ROOT, extra_roots=[extra])
        _assert_finding(
            report,
            "pipeline.prompts.split_rules: types/docs/prompts/split-rules.md lacks the launcher "
            "token {TEMPLATE_PATH}",
            "docs",
        )
        assert not _find(report, "lacks the launcher token", "rfe")  # the shipped file is intact

    def test_a_missing_own_file_is_reported_against_its_root(self, tmp_path):
        extra = _third_type_with_own_files(tmp_path / "extra")
        (extra / "docs" / "template.md").unlink()
        (extra / "docs" / "dimensions" / "feasibility.md").unlink()
        report = _validate(TYPES_ROOT, extra_roots=[extra])
        hits = _assert_finding(report, "pipeline.prompts.template: file not found:", "docs")
        assert hits[0].message == (
            "pipeline.prompts.template: file not found: types/docs/template.md "
            f"(resolved to {(extra / 'docs' / 'template.md').resolve()})"
        )
        _assert_finding(report, "pipeline.dimensions[0].prompt: file not found:", "docs")
        # the repository copies exist and used to mask exactly this
        assert (TYPES_ROOT / "rfe" / "template.md").is_file()
        assert not _find(report, "not found", "rfe")

    def test_shipped_descriptors_are_unchanged(self):
        report = _validate(TYPES_ROOT)
        assert report.ok, report.lines()
        assert not [m for m in _messages(report) if "resolved to" in m]


class TestExtraTypes:
    def test_third_type_is_discovered_and_passes_gate_1(self, tmp_path):
        extra = _third_type(tmp_path / "extra")
        reg = type_registry.load(root=TYPES_ROOT, extra_roots=[extra], env={})
        assert reg.names() == ["rfe", "docs", MEMBER, RSC]
        report = _validate(TYPES_ROOT, extra_roots=[extra])
        assert report.ok, report.lines()
        assert report.types == ["rfe", "docs", MEMBER, RSC]

    def test_third_type_via_env_variable(self, tmp_path):
        extra = _third_type(tmp_path / "extra")
        env = {"RFE_CREATOR_EXTRA_TYPES": str(extra)}
        assert type_registry.load(root=TYPES_ROOT, env=env).names() == ["rfe", "docs", MEMBER, RSC]
        report = validate_all(root=TYPES_ROOT, env=env, repo_root=REPO_ROOT)
        assert report.ok, report.lines()

    def test_cli_with_env_variable(self, tmp_path):
        extra = _third_type(tmp_path / "extra")
        result = _cli(env={"RFE_CREATOR_EXTRA_TYPES": str(extra)})
        assert result.returncode == 0, result.stdout + result.stderr
        assert result.stdout == (
            "OK: 4 type(s) valid: rfe, docs, initiative-rhaistrat, react-shopping-cart; "
            "1 family(ies) checked: "
            "initiative\n"
        )

    def test_cli_with_extra_roots_option(self, tmp_path):
        extra = _third_type(tmp_path / "extra")
        result = _cli("--extra-roots", str(extra), "--json")
        assert result.returncode == 0, result.stdout + result.stderr
        assert json.loads(result.stdout)["types"] == ["rfe", "docs", MEMBER, RSC]

    def test_third_type_verify(self, tmp_path):
        extra = _third_type(tmp_path / "extra")
        result = _cli("--extra-roots", str(extra), "--verify", "--type", "docs")
        assert result.returncode == 0, result.stdout
        assert result.stdout == "VERIFY OK: type 'docs' passes gate 1\n"

    def test_cli_extra_roots_grammar_matches_the_registry_cli(self, tmp_path):
        """A trailing separator is not an extra (cwd) root, and "" is an explicit empty
        list that switches the env seam off — the same parse_extra_roots grammar."""
        extra = _third_type(tmp_path / "extra")
        trailing = _cli("--extra-roots", str(extra) + os.pathsep, "--json")
        assert trailing.returncode == 0, trailing.stdout + trailing.stderr
        assert json.loads(trailing.stdout)["types"] == ["rfe", "docs", MEMBER, RSC]
        explicit_empty = _cli(
            "--extra-roots", "", "--json", env={"RFE_CREATOR_EXTRA_TYPES": str(extra)}
        )
        assert explicit_empty.returncode == 0, explicit_empty.stdout + explicit_empty.stderr
        assert json.loads(explicit_empty.stdout)["types"] == ["rfe", MEMBER, RSC]

    def test_headless_gate_applies_to_the_validator(self, tmp_path):
        """PR1-05: under a CI marker the env seam is honoured only for allowlisted roots."""
        extra = _third_type(tmp_path / "extra")
        gated = validate_all(
            root=TYPES_ROOT,
            env={"RFE_CREATOR_EXTRA_TYPES": str(extra), "CI": "true"},
            repo_root=REPO_ROOT,
        )
        assert gated.ok and gated.types == ["rfe", MEMBER, RSC]
        allowed = validate_all(
            root=TYPES_ROOT,
            env={
                "RFE_CREATOR_EXTRA_TYPES": str(extra),
                "CI": "true",
                "RFE_CREATOR_EXTRA_TYPES_ALLOWLIST": str(extra),
            },
            repo_root=REPO_ROOT,
        )
        assert allowed.ok and allowed.types == ["rfe", "docs", MEMBER, RSC]
        cli = _cli(env={"RFE_CREATOR_EXTRA_TYPES": str(extra), "GITHUB_ACTIONS": "true"})
        assert cli.returncode == 0, cli.stdout + cli.stderr
        assert cli.stdout == OK_LINE
        assert "ignoring RFE_CREATOR_EXTRA_TYPES" in cli.stderr

    def test_drop_in_passes_the_same_gates(self, tmp_path):
        """A drop-in that merely renames rfe collides on every cross-type invariant."""
        extra = tmp_path / "extra"
        shutil.copytree(TYPES_ROOT / "rfe", extra / "clone")
        _mutate(extra, "clone", lambda d: d.__setitem__("type", "clone"))
        report = _validate(TYPES_ROOT, extra_roots=[extra])
        assert not report.ok
        _assert_finding(report, "duplicate effective binding (jira, RHAIRFE, Feature Request)", "*")
        _assert_finding(report, "duplicate identity.local_prefix 'RFE-'", "*")
        _assert_finding(report, "duplicate identity.id_field 'rfe_id'", "*")
        _assert_finding(report, "snapshot.prefix collision:", "*")
        _assert_finding(report, "pipeline.poll_prefix is empty for type 'clone'", "*")
        _assert_finding(report, "snapshot.report_prefix is empty for type 'clone'", "*")
        _assert_finding(report, "snapshot.results_subdir is empty for type 'clone'", "*")

    def test_drop_in_schema_findings_are_reported_under_its_name(self, tmp_path):
        extra = _third_type(tmp_path / "extra")
        _mutate(extra, "docs", lambda d: d.pop("index"))
        report = _validate(TYPES_ROOT, extra_roots=[extra])
        _assert_finding(report, "'index' is a required property", "docs")
        assert _messages(report, "rfe") == []
        assert _messages(report, MEMBER) == []


# ── the reserved inputs: block against strat-creator's real gate (PR1-15, R1) ─────────

_LABEL_REF_RE = re.compile(r"^\$\{types\.([a-z][a-z0-9-]*)\.labels\.([a-z][a-z0-9_.]*)\}$")


@pytest.fixture(scope="module")
def strat_inputs():
    return _read_yaml(STRAT_INPUTS_FIXTURE)


class TestStratInputs:
    """design §3.7 / §11 R1: the reserved `inputs:` vocabulary must be able to DESCRIBE
    strat-creator's rfe -> strategy intake gate (config/pipeline-settings.yaml@e6b5bf0)
    without an evaluator in rfe-creator. The fixture is data under tests/fixtures/ (not a
    registered type); its `strat_creator:` block carries the verbatim source values."""

    def test_fixture_is_the_strat_creator_gate(self, strat_inputs):
        (entry,) = strat_inputs["inputs"]
        src = strat_inputs["strat_creator"]
        assert entry["from_type"] == "rfe"
        assert entry["relation"] == {
            "kind": "clones",
            "link_type": "Cloners",
            "direction": "derived_is_inward",
        }
        assert entry["source_ref_field"] == "source_rfe"
        gate = entry["gate"]
        assert gate["labels_any"] == ["${types.rfe.labels.rubric_pass}", "tech-reviewed"]
        assert gate["labels_all"] == []
        assert gate["statuses_not"] == src["excluded_statuses"] == ["Closed", "Resolved", "Draft"]
        assert gate["any_of"][0] == {"labels_any": src["required_labels"]}
        assert gate["any_of"][1] == {
            "fields": {"customfield_10855": {"name_in": src["target_versions"]}}
        }
        assert len(src["target_versions"]) == 24
        assert entry["body_source"] == {
            "attachment": "{key}-strategy.md",
            "fallback": "description",
        }
        assert entry["skip_if"]["labels_any"] == src["skip_labels"]
        assert entry["skip_if"]["statuses"] == src["excluded_strat_statuses"]
        assert entry["skip_if"]["single_open_unlabeled_override"] is True

    def test_validates_against_the_shipped_input_schema(self, strat_inputs):
        """The block validates against $defs/input verbatim (a fresh root schema reusing
        the shipped $defs, so every $ref resolves exactly as it does for a descriptor)."""
        with open(SCHEMA_PATH, encoding="utf-8") as fh:
            shipped = json.load(fh)
        wrapper = {
            "$schema": shipped["$schema"],
            "$defs": shipped["$defs"],
            "type": "array",
            "minItems": 1,
            "items": {"$ref": "#/$defs/input"},
        }
        errors = list(jsonschema.Draft202012Validator(wrapper).iter_errors(strat_inputs["inputs"]))
        assert errors == [], [e.message for e in errors]

    def test_a_descriptor_carrying_it_passes_gate_1(self, tmp_path, strat_inputs):
        extra = _third_type(tmp_path / "extra")
        _mutate(extra, "docs", lambda d: d.__setitem__("inputs", strat_inputs["inputs"]))
        report = _validate(TYPES_ROOT, extra_roots=[extra])
        assert report.ok, report.lines()

    def test_rubric_pass_reference_resolves_to_the_published_label(self, strat_inputs):
        """R7: strat-creator's quality_labels literal IS rfe's exported rubric_pass label;
        the ${types.rfe.labels.rubric_pass} reference form resolves to it through the registry."""
        reg = type_registry.load(root=TYPES_ROOT, extra_roots=[], env={})
        (entry,) = strat_inputs["inputs"]
        resolved = []
        for token in entry["gate"]["labels_any"]:
            m = _LABEL_REF_RE.match(token)
            resolved.append(reg.get(m.group(1)).labels[m.group(2)] if m else token)
        assert resolved == strat_inputs["strat_creator"]["quality_labels"]
        assert resolved[0] == "rfe-creator-autofix-rubric-pass"

    def test_recorded_gaps_name_the_two_no_home_facts(self, strat_inputs):
        gaps = " ".join(strat_inputs["not_expressible_at_v1"])
        assert "excluded_labels" in gaps and "strat-creator-processing" in gaps
        assert "customfield_10855" in gaps and "Target Version" in gaps

    def test_no_script_reads_the_reserved_keys(self):
        """PR1-15: rfe-creator ships NO gate evaluator — nothing in scripts/ reads kind,
        inputs or produces from a descriptor (the registry and the validator excepted)."""
        pattern = re.compile(r"""(get\(|\[)["'](kind|inputs|produces)["']""")
        offenders = []
        for path in sorted((REPO_ROOT / "scripts").glob("*.py")):
            if path.name in ("type_registry.py", "validate_types.py"):
                continue
            for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if pattern.search(line) and "descriptor" in line.lower():
                    offenders.append(f"{path.name}:{lineno}: {line.strip()}")
        assert offenders == []


class _FakeDesc:
    """Minimal Descriptor stand-in: dotted get(), dirs(), typed_path() and the id properties."""

    def __init__(self, name, data, dirs=None, path=None):
        self.name = name
        self.path = Path(path) if path is not None else None
        self._data = data
        self._dirs = dirs or {
            "tasks": "artifacts/x-tasks",
            "reviews": "artifacts/x-reviews",
            "originals": "artifacts/x-originals",
        }

    def get(self, dotted, default=None):
        return self._data.get(dotted, default)

    def typed_path(self, rel):
        return type_registry.Descriptor.typed_path(self, rel)

    def dirs(self, form="artifacts"):
        if form == "bare":
            return {k: v.split("/", 1)[1] for k, v in self._dirs.items()}
        return dict(self._dirs)

    @property
    def local_id_pattern(self):
        return self._data["identity.local_id_pattern"]

    @property
    def key_prefixes(self):
        return list(self._data.get("identity.jira.key_prefixes", []))

    @property
    def id_field(self):
        return self._data.get("identity.id_field", "x_id")


def test_gate1_rejects_dimension_names_that_collide_with_engine_phases(tmp_path):
    desc = _FakeDesc(
        "x",
        {
            "pipeline.dimensions": [
                {"name": "assess"},
                {"name": "feasibility"},
                {"name": "feasibility"},
            ]
        },
    )
    msgs = validate_types.path_messages(desc, tmp_path)
    assert any("collides with an engine phase" in m for m in msgs)
    assert any("declared twice" in m for m in msgs)


def test_gate1_ignores_malformed_dimension_names(tmp_path):
    """An unhashable or non-string name is the schema check's finding, not a TypeError here."""
    desc = _FakeDesc(
        "x",
        {
            "pipeline.dimensions": [
                {"name": []},
                {"name": {"a": 1}},
                {"name": 3},
                {"name": "review"},
            ]
        },
    )
    msgs = validate_types.path_messages(desc, tmp_path)
    assert any("collides with an engine phase" in m for m in msgs)
    assert not any("declared twice" in m for m in msgs)


def test_gate1_rejects_dimension_names_that_shadow_a_launch_var(tmp_path):
    """CodeRabbit on #200: a dimension named rules / template / prompt ... renders a <NAME>_PATH
    key the launch block already carries, and a-b / a_b normalise to one stem — either would put
    two lines under one key in front of the agent. LAUNCH_KEYS is the shared list."""
    desc = _FakeDesc(
        "x",
        {
            "pipeline.dimensions": [
                {"name": "rules"},
                {"name": "template"},
                {"name": "assess-x"},
                {"name": "assess_x"},
                {"name": "feasibility"},
            ]
        },
    )
    msgs = validate_types.path_messages(desc, tmp_path)
    assert "pipeline.dimensions name 'rules' renders RULES_PATH, a launch-block key" in msgs
    assert "pipeline.dimensions name 'template' renders TEMPLATE_PATH, a launch-block key" in msgs
    assert "pipeline.dimensions name 'assess_x' normalises to ASSESS_X like 'assess-x'" in msgs
    assert not [m for m in msgs if "'feasibility'" in m]
    for reserved in ("sections", "prompt", "revise_rules", "split_rules", "create_guidance"):
        assert type_registry.dimension_key_collisions([reserved]), reserved
    assert type_registry.dimension_key_collisions(["feasibility", "alignment", "security"]) == []


def _template_findings(desc, root):
    return [
        m
        for m in validate_types.typed_prompt_messages(desc, root)
        if m.startswith("pipeline.prompts.template:")
    ]


def test_gate1_requires_the_template_when_the_type_creates_or_splits(tmp_path):
    """PR-5b: launch-vars renders pipeline.prompts.template as TEMPLATE_PATH into every create
    and split launch. The schema leaves the key optional (design Q1); gate 1 requires it exactly
    when pipeline.stages includes create or split (or is absent — the default stage list does)."""
    (tmp_path / "rules.md").write_text("rules\n", encoding="utf-8")
    (tmp_path / "template.md").write_text("# T\n", encoding="utf-8")
    prompts = {"review_rules": "rules.md"}

    def desc(stages=None, template=None):
        data = {"pipeline.prompts": {**prompts, **({"template": template} if template else {})}}
        if stages is not None:
            data["pipeline.stages"] = stages
        return _FakeDesc("x", data)

    creating = _template_findings(desc(["create", "review"]), tmp_path)
    assert creating == [
        "pipeline.prompts.template: required when pipeline.stages includes create (launch-vars "
        "would render TEMPLATE_PATH= empty into every create and split launch)"
    ]
    assert "includes split" in _template_findings(desc(["review", "split"]), tmp_path)[0]
    assert "includes create / split" in _template_findings(desc(None), tmp_path)[0]
    assert _template_findings(desc(["review", "submit"]), tmp_path) == []
    assert _template_findings(desc(["create", "split"], "template.md"), tmp_path) == []


def test_gate1_tier3_tokens_and_no_skill_tree_reference(tmp_path):
    """The Tier-3 split prompt carries every launcher token of TIER3_REQUIRED_TOKENS; no typed
    file under types/ names the generic skill tree."""
    typed = tmp_path / "types" / "x" / "prompts"
    typed.mkdir(parents=True)
    (typed / "split-rules.md").write_text(
        "Split with {TEMPLATE_PATH}, {NEXT_ID_FLAGS} and {TASKS_DIR}.\n", encoding="utf-8"
    )
    (typed / "review-rules.md").write_text(
        "Read .claude/skills/rfe-review/SKILL.md first.\n", encoding="utf-8"
    )
    (typed / "template.md").write_text("# T\n", encoding="utf-8")
    desc = _FakeDesc(
        "x",
        {
            "pipeline.stages": ["split"],
            "pipeline.prompts": {
                "split_rules": "types/x/prompts/split-rules.md",
                "review_rules": "types/x/prompts/review-rules.md",
                "template": "types/x/prompts/template.md",
            },
        },
        path=tmp_path / "types" / "x" / "type.yaml",
    )
    msgs = validate_types.typed_prompt_messages(desc, tmp_path)
    lacking = {re.search(r"\{[A-Z_]+\}", m).group(0) for m in msgs if "lacks the launcher" in m}
    assert lacking == set(validate_types.TIER3_REQUIRED_TOKENS["split_rules"]) - {
        "{TEMPLATE_PATH}",
        "{NEXT_ID_FLAGS}",
        "{TASKS_DIR}",
    }
    assert [m for m in msgs if "names a skill directory" in m] == [
        "pipeline.prompts.review_rules: types/x/prompts/review-rules.md names a skill directory "
        "(.claude/skills/...); typed files must not point back into the generic skill tree"
    ]
    assert _template_findings(desc, tmp_path) == []


# ── eval fragment gate (design §4.5, PR-4) ────────────────────────────────────────


class TestEvalFragmentGate:
    def test_shipped_fragments_pass(self):
        assert _validate(TYPES_ROOT).ok

    def test_missing_fragment_is_a_finding(self, types_copy):
        (types_copy / "rfe" / "eval" / "fragment.yaml").unlink()
        _assert_finding(_validate(types_copy), "eval fragment missing", "rfe")

    def test_fragment_schema_violation_is_a_finding(self, types_copy):
        path = types_copy / "initiative" / "eval" / "fragment.yaml"
        data = _read_yaml(path)
        data["not_a_slot"] = "x"
        _write_yaml(path, data)
        (hit,) = _assert_finding(_validate(types_copy), "eval fragment", MEMBER)
        assert "schema:" in hit.message and "not_a_slot" in hit.message

    def test_fragment_that_cannot_render_is_a_finding(self, types_copy):
        _mutate(
            types_copy,
            "rfe",
            lambda d: d["eval"]["thresholds"].__setitem__("bogus_judge", {"min_mean": 1.0}),
        )
        (hit,) = _assert_finding(_validate(types_copy), "eval config cannot be generated", "rfe")
        assert "bogus_judge" in hit.message

    def test_quality_threshold_must_match_the_type_name(self, tmp_path):
        extra = _third_type(tmp_path / "extra")
        _mutate(
            extra,
            "docs",
            lambda d: d["eval"]["thresholds"].__setitem__(
                "rfe_quality", d["eval"]["thresholds"].pop("docs_quality")
            ),
        )
        report = _validate(TYPES_ROOT, extra_roots=[extra])
        (hit,) = _assert_finding(report, "eval config cannot be generated", "docs")
        assert "rfe_quality" in hit.message

    def test_in_sync_check_is_off_for_the_python_api_and_for_copies(self, types_copy):
        # A copied root renders a different header (its fragment path), so the in-sync check
        # applies only to descriptors under repo_root — and only when asked.
        assert _validate(types_copy).ok
        assert _validate(types_copy, eval_sync=True).ok
        assert _cli("--root", str(types_copy)).returncode == 0

    def test_in_sync_check_over_a_fake_repo_root(self, tmp_path):
        repo = tmp_path / "repo"
        (repo / "eval" / "config").mkdir(parents=True)
        shutil.copy(REPO_ROOT / "eval" / "config" / "skeleton.yaml", repo / "eval" / "config")
        root = _copy_types(repo / "types")
        stale = _validate(root, repo_root=repo, eval_sync=True)
        assert len(_find(stale, "is out of date")) == 2
        assert not _find(_validate(root, repo_root=repo), "is out of date")
        assert generate_eval_config.main(["--root", str(root), "--repo-root", str(repo)]) == 0
        assert (repo / "eval.yaml").is_file() and (repo / "eval-initiative.yaml").is_file()
        assert not _find(_validate(root, repo_root=repo, eval_sync=True), "is out of date")

    def test_cli_defaults_to_in_sync_and_accepts_no_eval_sync(self):
        assert _cli().returncode == 0
        assert _cli("--no-eval-sync").returncode == 0
        assert "--no-eval-sync" in _cli("--help").stdout


class TestClassificationGate:
    """Design §6, AISDLC-189: the classification block is optional, shaped by the schema and
    kept usable by gate 1 (a model decides between the registered types from its phrases)."""

    def test_shipped_descriptors_declare_the_block(self):
        # The block's prose lives on the family file; the member's own file appends signals
        # only, and the merged descriptor (what the digest and cross rule 7 read) has both.
        for name in ("rfe", FAMILY):
            block = _read_yaml(TYPES_ROOT / name / "type.yaml")["classification"]
            assert block["summary"].strip() and block["driver"].strip(), name
            assert len(block["signals"]) >= 4 and len(block["counter_signals"]) >= 3, name
            assert 1 <= len(block["examples"]) <= 5, name
        own = _read_yaml(TYPES_ROOT / MEMBER / "type.yaml")["classification"]
        assert list(own) == ["signals"] and len(own["signals"]) >= 2
        merged = type_registry.load(root=TYPES_ROOT, extra_roots=[], env={}).get(MEMBER)
        family_signals = _read_yaml(TYPES_ROOT / FAMILY / "type.yaml")["classification"]["signals"]
        assert merged.get("classification.signals") == family_signals + own["signals"]
        assert merged.get("classification.summary").strip()

    def test_the_block_is_optional_when_no_type_declares_it(self, types_copy):
        for name in SHIPPED_DIRS:  # the member's own signals block too
            _mutate(types_copy, name, lambda d: d.pop("classification"))
        report = _validate(types_copy)
        assert not [m for m in _messages(report) if "classification" in m], report.lines()

    def test_the_paper_epic_fixture_omits_it(self):
        assert "classification" not in _read_yaml(EPIC_FIXTURE)

    def test_one_type_without_the_block_is_a_cross_finding(self, types_copy):
        for name in (FAMILY, MEMBER):  # the member appends own signals: drop both blocks
            _mutate(types_copy, name, lambda d: d.pop("classification"))
        _assert_finding(
            _validate(types_copy),
            "type 'initiative-rhaistrat' lists the create stage but declares no classification "
            "block "
            "while rfe do",
            "*",
        )

    def test_schema_requires_signals_and_examples_and_refuses_unknown_keys(self, types_copy):
        _mutate(types_copy, "rfe", lambda d: d["classification"].pop("signals"))
        _assert_finding(_validate(types_copy), "'signals' is a required property", "rfe")

        def drop_examples(d):
            d["classification"]["signals"] = ["a cue"]
            d["classification"].pop("examples")

        _mutate(types_copy, "rfe", drop_examples)
        _assert_finding(_validate(types_copy), "'examples' is a required property", "rfe")

        def unknown_key(d):
            d["classification"]["examples"] = ["an idea"]
            d["classification"]["labels"] = ["RFE"]

        _mutate(types_copy, "rfe", unknown_key)
        _assert_finding(
            _validate(types_copy),
            "Additional properties are not allowed ('labels' was unexpected)",
            "rfe",
        )

    def test_blank_and_repeated_phrases_are_findings(self, types_copy):
        def mutate(d):
            block = d["classification"]
            block["signals"].append("  " + block["signals"][0].upper() + " ")
            block["signals"].append(block["signals"][0])
            block["examples"].append("   ")

        _mutate(types_copy, "rfe", mutate)
        report = _validate(types_copy)
        _assert_finding(report, "classification.examples has a blank or non-string entry", "rfe")
        assert len(_find(report, "classification.signals repeats", "rfe")) == 1  # once per phrase

    def test_a_phrase_on_both_sides_is_a_finding(self, types_copy):
        _mutate(
            types_copy,
            FAMILY,
            lambda d: d["classification"]["counter_signals"].append(
                d["classification"]["signals"][1]
            ),
        )
        _assert_finding(
            _validate(types_copy), "which is also under classification.signals", "initiative"
        )

    def test_a_signal_shared_by_two_types_is_a_cross_finding(self, types_copy):
        shared = _read_yaml(types_copy / "rfe" / "type.yaml")["classification"]["signals"][0]
        _mutate(
            types_copy,
            MEMBER,  # cross rule 7 reads a member's OWN signals (the family is checked apart)
            lambda d: d["classification"]["signals"].append("  " + shared.upper()),
        )
        _assert_finding(
            _validate(types_copy),
            f"duplicate classification signal {shared.casefold()!r} shared by types: "
            "initiative-rhaistrat, rfe",
            "*",
        )

    def test_a_phrase_repeated_across_any_two_lists_is_a_finding(self, types_copy):
        """Review on #280: the docs promise no repeat anywhere in the block, not only between
        signals and counter_signals."""

        def mutate(d):
            block = d["classification"]
            block["examples"].append(" " + block["signals"][2].upper())
            block["examples"].append(block["counter_signals"][0])

        _mutate(types_copy, "rfe", mutate)
        report = _validate(types_copy)
        hits = _assert_finding(report, "which is also under classification.signals", "rfe")
        assert "no phrase repeats anywhere in the block" in hits[0].message
        _assert_finding(report, "which is also under classification.counter_signals", "rfe")

    @pytest.mark.parametrize("without_jsonschema", [False, True])
    def test_malformed_containers_are_findings_not_tracebacks(
        self, types_copy, monkeypatch, without_jsonschema
    ):
        """Review on #280: a scalar `signals` or `pipeline.stages` reached cross rule 7 as an
        iterable and raised; now the per-type rule names it and every cross rule still runs."""

        def mutate(d):
            d["classification"]["signals"] = 7
            d["pipeline"]["stages"] = "create"

        _mutate(types_copy, MEMBER, mutate)  # the member's own signals and a restated stages
        if without_jsonschema:
            monkeypatch.setitem(sys.modules, "jsonschema", None)
        report = _validate(types_copy, allow_missing_jsonschema=without_jsonschema)
        _assert_finding(report, "classification.signals must be a list of phrases", MEMBER)
        assert not [m for m in _messages(report) if "TypeError" in m], report.lines()
        assert not [m for m in _messages(report) if "could not be checked" in m], report.lines()

    def test_the_fallback_repeats_the_schema_shape(self, types_copy, monkeypatch):
        """Gate 3 without jsonschema still refuses a missing required field, an empty signals
        list, more than five examples and an unknown key."""

        def mutate(d):
            block = d["classification"]
            block.pop("summary")
            block["signals"] = []
            block["examples"] = [f"idea {i}" for i in range(6)]
            block["labels"] = ["RFE"]

        _mutate(types_copy, "rfe", mutate)
        monkeypatch.setitem(sys.modules, "jsonschema", None)
        report = _validate(types_copy, only="rfe", allow_missing_jsonschema=True, eval_gate=False)
        for stem in (
            "classification.summary is required when the block is declared",
            "classification.signals must list at least one phrase",
            "classification.examples must list 1 to 5 ideas, got 6",
            "classification has unknown key(s) 'labels'",
        ):
            _assert_finding(report, stem, "rfe")

    @pytest.mark.parametrize("key", ["signals", "examples", "counter_signals"])
    def test_an_explicit_null_list_is_a_finding_without_jsonschema(
        self, types_copy, monkeypatch, key
    ):
        """An explicit null is not an absent key: the list message names it and nothing crashes."""
        _mutate(types_copy, "rfe", lambda d: d["classification"].__setitem__(key, None))
        monkeypatch.setitem(sys.modules, "jsonschema", None)
        report = _validate(types_copy, only="rfe", allow_missing_jsonschema=True, eval_gate=False)
        _assert_finding(report, f"classification.{key} must be a list of phrases", "rfe")
        assert not [m for m in _messages(report) if "TypeError" in m], report.lines()
        assert not _find(report, "is required when the block is declared", "rfe")

    def test_a_non_string_driver_is_a_finding_without_jsonschema(self, types_copy, monkeypatch):
        _mutate(types_copy, "rfe", lambda d: d["classification"].__setitem__("driver", 7))
        monkeypatch.setitem(sys.modules, "jsonschema", None)
        report = _validate(types_copy, only="rfe", allow_missing_jsonschema=True, eval_gate=False)
        _assert_finding(report, "classification.driver must be a non-empty string", "rfe")

    def test_verify_of_a_classified_type_keeps_the_missing_block_finding(self, types_copy):
        """Review on #280: the registry-wide finding is owned by the classified types too, so
        --verify --type rfe does not pass while initiative lacks a block."""
        for name in (FAMILY, MEMBER):
            _mutate(types_copy, name, lambda d: d.pop("classification"))
        report = _validate(types_copy, only="rfe", eval_gate=False)
        [hit] = _assert_finding(report, "declares no classification block", "*")
        assert hit.types == frozenset({MEMBER, "rfe"})

    def test_verify_names_the_rule_without_jsonschema(self, types_copy, monkeypatch):
        """Gate 3 in the sandbox: the structural rule still decides when the JSON-Schema shape
        check is skipped."""
        _mutate(
            types_copy,
            "rfe",
            lambda d: d["classification"]["counter_signals"].append(
                d["classification"]["signals"][0]
            ),
        )
        monkeypatch.setitem(sys.modules, "jsonschema", None)
        report = _validate(types_copy, only="rfe", allow_missing_jsonschema=True, eval_gate=False)
        _assert_finding(report, "which is also under classification.signals", "rfe")
