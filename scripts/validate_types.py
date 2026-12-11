#!/usr/bin/env python3
"""Validate work-item type descriptors (types/<type>/type.yaml) — design §3.3 gates.

The descriptors are the (future) single source of truth for every per-type
registry in scripts/. This validator is the contract enforcer described in
design-proposals/work-item-types-unified.md §3.3:

  Gate 1 — lint-time, always on:
    * JSON Schema (types/_schema/type.schema.json, Draft 2020-12)
    * every repo-relative file reference exists: pipeline.prompts.*,
      (and, PR-5b, the typed files under types/<t>/ carry the Tier-3 launcher tokens
      and never name a skill directory — typed_prompt_messages)
      pipeline.dimensions[].prompt, eval.config, eval.dataset
      (pipeline.rubric.export is an OUTPUT the bootstrap writes — not required;
      pipeline.rubric.path lives in the assess checkout — gate 2, Q24)
    * at least one descriptor is discovered (an empty root is a finding, never a
      vacuous pass — make lint / lint.yml depend on this script)
    * kind is work-item for every REGISTERED descriptor: the v1 engine runs that
      kind only; strategy / decomposition are recorded for the sibling pipelines
      and validate schema-only as fixtures (design §3.2)
    * schema.review.score_fields is non-empty
    * identity.local_id_pattern is an anchored, compilable regex
    * conventions.labels.alignment only when an alignment dimension is declared
    * classification (optional, design §6): a non-empty summary, non-blank phrases, no
      phrase repeated in the block or listed on both of its sides
    * pipeline.rubric.ref is a 7-40 char lowercase hex commit SHA — the commit
      bootstrap.sh checks out and verifies when ASSESS_RFE_REF is
      unset (Q9; the shipped descriptors pin the full 40-hex form); for the D3
      embedded rubric (pipeline.rubric.repo: self) pipeline.rubric.rubric_version
      is a 7-64 char lowercase hex content hash instead
    * no executable code under any descriptor root: *.py / *.sh / *.bash / *.zsh
      or a shebang file (types/ is data only — design §3.5.1, PR1-21)
    * the review error stub verify_phase.py:105-127 writes after a failed
      agent wave validates against artifact_utils.SCHEMAS["<type>-review"]
      (the wait-for-wave deadlock guard: a stub the schema rejects is a
      barrier that never clears)
    * the eval fragment types/<type>/eval/fragment.yaml exists, validates
      against types/_schema/eval-fragment.schema.json and renders with
      eval/config/skeleton.yaml (scripts/generate_eval_config.py: every slot
      resolved, every key used, valid YAML, checks compile, thresholds name
      judges); from the CLI the committed eval.config must also equal a fresh
      render (design §4.5 regenerate-and-diff gate; --no-eval-sync skips it,
      the Python API defaults to eval_sync=False). A descriptor without an
      eval block (the block is optional: a demo type omits it) has no eval gate
    * cross-type invariants, evaluated on EFFECTIVE bindings (§3.2.1(b)):
      unique (tracker, project, issue_type); unique local_prefix,
      local_id_pattern, id_field; unique non-empty poll/state/report prefixes
      and snapshot.results_subdir (the type's subtree of the shared results
      repository; empty grandfathered for type rfe only; never `latest`,
      `test-data` or `test-run` — names the readers and the sparse clone treat
      specially); snapshot.prefix non-empty and
      pairwise prefix-collision-free (snapshot_fetch.py:142-149 globs
      f"{prefix}*.yaml"); no local_prefix stem equal to any effective project key;
      no type's effective local_prefix mints an id (f"{prefix}1") that another
      type's effective local_id_pattern full-matches (PR-3 D13 — detect() tries
      every type's pattern first, so such an id would be routed to the other type);
      every descriptor with an external pipeline.rubric.repo names ONE repository
      (compared as the canonical owner/repo, whatever the spelling) and pins the
      same pipeline.rubric.ref — the bootstrap vendors ONE rubric tree, fetched
      from the descriptor's repo at that ref, so a second repository or a second
      pin cannot be honoured
    * a binding the registry refuses to compute (a malformed identity block, an
      invalid or D13-inconsistent RFE_CREATOR_BINDING_* override) is a finding
      for that type, never a traceback
    * classification: no signal phrase shared by two types; once one registered type
      declares the block, every type listing the create stage does (§6)
    * type families (design §3.2.2): a descriptor with abstract: true is a family —
      validated against the relaxed shape (relaxed_schema: every required lifted, unknown
      keys and the grammars still enforced), its own typed files must exist, it is never
      bound, counted or run, and it declares no member-own key; a member (extends: <family>)
      is validated as the family's data merged under its own, against the full schema, and
      declares its own tracker discriminator and key prefixes (jira: project and
      key_prefixes; github: repo and alias_prefix), local ids (local_prefix,
      local_id_pattern, id_field), artifact directories and eval.config, names
      snapshot.results_subdir after itself and shares no effective project with another
      member of its family; every
      artifact directory has one owner across types; cross rule 7 reads a member's own
      signals with the families as participants; a family with no member, --verify --type
      <family> for a family with none or several members, and an RFE_CREATOR_BINDING_<FAMILY>_*
      variable are findings; extends naming an unknown type,
      a concrete type, a family in another drop-in root or itself, a family carrying
      extends, and abstract with any value but true fail at load ("cannot load type
      registry: ..."). The OK line appends "; k family(ies) checked: ..." only when a
      family exists; --json gains "families" then
  Gate 2 — --with-deps, post-bootstrap, opt-in (Q8):
    * pipeline.rubric.path exists under --assess-dir (under the repo root when
      pipeline.rubric.repo is self — the rubric is embedded, not vendored)
    * <assess-dir>/agents/<pipeline.scorer_agent>.md exists
  Gate 3 — --verify --type T, pipeline SETUP fail-fast:
    * gate 1 for that one type, one-line diagnosis, non-zero exit.
      Wired into the pipeline's SETUP phase (pipeline_state.cmd_run_phase runs it
      before SETUP's bootstrap, after the FETCH wave; exit 1 stops the batch, exit 2 is
      a warning) -- AISDLC-194.
    * decides without jsonschema: the sandbox the pipeline runs in has PyYAML but not
      the dev dependency, so --verify skips only the JSON-Schema shape check (one
      WARN line, named in the verdict) and still applies every structural rule above
      -- the rubric pin, the file references, the prefixes are what the gate exists
      for -- plus three shape rules the structural rules rely on (schema_version is 1,
      the identity strings are present and non-empty, and every value that ends up in a
      path, a glob or an id matches the schema's regex: PATH_VALUE_PATTERNS -- type, the
      identity prefix and id field, the pipeline and snapshot prefixes, scorer_agent,
      results_subdir -- so snapshot.prefix '*' cannot reach a glob; and the containment
      grammars of _path_bound_values -- the dirs, the prompt, rubric, eval, dimension and
      context-source paths, the dimension names -- so a path cannot be absolute or escape
      the repo root). Each rule runs on its own there, so one that trips over a malformed
      shape is one finding and the rest still decide.
      Not covered without jsonschema: unknown keys, enum values other than kind's, required
      keys other than the identity strings, other values than the ones above (the label and
      template grammars among them), nested shapes no structural rule reads. The full lint
      (no --verify) keeps requiring it.
    * leaves out the eval gate -- eval.config and eval.dataset existence, the fragment,
      the skeleton and the regenerate-and-diff: the pipeline reads none of the eval tree,
      and the tree is not where the pipeline runs (a staged eval workspace carries
      scripts/, types/ and the skills, not eval.yaml or eval/; the 2026-10-28 fullsend eval
      run failed SETUP on exactly those three findings, which the claude-code runner never
      saw only because its scripts/ symlink resolved REPO_ROOT to the full checkout). The
      full lint keeps the eval gate (eval_gate=True, the Python API default).
    * a member of a type family is verified like any type on its merged descriptor; its
      family's findings concern it and are kept. --verify --type <family> verifies the sole
      member of a single-member family (the alias, design §3.2.2) and is refused, naming the
      members, for a family with none or several: a family is never run.

Usage:
    python3 scripts/validate_types.py [--root DIR] [--extra-roots A:B]
                                      [--with-deps [--assess-dir .context/assess-rfe]]
                                      [--verify --type T] [--json]

Exit codes:
    0  every descriptor passed — prints "OK: <n> type(s) valid: rfe, initiative-rhaistrat;
       1 family(ies) checked: initiative" (the families, when any, after the members)
    1  findings — one "ERROR <type-or-*>: <message>" line per finding
       ("*" marks a cross-type or registry-level finding)
    2  usage error, or jsonschema not installed (full lint only: --verify decides
       without it and says so, see gate 3)

--json emits {"ok": bool, "types": [...], "errors": [{"type": ..., "message": ...}]}.

PR-1 status: inert. Nothing in the pipeline or the skills invokes this script;
`make lint` / lint.yml are the intended callers. The registry it reads
(scripts/type_registry.py) is stdlib+pyyaml and import-clean; the jsonschema
dependency is confined to this script and its tests (Q5) and imported lazily
so the registry itself never needs it.
"""

import argparse
import copy
import json
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
# Repo-relative descriptor references resolve against the checkout that
# contains this script, never against cwd (design §3.5.1).
REPO_ROOT = SCRIPT_DIR.parent

sys.path.insert(0, str(SCRIPT_DIR))
import generate_eval_config  # noqa: E402
import type_registry  # noqa: E402

SCHEMA_RELPATH = Path("_schema") / "type.schema.json"
FRAGMENT_SCHEMA_RELPATH = "_schema/eval-fragment.schema.json"
DEFAULT_ASSESS_DIR = Path(".context") / "assess-rfe"

# Q9: lint that the ref is a plausible commit SHA; scripts/bootstrap.sh
# checks it out and verifies the checkout (ASSESS_RFE_REF overrides). Matched with
# fullmatch so a trailing newline (which `$` alone tolerates) is rejected.
RUBRIC_REF_RE = re.compile(r"^[0-9a-f]{7,40}$")
# The owning org: the telemetry bundler's exact grammar (a value outside it is written to
# usage.json as null). fullmatch, so a trailing newline the schema's re.search lets through fails.
ORG_RE = re.compile(r"^[a-z][a-z0-9-]{0,63}$")
# Cross rule 6 keys descriptors by repository identity, not by the spelling the schema
# accepts: `owner/repo`, `https://github.com/owner/repo[.git][/]`, and for robustness the
# `git@github.com:owner/repo.git` / `ssh://git@github.com/...` forms.
# URL userinfo (`user:token@`) after an optional scheme, or the `git@` of an scp-style
# address: never part of the identity, and never to be echoed (a token in a finding
# would land in CI logs).
_URL_USERINFO_RE = re.compile(r"^([a-z][a-z0-9+.-]*://)?[^/@]*@", re.I)
_GITHUB_PREFIX_RE = re.compile(r"^(?:[a-z][a-z0-9+.-]*://)?(?:www\.)?github\.com[:/]+", re.I)
# For redacting an instance value a schema message quotes.
_EMBEDDED_USERINFO_RE = re.compile(r"(://)[^/@\s'\"]*@")


def canonical_rubric_repo(repo):
    """The identity key of pipeline.rubric.repo for cross rule 6: the lowercased
    ``owner/repo`` for any GitHub spelling (slug, https URL, git@ / ssh URL, with or
    without ``.git`` or a trailing slash); any other URL lowercased with the same
    suffixes stripped. URL userinfo is dropped for every form, so a credential never
    becomes part of a key or a finding. None for a non-string or ``self`` (the D3
    embedded rubric)."""
    if not isinstance(repo, str) or repo == "self":
        return None
    value = repo.strip().rstrip("/")
    if value.lower().endswith(".git"):
        value = value[:-4].rstrip("/")
    value = _URL_USERINFO_RE.sub(lambda m: m.group(1) or "", value)
    m = _GITHUB_PREFIX_RE.match(value)
    if m:
        value = value[m.end() :]
    return value.strip("/").lower() or None


def _redact_userinfo(text):
    """``https://alice:token@host/x`` → ``https://***@host/x`` inside a message."""
    return _EMBEDDED_USERINFO_RE.sub(r"\1***@", text)


# D3 (design §11): an embedded rubric (`repo: self`) is pinned by a content hash
# instead of a commit — sha256 hex is 64 chars, a truncated prefix is accepted.
RUBRIC_VERSION_RE = re.compile(r"^[0-9a-f]{7,64}$")

# Design §3.2: the only pipeline kind the v1 engine has a phase table for. The
# schema enum also admits the two sibling kinds so their descriptors (the epic
# fixture) validate, but a REGISTERED descriptor must be runnable.
V1_ENGINE_KIND = "work-item"
RESERVED_SIBLING_KINDS = ("strategy", "decomposition")

# Design §3.5.1 / PR1-21: descriptor roots hold data only. Anything with one of
# these suffixes, or starting with a shebang, is executable code and a finding.
CODE_SUFFIXES = (".py", ".sh", ".bash", ".zsh")

# The only type allowed to keep empty poll/state/report prefixes: its files
# pre-date the per-type prefixing (tmp/speedrun-all-ids.txt, run-report.*),
# see pipeline_state.py:107, check_autofix_complete.py:18, generate_run_report.py:30.
GRANDFATHERED_EMPTY_PREFIX_TYPE = "rfe"

# Names no type may claim as its snapshot.results_subdir: the readers and the sparse
# clone treat them specially, so a subtree so named would be followed, skipped or left
# out instead of read. `latest` is the symlink every subtree carries
# (snapshot_fetch.load_snapshot_from_dir and bootstrap_snapshot.py follow it and skip
# the name), `test-data` is what clone_results_repo.py excludes (`!/test-data/**`) and
# the same readers skip, `test-run` the hand-made fixture directory the timestamp
# filter is documented to leave out (docs/snapshot-incremental-fetch.md "Results
# repository layout").
RESERVED_RESULTS_SUBDIRS = frozenset({"latest", "test-data", "test-run"})

# Mirror of verify_phase.py:105-127 — the constant part of the error stub the
# post-barrier verifier writes with `frontmatter.py set` when an agent produced
# no output. Only the id field, the phase name and the score keys vary.
ERROR_STUB_PHASE = "assess"
ERROR_STUB_CONSTANTS = {
    "score": 0,
    "pass": False,
    "recommendation": "revise",
    "feasibility": "feasible",
    "auto_revised": False,
    "needs_attention": True,
}


class MissingDependencyError(RuntimeError):
    """jsonschema is not importable (dev dependency, see requirements-dev.txt)."""


# What --verify says when it decides without jsonschema (gate 3; the pipeline's sandbox has no
# dev dependencies): the WARN line on stderr, and the short form inside the verdict line.
SHAPE_CHECK_SKIPPED = (
    "JSON-Schema shape check skipped: jsonschema is not installed; the verdict rests on the "
    "structural rules (pip install -r requirements-dev.txt restores the shape check)"
)
SHAPE_CHECK_SKIPPED_SHORT = "JSON-Schema shape check skipped: jsonschema not installed"
# The descriptor shape the schema pins as a const; checked structurally when the shape check
# cannot run (types/_schema/type.schema.json "schema_version").
SUPPORTED_SCHEMA_VERSION = 1
# The identity strings the cross-type rules hash; checked structurally without the shape
# check so a malformed or missing one is a diagnosis, not a TypeError in _duplicates or a
# silent pass. The first two are required of every type, the Jira pair when the tracker is
# jira (the schema requires both for a Jira binding).
IDENTITY_STRING_FIELDS = ("identity.local_prefix", "identity.id_field")
JIRA_IDENTITY_STRING_FIELDS = ("identity.jira.project", "identity.jira.issue_type")
# The descriptor values that end up in file names and globs (the snapshot glob
# ``{prefix}*.yaml``, tmp/ state files, report names, results subtrees), each with the
# schema's own regex, copied verbatim from types/_schema/type.schema.json. Checked without
# the shape check so a value such as snapshot.prefix '*' cannot reach a glob; a test pins
# every entry to the schema so the two cannot drift.
PATH_VALUE_PATTERNS = {
    "type": r"^[a-z][a-z0-9-]*$",
    "identity.local_prefix": r"^[A-Z][A-Z0-9]*-$",
    "identity.id_field": r"^[a-z][a-z0-9_]*$",
    "pipeline.poll_prefix": r"^([a-z][a-z0-9-]*-)?$",
    "pipeline.state_prefix": r"^([a-z][a-z0-9-]*-)?$",
    "pipeline.scorer_agent": r"^[a-z][a-z0-9-]*$",
    "snapshot.prefix": r"^[a-z][a-z0-9-]*-$",
    "snapshot.report_prefix": r"^([a-z][a-z0-9-]*-)?$",
    "snapshot.results_subdir": r"^([a-z][a-z0-9-]*)?$",
}
# The schema's containment grammars (``$defs.repo_path``, ``$defs.artifact_dir``,
# ``$defs.dimension.properties.name``, ``context_sources[].args[]``), copied verbatim like
# PATH_VALUE_PATTERNS and pinned to the schema by the same kind of test. They bind the values
# that become a path, a glob, an id or a command word (a file read from the repo root, an
# artifacts/ subdirectory, a dimension's poll phase and output file name, a SETUP argument);
# _path_bound_values lists every descriptor value each one binds.
REPO_PATH_PATTERN = r"^(?!/)(?!\.\.(/|$))(?!.*/\.\.(/|$))\S+$"
ARTIFACT_DIR_PATTERN = r"^artifacts/[A-Za-z0-9_.-]+$"
DIMENSION_NAME_PATTERN = r"^[a-z][a-z0-9_-]*$"
# One plain word per context-source arg: SETUP runs the joined command through format_map,
# so a brace would raise there, and the shell would split whitespace or expand metacharacters.
CONTEXT_ARG_PATTERN = r"^(?!.*\.\.)[A-Za-z0-9._:/@=+-]+$"


@dataclass
class Finding:
    """One validation failure.

    type    descriptor name the finding is reported under, or "*" for
            cross-type / registry-level findings
    types   every descriptor involved (used by --verify to keep only the
            findings that concern the verified type; empty = concerns all)
    """

    type: str
    message: str
    gate: int = 1
    types: frozenset = field(default_factory=frozenset)


@dataclass
class Report:
    types: list
    findings: list
    warnings: list = field(default_factory=list)  # checks skipped, never findings
    families: list = field(default_factory=list)  # type families checked (design §3.2.2)

    @property
    def ok(self):
        return not self.findings

    def lines(self):
        return [f"ERROR {f.type}: {f.message}" for f in self.findings]

    def to_dict(self):
        data = {
            "ok": self.ok,
            "types": list(self.types),
            "errors": [{"type": f.type, "message": f.message} for f in self.findings],
        }
        if self.warnings:  # additive: the pinned shape is unchanged when nothing was skipped
            data["warnings"] = list(self.warnings)
        if self.families:  # additive likewise: absent until a type family is registered
            data["families"] = list(self.families)
        return data


# ─── Helpers ───────────────────────────────────────────────────────────────────


def has_eval(desc):
    """Whether the descriptor binds an eval harness (``eval`` is optional: a demo type omits it)."""
    data = getattr(desc, "data", None)
    return isinstance(data, dict) and "eval" in data


def _opt(desc, dotted, default=None):
    """Descriptor.get() that never raises: absent keys read as `default`."""
    try:
        return desc.get(dotted, default)
    except (KeyError, TypeError, AttributeError):
        return default


_ABSENT = object()  # sentinel: a key that is not in the descriptor at all


def _fmt_types(names):
    return ", ".join(sorted(names))


def _load_jsonschema():
    try:
        import jsonschema
    except ImportError as exc:
        raise MissingDependencyError(
            "jsonschema is required by scripts/validate_types.py (JSON-Schema gate) but is "
            "not installed — run: pip install -r requirements-dev.txt"
        ) from exc
    return jsonschema


def find_schema_file(root=None, relpath=SCHEMA_RELPATH):
    """Locate a schema file: <root>/_schema first, then the shipped types/_schema."""
    candidates = []
    if root is not None:
        candidates.append(Path(root) / relpath)
    candidates.append(Path(type_registry.DEFAULT_ROOT) / relpath)
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def load_schema(root=None, relpath=SCHEMA_RELPATH):
    """Return (schema_dict, path) or (None, None) when no schema file exists."""
    path = find_schema_file(root, relpath)
    if path is None:
        return None, None
    with open(path, encoding="utf-8") as fh:
        return json.load(fh), path


# JSON-Schema keywords whose value is a mapping of NAMED sub-schemas (property name -> schema):
# ``relaxed_schema`` recurses into their values and never treats their keys as keywords.
SCHEMA_MAP_KEYS = ("properties", "patternProperties", "$defs", "definitions", "dependentSchemas")


def relaxed_schema(schema):
    """The type-family shape (design §3.2.2), derived from the full schema: every ``required``
    lifted except inside a ``not`` or an ``if`` subtree (those are predicates, not completion
    requirements — ``not: {required: [github]}`` in the identity branches and snapshot's
    ``if: {required: [mode]}``), ``oneOf`` read as ``anyOf`` (a family without a tracker matches
    both relaxed identity branches), every grammar, enum, const, ``additionalProperties``,
    ``minItems`` and ``minProperties`` kept; the root requires ``schema_version``, ``type`` and
    ``abstract``. Completion is enforced where it matters: a member's MERGED descriptor is
    validated against the full schema."""
    out = copy.deepcopy(schema)

    def walk(node, under_predicate):
        if isinstance(node, dict):
            if not under_predicate:
                node.pop("required", None)
            if "oneOf" in node:
                node["anyOf"] = node.pop("oneOf")
            for key, child in list(node.items()):
                if key in SCHEMA_MAP_KEYS and isinstance(child, dict):
                    # A map of NAMED sub-schemas: a property called ``required`` (field_spec,
                    # context_sources[]) is vocabulary, not the keyword — never popped.
                    for sub in child.values():
                        walk(sub, under_predicate)
                else:
                    walk(child, under_predicate or key in ("not", "if"))
        elif isinstance(node, list):
            for child in node:
                walk(child, under_predicate)

    walk(out, False)
    out["required"] = ["schema_version", "type", type_registry.FAMILY_MARKER]
    return out


def _load_artifact_utils():
    """artifact_utils is an rfe-creator module; the validator still runs without it
    (e.g. once lifted into creator-core), skipping only the error-stub check."""
    try:
        import artifact_utils
    except ImportError:
        return None
    return artifact_utils


# ─── Gate 1: per-descriptor checks ─────────────────────────────────────────────


def schema_messages(desc, schema):
    """JSON-Schema findings for one descriptor (Draft 2020-12)."""
    jsonschema = _load_jsonschema()
    validator = jsonschema.Draft202012Validator(schema)
    errors = sorted(validator.iter_errors(desc.data), key=lambda e: list(e.absolute_path))
    messages = []
    for err in errors:
        location = getattr(err, "json_path", None) or "$." + ".".join(
            str(p) for p in err.absolute_path
        )
        text = err.message
        if err.validator in ("oneOf", "anyOf") and err.context:
            # The stock message dumps the whole instance; the closest sub-error
            # (e.g. "'github' should not be valid under {...}") names the cause.
            best = jsonschema.exceptions.best_match(err.context)
            cause = best.message
            if len(cause) > 120:  # e.g. a `not` message, which embeds the instance
                rule = json.dumps(best.validator_value, default=str)[:80]
                cause = f"{best.validator} constraint at {best.json_path} ({rule})"
            text = f"violates {err.validator} (closest sub-error: {cause})"
        if len(text) > 300:
            text = text[:297] + "..."
        # A schema message quotes the instance; a URL with userinfo must not echo it.
        messages.append(f"schema: {location}: {_redact_userinfo(text)}")
    return messages


def path_messages(desc, repo_root, eval_gate=True):
    """Every reference gate 1 requires to exist (Q24). A typed file (``pipeline.prompts.*``,
    ``pipeline.dimensions[].prompt``) resolves through ``Descriptor.typed_path`` — the absolute
    resolution ``Descriptor.launch_path`` falls back to — so the existence check does not depend
    on the working directory, a drop-in root's own files are checked where they live and a
    missing one is never masked by a repository file of the same relative path; every other
    reference is repo-relative. ``eval_gate=False`` (gate 3) leaves out ``eval.config`` and
    ``eval.dataset``: the pipeline never reads them (see ``validate_all``)."""
    repo_root = Path(repo_root)
    messages = []

    def missing(dotted, rel, want_file, typed=False):
        if not isinstance(rel, str) or not rel:
            return  # shape problems belong to the JSON-Schema finding
        target = Path(desc.typed_path(rel)) if typed else repo_root / rel
        ok = target.is_file() if want_file else target.exists()
        if not ok:
            kind = "file" if want_file else "path"
            where = f"resolved to {target}" if typed else f"relative to {repo_root}"
            messages.append(f"{dotted}: {kind} not found: {rel} ({where})")

    prompts = _opt(desc, "pipeline.prompts") or {}
    if isinstance(prompts, dict):
        for key, rel in prompts.items():
            missing(f"pipeline.prompts.{key}", rel, want_file=True, typed=True)

    dimensions = _opt(desc, "pipeline.dimensions") or []
    if isinstance(dimensions, list):
        engine_phases = {"fetch", "create", "assess", "review", "revise", "split"}
        seen_names = set()
        for dim in dimensions:
            dname = dim.get("name") if isinstance(dim, dict) else None
            # Only strings take part: a malformed name (list, mapping, number) is the
            # JSON-Schema check's finding, and an unhashable one must not raise here.
            if not isinstance(dname, str):
                continue
            if dname in engine_phases:
                messages.append(f"pipeline.dimensions name {dname!r} collides with an engine phase")
            elif dname in seen_names:
                messages.append(f"pipeline.dimensions name {dname!r} is declared twice")
            seen_names.add(dname)
        # A name whose derived <NAME>_PATH is a fixed launch-block key (rules, template, ...),
        # or two names that normalise to one stem (a-b / a_b), would shadow a launch line
        # silently (type_registry.LAUNCH_KEYS is the shared list).
        for dname, why in type_registry.dimension_key_collisions(
            d.get("name") for d in dimensions if isinstance(d, dict)
        ):
            messages.append(f"pipeline.dimensions name {dname!r} {why}")
        for i, dim in enumerate(dimensions):
            if isinstance(dim, dict):
                missing(
                    f"pipeline.dimensions[{i}].prompt",
                    dim.get("prompt"),
                    want_file=True,
                    typed=True,
                )

    if eval_gate:
        missing("eval.config", _opt(desc, "eval.config"), want_file=True)
        missing("eval.dataset", _opt(desc, "eval.dataset"), want_file=False)
    return messages


# The launcher variables a Tier-3 typed file must carry instead of a literal (design §4.2:
# "drift-prone mechanical lines inside them ... are replaced by launcher-substituted variables"):
# the split prompt mints children, so its template path, id allocation, output dirs and the
# id/size fields are tokens rendered by `type_registry.py launch-vars`.
TIER3_REQUIRED_TOKENS = {
    "split_rules": (
        "{TEMPLATE_PATH}",
        "{NEXT_ID_FLAGS}",
        "{TASKS_DIR}",
        "{REVIEWS_DIR}",
        "{LOCAL_PREFIX}",
        "{ID_FIELD}",
        "{SIZE_SET}",
        "{TYPE}",
        "{PROMPT_PATH}",
        "{BOOTSTRAP}",
    ),
}
_SKILL_TREE_PREFIX = ".claude/skills/"
# The generic skill of a stage (design §4.4): one body per stage, rendered per type by its
# launch block. `pipeline.stages` is an OPEN list (schema) validated against this tree.
GENERIC_SKILL = ".claude/skills/rfe-{stage}/SKILL.md"


def stage_skill_messages(desc, repo_root):
    """Every ``pipeline.stages`` entry names a registered generic skill: ``.claude/skills/
    rfe-<stage>/SKILL.md`` exists under the plugin tree (PR-5c — the gate the schema's
    ``stages`` description promised). Repo-relative like every non-typed reference: a drop-in
    root ships judgement files (typed prompts, dimensions, a template), never a body, so a
    stage no generic body drives cannot run for any type."""
    stages = _opt(desc, "pipeline.stages")
    if not isinstance(stages, list):
        return []  # shape problems belong to the JSON-Schema finding
    repo_root = Path(repo_root)
    messages = []
    for i, stage in enumerate(stages):
        if not isinstance(stage, str) or not stage:
            continue
        rel = GENERIC_SKILL.format(stage=stage)
        if not (repo_root / rel).is_file():
            messages.append(
                f"pipeline.stages[{i}]: no generic skill for stage {stage!r}: {rel} not found "
                f"(relative to {repo_root})"
            )
    return messages


def typed_prompt_messages(desc, repo_root, require_template=True):
    """The required-line lint over the typed prompt files (PR-5b). A Tier-3 file carries the
    mechanical tokens of TIER3_REQUIRED_TOKENS (no shared skeleton protects it); no typed file
    under types/<t>/ names a skill directory — the skill tree is generic from PR-5, and a typed
    file that pointed back into it would pin the collapse's own moving parts. A type that
    creates or splits items must name pipeline.prompts.template: launch-vars renders it as
    TEMPLATE_PATH into every create and split launch, and the schema leaves the key optional
    (design Q1), so the stage list is what makes it required. Files resolve through
    ``Descriptor.typed_path`` (a drop-in root's own split prompt is the one linted).
    ``require_template=False`` (a type family) leaves the template rule to the members: a
    family's stage list may be completed by a member's template."""
    messages = []
    prompts = _opt(desc, "pipeline.prompts") or {}
    stages = _opt(desc, "pipeline.stages") or list(type_registry.DEFAULT_STAGES)
    if require_template and isinstance(stages, list) and isinstance(prompts, dict):
        needs_template = {"create", "split"} & {s for s in stages if isinstance(s, str)}
        if needs_template and not prompts.get("template"):
            messages.append(
                "pipeline.prompts.template: required when pipeline.stages includes "
                f"{' / '.join(sorted(needs_template))} (launch-vars would render TEMPLATE_PATH= "
                "empty into every create and split launch)"
            )
    dims = _opt(desc, "pipeline.dimensions") or []
    files = {}
    if isinstance(prompts, dict):
        files.update({f"pipeline.prompts.{k}": v for k, v in prompts.items() if isinstance(v, str)})
    if isinstance(dims, list):
        for i, dim in enumerate(dims):
            if isinstance(dim, dict) and isinstance(dim.get("prompt"), str):
                files[f"pipeline.dimensions[{i}].prompt"] = dim["prompt"]
    for dotted, rel in files.items():
        target = Path(desc.typed_path(rel))
        if not target.is_file():
            continue  # path_messages reports the absence
        text = target.read_text(encoding="utf-8")
        if rel.startswith("types/") and _SKILL_TREE_PREFIX in text:
            messages.append(
                f"{dotted}: {rel} names a skill directory ({_SKILL_TREE_PREFIX}...); typed "
                "files must not point back into the generic skill tree"
            )
        key = dotted.rsplit(".", 1)[-1]
        for token in TIER3_REQUIRED_TOKENS.get(key, ()):
            if token not in text:
                messages.append(
                    f"{dotted}: {rel} lacks the launcher token {token} (Tier-3 required line)"
                )
    return messages


def _rel(path, repo_root):
    try:
        return Path(path).resolve().relative_to(Path(repo_root).resolve()).as_posix()
    except ValueError:
        return str(path)


def eval_fragment_messages(desc, fragment_schema, skeleton_text, repo_root, eval_sync=False):
    """The eval single-sourcing gate (design §4.5).

    The fragment must exist, validate against the fragment schema and render with the
    skeleton; with ``eval_sync`` the committed ``eval.config`` must equal that render.
    """
    try:
        path = generate_eval_config.fragment_path(desc)
    except generate_eval_config.GenerateError as exc:
        return [f"eval fragment: {exc}"]
    rel = _rel(path, repo_root)
    if not path.is_file():
        return [f"eval fragment missing: {rel} (types/<type>/eval/fragment.yaml)"]
    try:
        fragment = generate_eval_config.load_fragment(desc)
    except generate_eval_config.GenerateError as exc:
        return [f"eval fragment: {exc}"]
    if fragment_schema is not None:
        jsonschema = _load_jsonschema()
        validator = jsonschema.Draft202012Validator(fragment_schema)
        errors = sorted(validator.iter_errors(fragment), key=lambda e: list(e.absolute_path))
        if errors:
            messages = []
            for err in errors:
                location = getattr(err, "json_path", None) or "$." + ".".join(
                    str(p) for p in err.absolute_path
                )
                text = err.message if len(err.message) <= 300 else err.message[:297] + "..."
                messages.append(
                    f"eval fragment {rel}: schema: {location}: {_redact_userinfo(text)}"
                )
            return messages
    if skeleton_text is None:
        return [f"eval config skeleton missing: {generate_eval_config.SKELETON_RELPATH}"]
    try:
        rendered = generate_eval_config.render(desc, fragment, skeleton_text, repo_root)
    except generate_eval_config.GenerateError as exc:
        return [f"eval config cannot be generated: {exc}"]
    # Only a descriptor shipped under repo_root has a committed config to compare with; a
    # fixture copy or a drop-in root renders a different header by construction.
    inside = Path(desc.path).resolve().is_relative_to(Path(repo_root).resolve())
    if eval_sync and inside:
        try:
            config = generate_eval_config.config_path(desc, repo_root)
        except generate_eval_config.GenerateError as exc:
            # A descriptor without eval.config: the schema gate already reports the missing
            # field; this gate says why the sync could not run instead of crashing the run.
            return [f"eval config cannot be compared: {exc}"]
        committed = config.read_text(encoding="utf-8") if config.is_file() else None
        if committed != rendered:
            return [
                f"eval config {_rel(config, repo_root)} is out of date with "
                f"{generate_eval_config.SKELETON_RELPATH} + {rel}: run "
                "python3 scripts/generate_eval_config.py and commit the result"
            ]
    return []


def score_fields_messages(desc):
    fields = _opt(desc, "schema.review.score_fields")
    if not isinstance(fields, list) or not fields:
        return ["schema.review.score_fields must be a non-empty list"]
    return []


def local_id_pattern_messages(desc):
    pattern = _opt(desc, "identity.local_id_pattern")
    if not isinstance(pattern, str):
        return []  # absence/type is a JSON-Schema finding
    messages = []
    if not (pattern.startswith("^") and pattern.endswith("$")):
        messages.append(
            f"identity.local_id_pattern {pattern!r} must be anchored with ^ and $ "
            "(it is the authoritative local-id grammar detect() full-matches against)"
        )
    try:
        re.compile(pattern)
    except re.error as exc:
        messages.append(f"identity.local_id_pattern {pattern!r} is not a valid regex: {exc}")
    return messages


def alignment_labels_messages(desc):
    """conventions.labels.alignment is reserved for types that declare an alignment
    dimension (design §3.2) — a label set nothing can ever apply is a stale copy."""
    if _opt(desc, "conventions.labels.alignment") is None:
        return []
    dimensions = _opt(desc, "pipeline.dimensions") or []
    if not isinstance(dimensions, list):
        return []  # the shape is the JSON-Schema finding (a scalar inherited from a family too)
    names = {d.get("name") for d in dimensions if isinstance(d, dict)}
    if "alignment" in names:
        return []
    return [
        "conventions.labels.alignment is declared but no pipeline.dimensions[] entry "
        "is named 'alignment'"
    ]


CLASSIFICATION_KEYS = ("summary", "driver", "signals", "counter_signals", "examples")
CLASSIFICATION_REQUIRED = ("summary", "signals", "examples")
CLASSIFICATION_MAX_EXAMPLES = 5


def _normalize_phrase(value):
    """A classification phrase compared loosely: whitespace collapsed, case folded."""
    return " ".join(value.split()).casefold()


def classification_messages(desc, require=True):
    """The classification block (design §6, AISDLC-189) is optional in the schema; when
    present its phrases must be usable by a model deciding between the registered types.
    The rule repeats the schema's shape so that gate 3 decides without jsonschema too: the
    known keys only, ``summary``, ``signals`` and ``examples`` present, ``signals`` non-empty,
    one to five ``examples``; then a non-empty summary, non-blank phrases, no phrase repeated
    anywhere in the block (case and spacing aside), with the signal/counter-signal pair named
    as such — a signal that is also a counter-signal says nothing. ``require=False`` (a type
    family) skips the presence rule: a family may carry the signals and leave the examples to
    its members; the merged member is held to the full rule."""
    block = _opt(desc, "classification")
    if block is None:
        return []
    if not isinstance(block, dict):
        return ["classification must be a mapping"]
    messages = []
    unknown = sorted(k for k in block if k not in CLASSIFICATION_KEYS)
    if unknown:
        messages.append(
            "classification has unknown key(s) "
            + ", ".join(repr(k) for k in unknown)
            + " (known: "
            + ", ".join(CLASSIFICATION_KEYS)
            + ")"
        )
    for key in CLASSIFICATION_REQUIRED if require else ():
        if key not in block:
            messages.append(f"classification.{key} is required when the block is declared")
    summary = block.get("summary")
    if "summary" in block and (not isinstance(summary, str) or not summary.strip()):
        messages.append("classification.summary must be a non-empty sentence")
    if "driver" in block and (not isinstance(block["driver"], str) or not block["driver"].strip()):
        messages.append("classification.driver must be a non-empty string")
    side_of = {}  # normalized phrase -> the first list it appeared in
    for key in ("signals", "counter_signals", "examples"):
        if key not in block:
            continue  # absent: signals/examples are reported as required above
        values = block[key]
        if not isinstance(values, list):
            messages.append(f"classification.{key} must be a list of phrases")
            continue
        if key == "signals" and not values:
            messages.append("classification.signals must list at least one phrase")
        if key == "examples" and not 1 <= len(values) <= CLASSIFICATION_MAX_EXAMPLES:
            messages.append(
                f"classification.examples must list 1 to {CLASSIFICATION_MAX_EXAMPLES} ideas, "
                f"got {len(values)}"
            )
        seen_here = set()
        for value in values:
            if not isinstance(value, str) or not value.strip():
                messages.append(f"classification.{key} has a blank or non-string entry")
                continue
            phrase = _normalize_phrase(value)
            if phrase in seen_here:
                message = f"classification.{key} repeats {phrase!r}"
                if message not in messages:
                    messages.append(message)
                continue
            seen_here.add(phrase)
            first = side_of.setdefault(phrase, key)
            if first == key:
                continue
            if {first, key} == {"signals", "counter_signals"}:
                messages.append(
                    f"classification.{key} lists {value!r}, which is also under "
                    f"classification.{first} (a phrase on both sides tells the create step nothing)"
                )
            else:
                messages.append(
                    f"classification.{key} lists {value!r}, which is also under "
                    f"classification.{first} (no phrase repeats anywhere in the block)"
                )
    return messages


def rubric_ref_messages(desc):
    """The rubric pin: a commit SHA for an external assess repo (Q9), or — when
    pipeline.rubric.repo is `self` (D3, the schema's second oneOf branch) — a
    content hash in pipeline.rubric.rubric_version."""
    if _opt(desc, "pipeline.rubric.repo") == "self":
        version = _opt(desc, "pipeline.rubric.rubric_version")
        if isinstance(version, str) and RUBRIC_VERSION_RE.fullmatch(version):
            return []
        return [
            "pipeline.rubric.rubric_version must be a 7-64 character lowercase hex content "
            f"hash when pipeline.rubric.repo is 'self' (D3), got {version!r}"
        ]
    ref = _opt(desc, "pipeline.rubric.ref")
    if isinstance(ref, str) and RUBRIC_REF_RE.fullmatch(ref):
        return []
    return [f"pipeline.rubric.ref must be a 7-40 character lowercase hex commit SHA, got {ref!r}"]


def kind_messages(desc):
    """A registered descriptor must be of the kind the v1 engine runs (design §3.2).

    The schema enum admits strategy / decomposition so that sibling-pipeline
    descriptors (tests/fixtures/types/epic) validate schema-only; enumerating one
    through the registry would hand the work-item phase table a pipeline it cannot
    run, so gate 1 refuses it here rather than in the schema.
    """
    kind = _opt(desc, "kind", V1_ENGINE_KIND)
    if kind not in RESERVED_SIBLING_KINDS:
        return []  # work-item passes; a non-string / unknown value is a JSON-Schema finding
    return [
        f"kind {kind!r} cannot be registered: the v1 engine runs the {V1_ENGINE_KIND!r} kind "
        "only; strategy / decomposition descriptors are recorded for the sibling pipelines "
        "and validate schema-only (design §3.2)"
    ]


def org_messages(desc):
    """Every concrete type declares its owning org (``org``, e.g. ``rhai``), after the family
    merge: the pipelines' telemetry bundler records it as ``usage.json`` ``org``, so cost
    dashboards can tell one org's types from another's. A member inherits its family's value;
    a family may leave it to its members (``family_findings`` does not run this rule). The
    value must also match ``ORG_RE``, the bundler's grammar, checked here as well as by the
    schema so the dependency-free ``--verify`` path (no jsonschema) refuses a malformed org."""
    org = _opt(desc, "org")
    if org is None:
        return [
            f"org is required on concrete type {desc.name!r}: declare the owning org (e.g. "
            "org: rhai) in its type.yaml, or in its family's; the telemetry bundler records it "
            "as usage.json org"
        ]
    if isinstance(org, str) and ORG_RE.fullmatch(org):
        return []
    return [
        f"org must match {ORG_RE.pattern} (a lowercase identifier of at most 64 characters, "
        f"the telemetry bundler's grammar) on type {desc.name!r}, got {org!r}"
    ]


def build_error_stub(desc, phase=ERROR_STUB_PHASE):
    """The frontmatter verify_phase.py:105-127 writes for an id whose agent produced
    nothing — built from the descriptor instead of verify_phase._TYPE_CONFIG.

    Field for field: `<id_field>=<id>`, `error=<phase>_failed`, `score=0`,
    `pass=false`, `recommendation=revise`, `feasibility=feasible`,
    `auto_revised=false`, `needs_attention=true`,
    `needs_attention_reason=Agent failed: <phase>_failed`, one
    `scores.<f>=0` per score field (verify_phase.py:46-52 / :59-65), then
    `type=<type name>` — the self-describing field every new artifact carries
    (PR-3c), appended after the writer's explicit fields (on disk the schema
    defaults the CLI materializes follow it; tests/test_validate_types.py pins
    this dict to verify_phase._stub_record field for field, in order).
    """
    id_field = _opt(desc, "identity.id_field")
    local_prefix = _opt(desc, "identity.local_prefix") or ""
    score_fields = _opt(desc, "schema.review.score_fields") or []
    error_msg = f"{phase}_failed"
    stub = {id_field: f"{local_prefix}1", "error": error_msg}
    stub.update(ERROR_STUB_CONSTANTS)
    stub["needs_attention_reason"] = f"Agent failed: {error_msg}"
    stub["scores"] = {f: 0 for f in score_fields}
    stub["type"] = desc.name
    return stub


def error_stub_messages(desc, artifact_utils):
    """Run the stub through the exact write path of `frontmatter.py set`
    (artifact_utils.update_frontmatter: apply_defaults, then validate)."""
    if artifact_utils is None:
        return []
    schema_name = f"{desc.name}-review"
    if schema_name not in artifact_utils.SCHEMAS:
        return []  # no base review schema for this type yet (PR-2 derives them)
    if not isinstance(_opt(desc, "identity.id_field"), str):
        return []  # a JSON-Schema finding already covers the missing id field
    stub = copy.deepcopy(build_error_stub(desc))
    artifact_utils.apply_defaults(stub, schema_name)
    errors = artifact_utils.validate(stub, schema_name)
    if not errors:
        return []
    return [
        f"review error stub (verify_phase.py:105-127) is rejected by "
        f"artifact_utils.SCHEMAS[{schema_name!r}]: " + "; ".join(errors)
    ]


def _check_grammar(messages, label, value, pattern):
    """Append one finding when ``value`` is not a string that full-matches ``pattern``."""
    if not isinstance(value, str):
        messages.append(f"{label} must be a string matching {pattern}, got {value!r}")
    elif not re.fullmatch(pattern, value):
        messages.append(f"{label} must match {pattern}, got {value!r}")


def _path_bound_values(desc):
    """Every descriptor value the schema binds to a containment grammar, as
    ``(label, value, pattern)`` triples, plus one message per mapping or list that is not
    the mapping or list the schema declares there. Absent keys are skipped (the schema
    decides whether they are required); an explicit null is yielded, and the caller reports
    it as a non-string -- except ``pipeline.rubric.export``, where null is a valid value.

    * repo paths (REPO_PATH_PATTERN): pipeline.prompts.<key>, pipeline.rubric.path,
      eval.config, eval.dataset, pipeline.dimensions[i].prompt / .setup /
      .condition.context_exists, pipeline.context_sources[i].bootstrap
    * context-source args (CONTEXT_ARG_PATTERN): pipeline.context_sources[i].args[j]
    * artifact dirs (ARTIFACT_DIR_PATTERN): dirs.<key>, pipeline.rubric.export
    * dimension names (DIMENSION_NAME_PATTERN): pipeline.dimensions[i].name"""
    values = []
    problems = []

    def read(node, key, label, pattern, null_ok=False):
        value = node.get(key, _ABSENT)
        if value is _ABSENT or (value is None and null_ok):
            return
        values.append((label, value, pattern))

    def container(dotted, kind):
        node = _opt(desc, dotted, _ABSENT)
        if node is _ABSENT:
            return None
        if not isinstance(node, kind):
            problems.append(
                f"{dotted} must be a {'mapping' if kind is dict else 'list'}, got {node!r}"
            )
            return None
        return node

    dirs = container("dirs", dict)
    for key in dirs or {}:
        read(dirs, key, f"dirs.{key}", ARTIFACT_DIR_PATTERN)
    prompts = container("pipeline.prompts", dict)
    for key in prompts or {}:
        read(prompts, key, f"pipeline.prompts.{key}", REPO_PATH_PATTERN)
    rubric = container("pipeline.rubric", dict)
    if rubric is not None:
        read(rubric, "path", "pipeline.rubric.path", REPO_PATH_PATTERN)
        read(rubric, "export", "pipeline.rubric.export", ARTIFACT_DIR_PATTERN, null_ok=True)
    evaluation = container("eval", dict)
    if evaluation is not None:
        read(evaluation, "config", "eval.config", REPO_PATH_PATTERN)
        read(evaluation, "dataset", "eval.dataset", REPO_PATH_PATTERN)
    for i, dim in enumerate(container("pipeline.dimensions", list) or []):
        label = f"pipeline.dimensions[{i}]"
        if not isinstance(dim, dict):
            problems.append(f"{label} must be a mapping, got {dim!r}")
            continue
        read(dim, "name", f"{label}.name", DIMENSION_NAME_PATTERN)
        read(dim, "prompt", f"{label}.prompt", REPO_PATH_PATTERN)
        read(dim, "setup", f"{label}.setup", REPO_PATH_PATTERN)
        condition = dim.get("condition", _ABSENT)
        if isinstance(condition, dict):
            read(
                condition,
                "context_exists",
                f"{label}.condition.context_exists",
                REPO_PATH_PATTERN,
            )
        elif condition is not _ABSENT:
            problems.append(f"{label}.condition must be a mapping, got {condition!r}")
    for i, source in enumerate(container("pipeline.context_sources", list) or []):
        label = f"pipeline.context_sources[{i}]"
        if not isinstance(source, dict):
            problems.append(f"{label} must be a mapping, got {source!r}")
            continue
        read(source, "bootstrap", f"{label}.bootstrap", REPO_PATH_PATTERN)
        args = source.get("args", _ABSENT)
        if args is _ABSENT:
            continue
        if not isinstance(args, list):
            problems.append(f"{label}.args must be a list, got {args!r}")
            continue
        for j, arg in enumerate(args):
            values.append((f"{label}.args[{j}]", arg, CONTEXT_ARG_PATTERN))
    return values, problems


def shape_messages(desc):
    """The shape constraints the structural rules depend on, for a run without the
    JSON-Schema shape check (gate 3 in the pipeline's sandbox): the descriptor's
    ``schema_version`` is the supported one; the identity strings the cross-type rules
    hash are present and non-empty (the local pair always, the Jira pair for a Jira
    tracker); and every value that becomes a path, a glob or an id, when present, is a
    string that full-matches the schema's own regex -- the names, prefixes and subdirs in
    PATH_VALUE_PATTERNS, and the repo paths, artifact dirs and dimension names of
    _path_bound_values (an explicit null is a finding, an absent key is the schema's call).
    With the schema present these are its findings instead."""
    messages = []
    version = _opt(desc, "schema_version")
    # A YAML boolean is not the integer 1 (True == 1 in Python, but the schema's const rejects it).
    if isinstance(version, bool) or version != SUPPORTED_SCHEMA_VERSION:
        messages.append(
            f"schema_version must be {SUPPORTED_SCHEMA_VERSION} (the v1 descriptor shape), "
            f"got {version!r}"
        )
    # An absent kind keeps the default; the reserved sibling kinds are kind_messages' finding.
    kind = _opt(desc, "kind", _ABSENT)
    if kind is not _ABSENT and kind != V1_ENGINE_KIND and kind not in RESERVED_SIBLING_KINDS:
        messages.append(f"kind must be {V1_ENGINE_KIND!r} (the v1 engine's kind), got {kind!r}")
    required = list(IDENTITY_STRING_FIELDS)
    if _opt(desc, "identity.tracker") == "jira" or _opt(desc, "identity.jira") is not None:
        required += list(JIRA_IDENTITY_STRING_FIELDS)
    reported = set()
    for dotted in required:
        value = _opt(desc, dotted)
        if value is None:
            messages.append(f"{dotted} is required, got None")
            reported.add(dotted)
        elif not isinstance(value, str) or not value.strip():
            messages.append(f"{dotted} must be a non-empty string, got {value!r}")
            reported.add(dotted)
    for dotted, pattern in PATH_VALUE_PATTERNS.items():
        value = _opt(desc, dotted, _ABSENT)
        # Absent is the schema's call (required or optional); the identity pair is already
        # reported above when missing, null, empty or not a string. An explicit null is not
        # absent: it is a value that is not a string, so it is a finding.
        if value is _ABSENT or dotted in reported:
            continue
        _check_grammar(messages, dotted, value, pattern)
    values, problems = _path_bound_values(desc)
    messages.extend(problems)
    for label, value, pattern in values:
        _check_grammar(messages, label, value, pattern)
    return messages


def per_type_findings(
    desc,
    schema,
    repo_root,
    artifact_utils,
    fragment_schema=None,
    skeleton_text=None,
    eval_sync=False,
    isolate=False,
    eval_gate=True,
):
    """Gate 1 for one descriptor. ``isolate`` (a run without the JSON-Schema shape check)
    runs every rule on its own: a rule that trips over a shape the schema would have
    rejected becomes one message naming the rule, and the remaining rules still run, so a
    malformed dimension cannot hide a bad rubric pin. ``eval_gate=False`` (gate 3) leaves
    out the eval gate: the eval pointers in the file references and the fragment rule. A
    descriptor without an ``eval`` block has no eval gate either."""
    eval_gate = eval_gate and has_eval(desc)
    messages = []
    declared = desc.data.get("type") if isinstance(desc.data, dict) else None
    if declared != desc.name:
        messages.append(f"type field {declared!r} does not match the directory name {desc.name!r}")
    rules = [
        ("kind", lambda: kind_messages(desc)),
        ("org", lambda: org_messages(desc)),
        ("file references", lambda: path_messages(desc, repo_root, eval_gate=eval_gate)),
        ("stage skills", lambda: stage_skill_messages(desc, repo_root)),
        ("typed prompts", lambda: typed_prompt_messages(desc, repo_root)),
        ("schema.review.score_fields", lambda: score_fields_messages(desc)),
        ("identity.local_id_pattern", lambda: local_id_pattern_messages(desc)),
        ("conventions.labels.alignment", lambda: alignment_labels_messages(desc)),
        ("classification", lambda: classification_messages(desc)),
        ("pipeline.rubric", lambda: rubric_ref_messages(desc)),
        ("review error stub", lambda: error_stub_messages(desc, artifact_utils)),
        ("family member", lambda: member_messages(desc)),
    ]
    if eval_gate:
        rules.append(
            (
                "eval fragment",
                lambda: eval_fragment_messages(
                    desc, fragment_schema, skeleton_text, repo_root, eval_sync
                ),
            )
        )
    if schema is not None:
        rules.insert(0, ("schema", lambda: schema_messages(desc, schema)))
    else:
        rules.insert(0, ("shape", lambda: shape_messages(desc)))
    for label, rule in rules:
        if not isolate:
            messages.extend(rule())
            continue
        try:
            messages.extend(rule())
        except Exception as exc:
            messages.append(
                f"{label}: could not be checked without the JSON-Schema shape check: "
                f"{type(exc).__name__}: {exc}"
            )
    return [Finding(desc.name, m, 1, frozenset({desc.name})) for m in messages]


# ─── Gate 1: type families (design §3.2.2) ─────────────────────────────────────

# What a member of a type family declares in its OWN file, never inherits: the tracker's
# discriminator (one member per project / repository within a family) and its key prefixes (a
# sibling's write prefix is never inherited) — per tracker, TRACKER_MEMBER_OWN_KEYS, rendered
# under the merged ``identity.tracker`` —, the local ids, the artifact directories
# (frontmatter._schema_for, scan_tasks(desc) and restore-artifacts.sh assume one owner per
# directory; cross rule 2 keeps the ids unique) and ``eval.config`` (generate_eval_config.py
# writes one render per type to it). Poll/state/report prefixes, the snapshot prefix, the
# labels, the dataset and the thresholds may be inherited: the uniqueness rules bite once a
# second member exists.
TRACKER_MEMBER_OWN_KEYS = {
    "jira": ("project", "key_prefixes"),
    "github": ("repo", "alias_prefix"),
}
MEMBER_OWN_KEYS = (
    "identity.local_prefix",
    "identity.local_id_pattern",
    "identity.id_field",
    "dirs.tasks",
    "dirs.originals",
    "dirs.reviews",
    "snapshot.results_subdir",
    "eval.config",
)


def _has_own(mapping, dotted):
    """True when the raw mapping carries ``dotted`` (mappings only; False on any miss)."""
    node = mapping
    for segment in dotted.split("."):
        if not isinstance(node, dict) or segment not in node:
            return False
        node = node[segment]
    return True


def _member_own_keys(tracker):
    """The dotted member-own keys under ``tracker``: the tracker-bound ones first (none for a
    tracker the table does not know — the schema reports it), then MEMBER_OWN_KEYS."""
    for key in TRACKER_MEMBER_OWN_KEYS.get(tracker, ()):
        yield f"identity.{tracker}.{key}"
    yield from MEMBER_OWN_KEYS


def _discriminator(binding):
    """The effective binding's project-like value (``project`` for jira, ``repo`` for github)."""
    keys = TRACKER_MEMBER_OWN_KEYS.get(binding.get("tracker"), ("project",))
    return binding.get(keys[0])


def member_messages(desc):
    """A member of a type family declares the MEMBER_OWN_KEYS itself and names its
    ``snapshot.results_subdir`` after itself (its name already carries the project). ``eval``
    is optional: ``eval.config`` is member-own only when the merged member has an eval block."""
    family = getattr(desc, "family", None)
    if family is None:
        return []
    own = getattr(desc, "own", None) or {}
    messages = []
    for dotted in _member_own_keys(_opt(desc, "identity.tracker")):
        if dotted == "eval.config" and not has_eval(desc):
            continue
        if not _has_own(own, dotted):
            messages.append(
                f"{dotted}: a member of family {family.name!r} declares its own value (inherited "
                "from the family here; members get their own project, key prefixes, local ids, "
                "artifact directories and eval config)"
            )
    subdir = _opt(desc, "snapshot.results_subdir")
    if isinstance(subdir, str) and subdir != desc.name:
        messages.append(
            f"snapshot.results_subdir {subdir!r} must equal the member name {desc.name!r} (a "
            f"member of family {family.name!r} keeps its runs under its own subtree of the "
            "shared results repository)"
        )
    return messages


def family_shape_messages(family):
    """``shape_messages`` for a type family, for a run without the JSON-Schema shape check
    (gate 3): the supported ``schema_version``, the kind, and every value of
    PATH_VALUE_PATTERNS / ``_path_bound_values`` that is PRESENT full-matches its grammar.
    Never the identity strings' presence: a family may leave those to its members, and the
    merged member is held to the full rule."""
    messages = []
    version = _opt(family, "schema_version")
    if isinstance(version, bool) or version != SUPPORTED_SCHEMA_VERSION:
        messages.append(
            f"schema_version must be {SUPPORTED_SCHEMA_VERSION} (the v1 descriptor shape), "
            f"got {version!r}"
        )
    kind = _opt(family, "kind", _ABSENT)
    if kind is not _ABSENT and kind != V1_ENGINE_KIND and kind not in RESERVED_SIBLING_KINDS:
        messages.append(f"kind must be {V1_ENGINE_KIND!r} (the v1 engine's kind), got {kind!r}")
    for dotted, pattern in PATH_VALUE_PATTERNS.items():
        value = _opt(family, dotted, _ABSENT)
        if value is not _ABSENT:
            _check_grammar(messages, dotted, value, pattern)
    values, problems = _path_bound_values(family)
    messages.extend(problems)
    for label, value, pattern in values:
        _check_grammar(messages, label, value, pattern)
    return messages


def _family_rubric_messages(family):
    """The grammar of the rubric pin fields the family DECLARES, never a missing one: a family
    may carry the repo and leave the ref (or the content hash) to its members, and the merged
    member is held to the full pin by ``rubric_ref_messages``."""
    rubric = _opt(family, "pipeline.rubric")
    if not isinstance(rubric, dict):
        return []
    messages = []
    ref = rubric.get("ref", _ABSENT)
    if ref is not _ABSENT and not (isinstance(ref, str) and RUBRIC_REF_RE.fullmatch(ref)):
        messages.append(
            f"pipeline.rubric.ref must be a 7-40 character lowercase hex commit SHA, got {ref!r}"
        )
    version = rubric.get("rubric_version", _ABSENT)
    if version is not _ABSENT and not (
        isinstance(version, str) and RUBRIC_VERSION_RE.fullmatch(version)
    ):
        messages.append(
            "pipeline.rubric.rubric_version must be a 7-64 character lowercase hex content hash "
            f"(D3), got {version!r}"
        )
    return messages


def _family_member_own_key_messages(family):
    """A family carries no member-own key — under ANY tracker, whatever ``identity.tracker``
    says (a family may leave the tracker to its members and still carry a project)."""
    messages = []
    tracker_keys = [
        f"identity.{tracker}.{key}"
        for tracker, keys in TRACKER_MEMBER_OWN_KEYS.items()
        for key in keys
    ]
    for dotted in [*tracker_keys, *MEMBER_OWN_KEYS]:
        if _has_own(family.data, dotted):
            messages.append(
                f"family {family.name!r} declares {dotted}, a member-own key: each member "
                "declares its own value (the project, the key prefixes, the local ids, the "
                "artifact directories and the eval config are what tell members apart)"
            )
    return messages


def family_findings(family, schema, repo_root, members, have_jsonschema):
    """Gate 1 for one type family: the relaxed shape (``relaxed_schema``; the family shape
    rule without jsonschema, like the concrete types' ``shape_messages``), its own typed
    files, the rules that read what a family may carry, no member-own key, and at least one
    member. Without jsonschema every rule runs on its own (one message names a rule that
    trips over a malformed shape, the rest still decide), as ``per_type_findings`` does.
    Every finding is attributed to the family AND its members, so ``--verify --type
    <member>`` keeps what its family breaks and ``--verify --type <other>`` drops it."""
    owners = frozenset({family.name, *members})
    rules = [
        ("kind", lambda: kind_messages(family)),
        ("file references", lambda: path_messages(family, repo_root, eval_gate=False)),
        ("stage skills", lambda: stage_skill_messages(family, repo_root)),
        (
            "typed prompts",
            lambda: typed_prompt_messages(family, repo_root, require_template=False),
        ),
        ("identity.local_id_pattern", lambda: local_id_pattern_messages(family)),
        ("classification", lambda: classification_messages(family, require=False)),
        ("pipeline.rubric", lambda: _family_rubric_messages(family)),
        ("member-own keys", lambda: _family_member_own_key_messages(family)),
    ]
    if schema is not None and have_jsonschema:
        rules.insert(0, ("schema", lambda: schema_messages(family, relaxed_schema(schema))))
    else:
        rules.insert(0, ("shape", lambda: family_shape_messages(family)))
    messages = []
    for label, rule in rules:
        if have_jsonschema:
            messages.extend(rule())
            continue
        try:
            messages.extend(rule())
        except Exception as exc:
            messages.append(
                f"{label}: could not be checked without the JSON-Schema shape check: "
                f"{type(exc).__name__}: {exc}"
            )
    findings = [Finding(family.name, m, 1, owners) for m in messages]
    if not members:
        findings.append(
            Finding(
                family.name,
                f"family {family.name!r} has no member: no descriptor extends it (a family is "
                f"never bindable and never runs; add {family.name}-<project>/type.yaml with "
                f"'{type_registry.EXTENDS_KEY}: {family.name}', or pass the root that holds "
                "the member with --extra-roots)",
                1,
                frozenset({family.name}),
            )
        )
    return findings


# ─── Gate 1: data-only descriptor roots (design §3.5.1, PR1-21) ─────────────────


def _has_shebang(path):
    try:
        with open(path, "rb") as fh:
            return fh.read(2) == b"#!"
    except OSError:
        return False


def data_only_findings(registry):
    """No executable code under any descriptor root: scripts live in scripts/ and
    are invoked by their cwd-relative path; a `types/<t>` shipped via git-subdir
    receives descriptor data only, never code (design §3.5.1, §3.7)."""
    names = set(registry.names())
    families = set(registry.families())
    findings = []
    for root in registry.roots:
        root = Path(root)
        for path in sorted(root.rglob("*")):
            if not path.is_file() or "__pycache__" in path.parts:
                continue
            if path.suffix.lower() not in CODE_SUFFIXES and not _has_shebang(path):
                continue
            rel = path.relative_to(root)
            first = rel.parts[0] if len(rel.parts) > 1 else None
            if first in families:
                # A family's directory concerns every member (--verify --type <member> keeps it).
                owners = frozenset({first, *registry.members(first)})
            elif first in names:
                owners = frozenset({first})
            else:
                owners = frozenset()
            findings.append(
                Finding(
                    "*",
                    f"executable code under the descriptor root: {path} (descriptor roots are "
                    "data only — design §3.5.1; scripts live in scripts/)",
                    1,
                    owners,
                )
            )
    return findings


# ─── Gate 1: cross-type invariants (effective bindings) ────────────────────────


def _effective_bindings(registry, env):
    """Return ({name: binding dict or None}, [Finding]).

    A binding the registry refuses to compute — a malformed identity block or
    an invalid RFE_CREATOR_BINDING_* override value — is reported as a finding
    for that type (design §3.2.1(g): a bad override is a hard failure, never a
    silently skipped lint) and read as None by the cross-type checks below.
    """
    bindings, findings = {}, []
    for desc in registry:
        try:
            bindings[desc.name] = desc.binding(env)
        except Exception as exc:
            bindings[desc.name] = None
            findings.append(
                Finding(
                    desc.name,
                    f"effective binding cannot be computed: {exc}",
                    1,
                    frozenset({desc.name}),
                )
            )
    return bindings, findings


def _identity_key(binding):
    tracker = binding.get("tracker")
    if tracker == "jira":
        return (tracker, binding.get("project"), binding.get("issue_type"))
    # Future trackers (design §3.6): the binding's own identity pair.
    return (tracker, binding.get("repo", binding.get("project")), str(binding.get("kind")))


def _hashable(key):
    try:
        hash(key)
    except TypeError:
        return False
    return True


def _duplicates(pairs):
    """[(key, name)] -> {key: [names]} for keys owned by more than one type. An unhashable
    key (a list-valued identity field in a descriptor the shape check did not see) is
    compared by its repr rather than raising: the shape finding is reported elsewhere."""
    owners = {}
    for key, name in pairs:
        owners.setdefault(key if _hashable(key) else repr(key), []).append(name)
    return {k: v for k, v in owners.items() if len(v) > 1}


def cross_type_findings(registry, env):
    findings = []

    family_names = set(registry.families())

    def cross(message, names):
        # A finding that names a type family concerns its members too: what a family shares
        # (a signal, a directory) is the member's, so --verify --type <member> keeps it.
        owners = set(names)
        for name in names:
            if name in family_names:
                owners.update(registry.members(name))
        findings.append(Finding("*", message, 1, frozenset(owners)))

    bindings, binding_findings = _effective_bindings(registry, env)
    findings.extend(binding_findings)
    descs = {d.name: d for d in registry}

    # (1) unique effective tracker binding per type — jira: (project, issue_type)
    ident_pairs = []
    for name, b in bindings.items():
        if isinstance(b, dict):
            ident_pairs.append((_identity_key(b), name))
    for key, names in _duplicates(ident_pairs).items():
        label = ", ".join(str(k) for k in key)
        cross(f"duplicate effective binding ({label}) shared by types: {_fmt_types(names)}", names)

    # (2) unique local_prefix and local_id_pattern (effective — LOCAL_PREFIX is overridable,
    #     §3.2.1, and D13 re-renders the pattern from an overridden prefix) and id_field
    def eff_local_prefix(name):
        b = bindings.get(name)
        if isinstance(b, dict) and isinstance(b.get("local_prefix"), str):
            return b["local_prefix"]
        return _opt(descs[name], "identity.local_prefix")

    def eff_local_id_pattern(name):
        # binding()["local_id_pattern"] is the D13 re-rendered grammar when the registry
        # provides one; older registries expose no such key and the descriptor pattern is it.
        b = bindings.get(name)
        if isinstance(b, dict) and isinstance(b.get("local_id_pattern"), str):
            return b["local_id_pattern"]
        return _opt(descs[name], "identity.local_id_pattern")

    for label, getter in (
        ("identity.local_prefix", eff_local_prefix),
        ("identity.local_id_pattern", eff_local_id_pattern),
        ("identity.id_field", lambda n: _opt(descs[n], "identity.id_field")),
    ):
        pairs = [(getter(n), n) for n in descs if getter(n) is not None]
        for value, names in _duplicates(pairs).items():
            cross(f"duplicate {label} {value!r} shared by types: {_fmt_types(names)}", names)

    # (3) poll/state/report prefixes and the results subtree: empty only for the
    #     grandfathered type, unique among the non-empty values (two types sharing a
    #     snapshot.results_subdir would read and move each other's `latest`), and the
    #     subtree never a name the readers treat specially (RESERVED_RESULTS_SUBDIRS)
    for dotted in (
        "pipeline.poll_prefix",
        "pipeline.state_prefix",
        "snapshot.report_prefix",
        "snapshot.results_subdir",
    ):
        non_empty = []
        for name, desc in descs.items():
            value = _opt(desc, dotted)
            if not isinstance(value, str):
                continue
            if value == "":
                if name != GRANDFATHERED_EMPTY_PREFIX_TYPE:
                    cross(
                        f"{dotted} is empty for type {name!r} (an empty prefix is "
                        f"grandfathered for type {GRANDFATHERED_EMPTY_PREFIX_TYPE!r} only)",
                        [name],
                    )
                continue
            if dotted == "snapshot.results_subdir" and value in RESERVED_RESULTS_SUBDIRS:
                cross(f"{dotted} {value!r} is reserved (type {name!r})", [name])
                continue
            non_empty.append((value, name))
        for value, names in _duplicates(non_empty).items():
            cross(f"duplicate {dotted} {value!r} shared by types: {_fmt_types(names)}", names)

    # (4) snapshot.prefix: never empty, pairwise not a prefix of one another —
    #     snapshot_fetch.py:142-149 selects a type's snapshots with glob(f"{prefix}*.yaml")
    snapshot_prefixes = []
    for name, desc in descs.items():
        value = _opt(desc, "snapshot.prefix")
        if not isinstance(value, str):
            continue
        if value == "":
            cross(
                f"snapshot.prefix is empty for type {name!r} (an empty prefix globs every "
                "other type's snapshots: snapshot_fetch.py:142-149)",
                [name],
            )
            continue
        snapshot_prefixes.append((value, name))
    for i, (a, name_a) in enumerate(snapshot_prefixes):
        for b, name_b in snapshot_prefixes[i + 1 :]:
            if a.startswith(b) or b.startswith(a):
                cross(
                    f"snapshot.prefix collision: {a!r} (type {name_a}) and {b!r} (type "
                    f"{name_b}) — one is a prefix of the other, so snapshot_fetch's "
                    "f'{prefix}*.yaml' glob would select both types' snapshots",
                    [name_a, name_b],
                )

    # (6) ONE external rubric tree: bootstrap.sh fetches the descriptor's
    #     pipeline.rubric.repo at ONE pipeline.rubric.ref and vendors it into ONE
    #     fixed dir, .context/assess-rfe. So (6a) every descriptor with an
    #     external rubric must name the same repository — a second external repo
    #     would validate and then load the other repo's rubric at the shared path
    #     (CWE-345); it needs bootstrap support (a fetch per repo) first — and
    #     (6b) descriptors sharing that repo must pin the same commit. Repositories
    #     are compared by canonical identity (canonical_rubric_repo), so
    #     `fullsend-ai/assess-rfe`, `https://github.com/fullsend-ai/assess-rfe`
    #     and `...assess-rfe.git` are one repo, and only the canonical key is ever
    #     printed (a URL's userinfo is dropped from it). Only well-formed refs take
    #     part in 6b (a malformed one is already a per-type finding); the D3
    #     embedded rubric (repo: self) has no fetch and is outside both.
    repos_by_key = {}
    refs_by_repo = {}
    for name, desc in descs.items():
        repo = canonical_rubric_repo(_opt(desc, "pipeline.rubric.repo"))
        ref = _opt(desc, "pipeline.rubric.ref")
        if repo is None:
            continue
        repos_by_key.setdefault(repo, []).append(name)
        if not isinstance(ref, str) or not RUBRIC_REF_RE.fullmatch(ref):
            continue
        refs_by_repo.setdefault(repo, {}).setdefault(ref, []).append(name)
    if len(repos_by_key) > 1:
        detail = "; ".join(
            f"{repo} ({_fmt_types(names)})" for repo, names in sorted(repos_by_key.items())
        )
        cross(
            f"external rubric repositories differ across types: {detail} — "
            "bootstrap.sh vendors one rubric tree (.context/assess-rfe), fetched from "
            "the descriptor's pipeline.rubric.repo, so a second external rubric repository "
            "needs bootstrap support (a fetch per repository) before a descriptor may "
            "name it",
            [n for names in repos_by_key.values() for n in names],
        )
    for repo, by_ref in sorted(refs_by_repo.items()):
        if len(by_ref) < 2:
            continue
        detail = "; ".join(f"{ref} ({_fmt_types(names)})" for ref, names in sorted(by_ref.items()))
        cross(
            f"pipeline.rubric.ref differs across the types sharing rubric repo {repo!r}: "
            f"{detail} — bootstrap.sh vendors one rubric tree per repo and can honour "
            "one pin",
            [n for names in by_ref.values() for n in names],
        )

    # (5) no local_prefix stem may equal any effective project key (§3.2.1(b) —
    #     the collision PR #122 feared, enforced as a lint rather than a DRAFT- rename)
    project_owners = {}
    for name, b in bindings.items():
        if isinstance(b, dict) and isinstance(b.get("project"), str):
            project_owners.setdefault(b["project"].upper(), []).append(name)
    for name in descs:
        prefix = eff_local_prefix(name)
        if not isinstance(prefix, str) or not prefix:
            continue
        stem = prefix.rstrip("-").upper()
        for owner in project_owners.get(stem, []):
            cross(
                f"identity.local_prefix {prefix!r} of type {name!r} has the same stem as the "
                f"effective project key {stem!r} of type {owner!r} — local ids would be "
                "indistinguishable from tracker keys (design §3.2.1(b))",
                [name, owner],
            )

    # (6) D13 collision lint on effective identities: the ids type a mints under its
    #     effective local_prefix (sample f"{prefix}1") must not full-match any other type's
    #     effective local_id_pattern — detect() tries every type's pattern before any prefix
    #     rung, so such an id would resolve to type b. Every ordered pair is checked; an
    #     uncompilable pattern is the per-type gate's finding and is skipped here.
    for name_a in descs:
        prefix = eff_local_prefix(name_a)
        if not isinstance(prefix, str) or not prefix:
            continue
        sample = f"{prefix}1"
        for name_b in descs:
            if name_b == name_a:
                continue
            pattern = eff_local_id_pattern(name_b)
            if not isinstance(pattern, str) or not pattern:
                continue
            try:
                collides = re.fullmatch(pattern, sample) is not None
            except re.error:
                continue
            if collides:
                cross(
                    f"local id collision: the effective identity.local_prefix {prefix!r} of type "
                    f"{name_a!r} mints ids such as {sample!r} that full-match the effective "
                    f"identity.local_id_pattern {pattern!r} of type {name_b!r} — detect() would "
                    f"route type {name_a}'s local ids to type {name_b} (PR-3 D13)",
                    [name_a, name_b],
                )
    # (8) one owner per artifact directory, whatever the dirs key: frontmatter._schema_by_dir
    #     is a first-match path table, artifact_utils.SCHEMAS is keyed by type and
    #     restore-artifacts.sh restores a type's directories — two types reading one directory
    #     would mis-type each other's artifacts. What makes "no shared directory" enforceable
    #     once a member can inherit a dirs block (design §3.2.2).
    dir_pairs = []
    for name, desc in descs.items():
        dirs = _opt(desc, "dirs")
        if not isinstance(dirs, dict):
            continue
        for value in sorted({v for v in dirs.values() if isinstance(v, str) and v}):
            dir_pairs.append((value, name))
    for value, names in _duplicates(dir_pairs).items():
        cross(
            f"duplicate artifact directory {value!r} shared by types: {_fmt_types(names)} (one "
            "owner per directory: frontmatter._schema_for, scan_tasks and restore-artifacts.sh "
            "assume it)",
            names,
        )

    # (9) one member per project within a type family (effective bindings): the project is
    #     what tells the members of a family apart (design §3.2.2).
    for family_name in registry.families():
        by_project = {}
        for name in registry.members(family_name):
            b = bindings.get(name)
            if not isinstance(b, dict):
                continue
            project = _discriminator(b)
            if isinstance(project, str):
                by_project.setdefault(project, []).append(name)
        for project, names in by_project.items():
            if len(names) > 1:
                cross(
                    f"members of family {family_name!r} share the effective project "
                    f"{project!r}: {_fmt_types(names)} (one member per project: the project is "
                    "what tells the members of a family apart)",
                    names,
                )

    # (10) a binding override addressed to a family is a finding, never silently skipped
    #      (§3.2.1 g): a family is never bindable, the member variables are what apply.
    for family_name in registry.families():
        members = registry.members(family_name)
        for suffix in type_registry.BINDING_OVERRIDE_FIELDS:
            var = type_registry.binding_env_var(family_name, suffix)
            value = env.get(var, "")
            if not (isinstance(value, str) and value.strip()):
                continue  # blank or non-string counts as unset, as the registry reads it
            alternatives = ", ".join(type_registry.binding_env_var(m, suffix) for m in members)
            findings.append(
                Finding(
                    "*",
                    f"{var} targets family {family_name!r}, which is never bindable: set it on "
                    f"a member ({alternatives or 'none registered'})",
                    1,
                    frozenset({family_name, *members}),
                )
            )

    # (7) classification (design §6, AISDLC-189): the same signal phrase on two types tells
    #     the create step nothing, and once one registered type declares the block the create
    #     step builds its notice or question from every type that lists the create stage, so a
    #     type without a block would be invisible to it.
    #     Type families (design §3.2.2): a member inherits the family's signals, so it
    #     contributes only its OWN; the family is a participant under its own name (a
    #     family-vs-rfe collision is found once, at its source; a member repeating a family
    #     signal is named with it). ``classified`` and the all-or-none subjects are the concrete
    #     types, judged on the merged block (a member inheriting the block counts).
    signal_pairs = []
    classified = []

    def add_signals(block, owner):
        signals = block.get("signals") if isinstance(block, dict) else None
        if not isinstance(signals, list):
            return  # the per-type rule and the schema report the shape
        for value in signals:
            if isinstance(value, str) and value.strip():
                signal_pairs.append((_normalize_phrase(value), owner))

    for name, desc in descs.items():
        block = _opt(desc, "classification")
        if not isinstance(block, dict):
            continue
        classified.append(name)
        if getattr(desc, "family", None) is not None:
            own = getattr(desc, "own", None) or {}
            block = own.get("classification") if isinstance(own, dict) else None
        add_signals(block, name)
    for family_name in registry.families():
        add_signals(_opt(registry.family(family_name), "classification"), family_name)
    for phrase, names in _duplicates(signal_pairs).items():
        names = sorted(set(names))
        if len(names) > 1:
            cross(
                f"duplicate classification signal {phrase!r} shared by types: {_fmt_types(names)}",
                names,
            )
    for name, desc in descs.items():
        if name in classified or not classified:
            continue
        stages = _opt(desc, "pipeline.stages")
        if isinstance(stages, list) and "create" in stages:
            # Owned by the classified types too: --verify --type <classified> must keep the
            # registry-wide finding (its create step would be the one asking the question).
            cross(
                f"type {name!r} lists the create stage but declares no classification block "
                f"while {_fmt_types(classified)} do (the create step classifies an idea against "
                "every installed type)",
                [name, *classified],
            )

    return findings


# ─── Gate 2: --with-deps ───────────────────────────────────────────────────────


def with_deps_findings(registry, assess_dir, repo_root=None):
    assess_dir = Path(assess_dir)
    repo_root = REPO_ROOT if repo_root is None else Path(repo_root)
    if not assess_dir.is_dir():
        return [
            Finding(
                "*",
                f"with-deps: assess checkout not found at {assess_dir} "
                "(run scripts/bootstrap.sh or pass --assess-dir)",
                2,
            )
        ]
    findings = []
    for desc in registry:
        rubric_path = _opt(desc, "pipeline.rubric.path")
        # D3: an embedded rubric (repo: self) lives in this repo, not in the assess checkout.
        rubric_base = repo_root if _opt(desc, "pipeline.rubric.repo") == "self" else assess_dir
        if isinstance(rubric_path, str) and not (rubric_base / rubric_path).is_file():
            where = (
                f"{rubric_base} (rubric.repo is 'self')" if rubric_base is repo_root else assess_dir
            )
            findings.append(
                Finding(
                    desc.name,
                    f"with-deps: pipeline.rubric.path {rubric_path!r} not found under {where}",
                    2,
                    frozenset({desc.name}),
                )
            )
        agent = _opt(desc, "pipeline.scorer_agent")
        if isinstance(agent, str):
            agent_file = assess_dir / "agents" / f"{agent}.md"
            if not agent_file.is_file():
                findings.append(
                    Finding(
                        desc.name,
                        f"with-deps: scorer agent file {agent_file} not found "
                        f"(pipeline.scorer_agent={agent!r})",
                        2,
                        frozenset({desc.name}),
                    )
                )
    return findings


# ─── Driver ────────────────────────────────────────────────────────────────────


def validate_all(
    root=None,
    extra_roots=None,
    env=None,
    with_deps=False,
    assess_dir=None,
    only=None,
    repo_root=None,
    eval_sync=False,
    allow_missing_jsonschema=False,
    eval_gate=True,
):
    """Run the gates and return a Report.

    root / extra_roots / env are forwarded to type_registry.load(); env is also
    what the cross-type lint reads the RFE_CREATOR_BINDING_* overrides from.
    `only` restricts the report to one type (gate 3, --verify). `repo_root`
    overrides where repo-relative references are resolved (tests). `eval_sync`
    additionally requires each committed eval.config to equal a fresh render
    (the CLI default; off here so fixture roots need no committed configs).

    Raises MissingDependencyError when jsonschema is not installed -- unless
    ``allow_missing_jsonschema`` (gate 3, --verify): the JSON-Schema shape checks are then
    skipped, ``Report.warnings`` says so, and the structural rules decide.

    ``eval_gate=False`` (gate 3, --verify) leaves out the eval gate -- eval.config and
    eval.dataset existence, the fragment, the skeleton, the regenerate-and-diff: the
    pipeline reads none of it, and the eval tree is absent where the pipeline runs from a
    staged eval workspace (the harness stages scripts/, types/ and the skills). A by-design
    exclusion, not a degraded run: no warning, the verdict line is unchanged.
    """
    env = os.environ if env is None else env
    repo_root = REPO_ROOT if repo_root is None else Path(repo_root)
    try:
        registry = type_registry.load(root=root, extra_roots=extra_roots, env=env)
    except Exception as exc:  # a broken descriptor tree is a finding
        return Report([], [Finding("*", f"cannot load type registry: {exc}")])

    names = list(registry.names())
    families = list(registry.families())
    if not names:
        # Never a vacuous pass: make lint / lint.yml depend on this exit code, so a
        # mis-set --root or a checkout without types/ must fail, not print "0 valid".
        roots = ", ".join(str(r) for r in registry.roots)
        if families:
            plural = "is a type family" if len(families) == 1 else "are type families"
            text = (
                f"no concrete type descriptors found under {roots}: {', '.join(families)} "
                f"{plural} ({type_registry.FAMILY_MARKER}: true) and no descriptor extends them "
                f"(expected <root>/<name>/type.yaml with '{type_registry.EXTENDS_KEY}: <family>')"
            )
        else:
            text = f"no type descriptors found under {roots} (expected <root>/<name>/type.yaml)"
        return Report([], [Finding("*", text)])
    if only is not None and only not in names:
        # The one alias seam (design §3.2.2): --verify --type <family> verifies the sole member
        # of a single-member family; a family with none or several is refused naming them.
        try:
            only = registry.canonical(only)
        except KeyError:
            if only in families:
                text = (
                    f"type {only!r} is a type family ({type_registry.FAMILY_MARKER}: true): "
                    "never bindable and never run; verify one of its members: "
                    f"{', '.join(registry.members(only)) or 'none'}"
                )
            else:
                text = f"unknown type {only!r} (available: {', '.join(names) or 'none'})"
            return Report([], [Finding("*", text)])

    findings = []
    warnings = []
    try:
        _load_jsonschema()
        have_jsonschema = True
    except MissingDependencyError:
        if not allow_missing_jsonschema:
            raise
        have_jsonschema = False
        warnings.append(SHAPE_CHECK_SKIPPED)
    schema, schema_path = load_schema(root)
    if schema is None:
        looked = [str(p) for p in ([Path(root) / SCHEMA_RELPATH] if root else [])]
        looked.append(str(Path(type_registry.DEFAULT_ROOT) / SCHEMA_RELPATH))
        findings.append(
            Finding("*", "JSON Schema not found (looked at: " + ", ".join(looked) + ")")
        )

    if schema is not None and have_jsonschema:
        jsonschema = _load_jsonschema()
        try:
            jsonschema.Draft202012Validator.check_schema(schema)
        except jsonschema.exceptions.SchemaError as exc:
            findings.append(
                Finding("*", f"{schema_path} is not a valid JSON Schema: {exc.message}")
            )
            schema = None

    # The eval gate's own inputs -- the fragment schema and the skeleton -- are read only when
    # the gate runs: gate 3 leaves it out, so a missing or invalid fragment schema is no
    # verdict on the type there (the full lint reports it).
    fragment_schema = skeleton_text = None
    if eval_gate:
        fragment_schema, fragment_schema_path = load_schema(root, FRAGMENT_SCHEMA_RELPATH)
        if fragment_schema is None:
            findings.append(
                Finding("*", f"eval fragment JSON Schema not found ({FRAGMENT_SCHEMA_RELPATH})")
            )
        elif have_jsonschema:
            jsonschema = _load_jsonschema()
            try:
                jsonschema.Draft202012Validator.check_schema(fragment_schema)
            except jsonschema.exceptions.SchemaError as exc:
                findings.append(
                    Finding(
                        "*", f"{fragment_schema_path} is not a valid JSON Schema: {exc.message}"
                    )
                )
                fragment_schema = None
        try:
            skeleton_text = generate_eval_config.load_skeleton(repo_root)
        except generate_eval_config.GenerateError:
            skeleton_text = None

    if not have_jsonschema:
        # The shape checks need jsonschema (schema_messages, the fragment's schema); every
        # other rule reads the descriptor through the registry and runs as usual.
        schema = fragment_schema = None

    def guarded(label, run):
        """A later pass, run as is with the shape check in place. Without it a malformed
        descriptor can reach code that assumes the shape (an unhashable identity value in
        the cross-type rules): that is one finding naming the pass, never a traceback that
        would exit 1 with no diagnosis. The finding concerns every type, so --verify keeps it."""
        if have_jsonschema:
            return run()
        try:
            return run()
        except Exception as exc:
            return [
                Finding(
                    "*",
                    f"{label} could not be checked without the JSON-Schema shape check: "
                    f"{type(exc).__name__}: {exc}",
                    1,
                    frozenset(names),
                )
            ]

    # Type families first (design §3.2.2): a family's findings are attributed to the family and
    # its members, so a member's --verify keeps them and another type's drops them.
    for family_name in families:
        members = registry.members(family_name)
        owners = frozenset({family_name, *members})
        try:
            family_results = family_findings(
                registry.family(family_name), schema, repo_root, members, have_jsonschema
            )
        except Exception as exc:
            # Like ``guarded`` below, but owned by the family and its members only: a crash in
            # a drop-in family must not fail another type's --verify.
            if have_jsonschema:
                raise
            family_results = [
                Finding(
                    "*",
                    f"type family {family_name!r} could not be checked without the JSON-Schema "
                    f"shape check: {type(exc).__name__}: {exc}",
                    1,
                    owners,
                )
            ]
        for finding in family_results:
            if only is None or only in finding.types:
                findings.append(finding)

    artifact_utils = _load_artifact_utils()
    for desc in registry:
        if only is not None and desc.name != only:
            continue
        findings.extend(
            per_type_findings(
                desc,
                schema,
                repo_root,
                artifact_utils,
                fragment_schema=fragment_schema,
                skeleton_text=skeleton_text,
                eval_sync=eval_sync,
                isolate=not have_jsonschema,
                eval_gate=eval_gate,
            )
        )

    for finding in guarded("data-only roots", lambda: data_only_findings(registry)):
        if only is None or only in finding.types:
            findings.append(finding)

    for finding in guarded("cross-type rules", lambda: cross_type_findings(registry, env)):
        if only is None or only in finding.types:
            findings.append(finding)

    if with_deps:
        assess_dir = DEFAULT_ASSESS_DIR if assess_dir is None else assess_dir
        for finding in guarded(
            "gate 2", lambda: with_deps_findings(registry, assess_dir, repo_root)
        ):
            if only is None or not finding.types or only in finding.types:
                findings.append(finding)

    if only is not None:
        families = [f for f in families if only in registry.members(f)]
    return Report([only] if only is not None else names, findings, warnings, families)


def build_parser():
    parser = argparse.ArgumentParser(
        prog="validate_types.py",
        description="Validate types/<type>/type.yaml descriptors (design §3.3 gates).",
    )
    parser.add_argument("--root", help="descriptor root (default: <repo>/types)")
    parser.add_argument(
        "--extra-roots",
        help=f"additional descriptor roots, {os.pathsep!r}-separated "
        "(default: $RFE_CREATOR_EXTRA_TYPES)",
    )
    parser.add_argument(
        "--with-deps",
        action="store_true",
        help="gate 2: also check pipeline.rubric.path and the scorer agent in the assess checkout",
    )
    parser.add_argument(
        "--assess-dir",
        help=f"assess checkout for --with-deps (default: {DEFAULT_ASSESS_DIR}, relative to cwd)",
    )
    parser.add_argument(
        "--verify",
        action="store_true",
        help="gate 3: validate one type (requires --type), one-line diagnosis",
    )
    parser.add_argument("--type", help="type name for --verify")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    parser.add_argument(
        "--no-eval-sync",
        action="store_true",
        help="skip the committed-eval-config == fresh-render check (generate_eval_config --check)",
    )
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.verify and not args.type:
        parser.error("--verify requires --type T")
    if args.type and not args.verify:
        parser.error("--type is only meaningful with --verify")
    if args.assess_dir and not args.with_deps:
        parser.error("--assess-dir is only meaningful with --with-deps")

    # Same grammar as `type_registry.py --extra-roots` / RFE_CREATOR_EXTRA_TYPES: empty
    # entries dropped ("A:" is one root, not root A plus the cwd); "" is an explicit
    # empty list that switches the env seam off.
    extra_roots = (
        type_registry.parse_extra_roots(args.extra_roots) if args.extra_roots is not None else None
    )
    try:
        report = validate_all(
            root=args.root,
            extra_roots=extra_roots,
            with_deps=args.with_deps,
            assess_dir=args.assess_dir,
            only=args.type if args.verify else None,
            eval_sync=not args.no_eval_sync,
            # Gate 3 runs where the pipeline runs, without the dev dependencies and without
            # the eval tree: it decides on what the pipeline needs and says what it skipped.
            # The full lint stays strict.
            allow_missing_jsonschema=args.verify,
            eval_gate=not args.verify,
        )
    except MissingDependencyError as exc:
        print(f"ERROR *: {exc}", file=sys.stderr)
        return 2

    for warning in report.warnings:
        print(f"WARN *: {warning}", file=sys.stderr)
    if args.json:
        print(json.dumps(report.to_dict(), indent=2))
    elif args.verify:
        note = f" ({SHAPE_CHECK_SKIPPED_SHORT})" if report.warnings else ""
        if report.ok:
            print(f"VERIFY OK: type {args.type!r} passes gate 1{note}")
        else:
            diagnosis = " | ".join(f.message for f in report.findings)
            print(f"VERIFY FAILED: type {args.type!r} — {diagnosis}{note}")
    elif report.ok:
        tail = ""
        if report.families:  # appended only when a type family exists: the plain line is pinned
            tail = f"; {len(report.families)} family(ies) checked: {', '.join(report.families)}"
        print(f"OK: {len(report.types)} type(s) valid: {', '.join(report.types)}{tail}")
    else:
        for line in report.lines():
            print(line)
        print(
            f"validate_types: {len(report.findings)} finding(s) across {len(report.types)} type(s)",
            file=sys.stderr,
        )
    return 0 if report.ok else 1


if __name__ == "__main__":
    sys.exit(main())
