#!/usr/bin/env python3
"""Pipeline state machine for the thin dispatcher.

Phase tracking, config, and transition logic for rfe-auto-fix (every registered
type; the legacy rfe.auto-fix name is a compat shim of it).

Usage:
    python3 scripts/pipeline_state.py init [--type rfe|initiative] [--batch-size N]
                                          [--headless] [--workspace-root DIR]
    python3 scripts/pipeline_state.py get-phase
    python3 scripts/pipeline_state.py set-phase <PHASE>
    python3 scripts/pipeline_state.py get-phase-config
    python3 scripts/pipeline_state.py run-phase
    python3 scripts/pipeline_state.py advance [--dry-run]
    python3 scripts/pipeline_state.py set-wave <IDs>
    python3 scripts/pipeline_state.py next-action
    python3 scripts/pipeline_state.py wait-for-wave   # exit 0 done, 3 re-run, 1 escalation
                                                      # failed; stall guard knobs:
                                                      # PIPELINE_WAVE_STALL_SECS (900, 0 = off),
                                                      # PIPELINE_WAVE_RETRY_CAP (2)
    python3 scripts/pipeline_state.py set key=value ...
    python3 scripts/pipeline_state.py get <key>
    python3 scripts/pipeline_state.py status
    python3 scripts/pipeline_state.py diagnose
    python3 scripts/pipeline_state.py dispatch-context
"""

import argparse
import copy
import glob
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import yaml

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import type_registry

_TYPES = type_registry.load()

STATE_FILE = "tmp/pipeline-state.yaml"
WAVE_IDS_FILE = "tmp/pipeline-wave-ids.txt"
# The resume check's output (skill step 4): the ids this run still has to process.
PROCESS_IDS_FILE = "tmp/pipeline-process-ids.txt"
# The SETUP fail-fast (AISDLC-194): the error prefix of its stubs and the run-level marker that
# outlives them. generate_run_report mirrors both (test-pinned equal) rather than import this
# module.
SETUP_FAILED_PREFIX = "setup_failed:"
SETUP_ERROR_FILE = "tmp/pipeline-setup-error.txt"
# Epoch of the current wave's launch (AISDLC-33): the barrier hands it to check_review_progress
# as --since so a review or assess result written before the launch — a previous reassess
# cycle's late agent — cannot release the wave.
WAVE_LAUNCH_FILE = "tmp/pipeline-wave-launch.txt"
# Epoch at which the current agent phase was entered (AISDLC-33). next-action's wave pre-filter
# and the advance guard decide which ids still need an agent against it: REASSESS_SAVE deletes
# the review and assess result files before REASSESS_ASSESS / REASSESS_REVIEW are entered, so
# any such file older than the entry is a previous cycle's late write and must not count as
# done — otherwise the id is never launched and the phase advances on the stale verdict.
PHASE_ENTRY_FILE = "tmp/pipeline-phase-entry.txt"
# The current wave's full agent list (AISDLC-453): one block per agent with its complete vars,
# overwritten per wave. next-action prints a compact listing (the launch block once, then each
# agent's own lines) so a large wave fits in one tool result; `state.py read-launch` reads the
# full blocks back after a compaction.
LAUNCH_WAVE_FILE = "tmp/pipeline-launch-wave.yaml"
DISPATCH_MARKER = "tmp/.dispatch-marker"

MAX_NEXT_ACTION_ITERATIONS = 50

# ---------- Wave stall guard (docs/wave-stall-guard.md) ----------
#
# A subagent that dies silently never writes its output, so its (poll phase, id) slot stays
# pending and wait-for-wave would be re-run until the CI job timeout. The guard tracks the
# number of terminal slots across invocations (reset-on-progress) and, once a wave has made
# no progress for a full window, either re-dispatches the stuck ids or escalates them through
# the same post-barrier contract a verify_phase failure uses. Both files live under tmp/ and
# are wiped by `state.py clean`.
WAVE_PROGRESS_FILE = "tmp/pipeline-wave-progress.yaml"
STALL_RETRIES_FILE = "tmp/pipeline-stall-retries.yaml"

# No-progress window (seconds) for a retry-eligible wave. Env PIPELINE_WAVE_STALL_SECS; 0 (or a
# negative value) disables the guard and restores the unbounded wait.
DEFAULT_WAVE_STALL_SECS = 900
# Escalate-only waves wait this many windows: escalation is a degradation, and a legitimately
# slow single split or revise agent must not be cut off.
ESCALATE_ONLY_WINDOW_FACTOR = 2
# Re-dispatch budget per (pipeline phase, id) before a stuck id is escalated instead. Env
# PIPELINE_WAVE_RETRY_CAP; 0 escalates on the first stall.
DEFAULT_WAVE_RETRY_CAP = 2

# Block length of one wait-for-wave poll (AISDLC-453 item 2), derived from the Bash budget
# Claude Code applies (BASH_DEFAULT_TIMEOUT_MS, capped by BASH_MAX_TIMEOUT_MS) minus the margin,
# never below the floor; with no usable budget in the environment it is the floor, today's 90.
BARRIER_BLOCK_FLOOR_SECS = 90
BARRIER_BLOCK_MARGIN_SECS = 30

RETRY = "retry"
ESCALATE = "escalate"

# Stall policy per PIPELINE PHASE (not per poll phase). Every agent phase in the phase table
# must be classified here (pinned by tests/test_pipeline_state.py::TestWaveStallPolicy).
#
# retry    — the wave's agents each write ONE output file from inputs they do not modify, so a
#            second dispatch (possibly concurrent with a hung first attempt) rewrites that file
#            and has no other side effect. Stuck ids are left pending, their counter is bumped
#            and wait-for-wave exits 0 so next-action re-derives a wave from the pending ids.
# escalate — the wave's agents mutate or mint artifacts, so a second concurrent agent would
#            double-edit the task file (and its removed-context companion) or mint duplicate
#            children. Never re-dispatched: escalated after ESCALATE_ONLY_WINDOW_FACTOR windows.
WAVE_STALL_POLICY = {
    "FETCH": RETRY,  # fetch-agent: <tasks>/<id>.md (+ companions) from Jira; a re-fetch overwrites
    "ASSESS": RETRY,  # scorer: tmp/rfe-assess/single/<id>.result.md; each dimension: one file
    "REVIEW": RETRY,  # review-agent: <reviews>/<id>-review.md from the assess + dimension files
    "REVISE": ESCALATE,  # revise-agent edits the task file in place and writes removed-context
    "REASSESS_ASSESS": RETRY,  # same scorer, over the revised task file
    "REASSESS_REVIEW": RETRY,  # same review-agent
    "REASSESS_REVISE": ESCALATE,  # same revise-agent
    "SPLIT": ESCALATE,  # split-agent mints child task files and archives the parent (also the
    #                     correction pass: SPLIT_CORRECTION_CHECK routes back to this phase)
    "SPLIT_ASSESS": RETRY,  # split children through the same scorer + dimensions
    "SPLIT_REVIEW": RETRY,  # same review-agent
    "SPLIT_REVISE": ESCALATE,  # same revise-agent
    "SPLIT_REASSESS": RETRY,  # same scorer
    "SPLIT_RE_REVIEW": RETRY,  # same review-agent
}

# The explicit headless marker the type registry reads (type_registry.HEADLESS_MARKER_VARS;
# design §3.5, PR-3 D4). A headless pipeline exports it once, at init and on every state load,
# so each subprocess it launches sees the same predicate the pipeline runs under.
HEADLESS_MARKER_ENV = "RFE_CREATOR_HEADLESS"


# ---------- YAML block-scalar dumper (scoped) ----------


def _str_representer(dumper, data):
    if "\n" in data:
        return dumper.represent_scalar("tag:yaml.org,2002:str", data, style="|")
    return dumper.represent_scalar("tag:yaml.org,2002:str", data)


class _BlockDumper(yaml.Dumper):
    """Dumper that uses | for multi-line strings. Scoped to next-action."""

    pass


_BlockDumper.add_representer(str, _str_representer)

# ---------- Phase enum ----------

PHASES = [
    "BATCH_START",
    "FETCH",
    "SETUP",
    "ASSESS",
    "REVIEW",
    "REVISE",
    "FIXUP",
    "REASSESS_CHECK",
    "REASSESS_SAVE",
    "REASSESS_ASSESS",
    "REASSESS_REVIEW",
    "REASSESS_RESTORE",
    "REASSESS_REVISE",
    "REASSESS_FIXUP",
    "COLLECT",
    "SPLIT",
    "SPLIT_COLLECT",
    "SPLIT_PIPELINE_START",
    "SPLIT_ASSESS",
    "SPLIT_REVIEW",
    "SPLIT_REVISE",
    "SPLIT_FIXUP",
    "SPLIT_SAVE",
    "SPLIT_REASSESS",
    "SPLIT_RE_REVIEW",
    "SPLIT_RESTORE",
    "SPLIT_CORRECTION_CHECK",
    "BATCH_DONE",
    "ERROR_COLLECT",
    "REPORT",
    "DONE",
]

# ---------- Pipeline type config (projected from the registry, PR-5b) ----------

# The Tier-1/2 prompt skeletons are type-invariant since PR-5b: one review prompt directory
# for every type (design §4.2; plan D7 — no descriptor field). The typed fragments reach the
# agents through the launch block (type_registry.launch_vars), the split prompt and the
# dimension files are the typed files themselves (prompt_file).
REVIEW_PROMPTS = ".claude/skills/rfe-review/prompts"
# The post-compaction recovery target names the body DRIVING the run: since PR-5c the one
# generic auto-fix body for every type — the legacy `rfe.auto-fix` name is a shim that reads
# this file and follows it from Step 0 (plan D7).
DISPATCH_SKILL = ".claude/skills/rfe-auto-fix/SKILL.md"
# A descriptor must carry these to get a phase table (a drop-in root may register a partial
# one; it is then refused at `init`, before any state is written — D12).
_PHASE_TABLE_FACTS = (
    "dirs.tasks",
    "dirs.reviews",
    "dirs.originals",
    "pipeline.poll_prefix",
    "pipeline.scorer_agent",
    "pipeline.rubric.path",
    "pipeline.prompts.split_rules",
)
# The stages the phase table launches through the registry: the auto-fix launch block on every
# agent, the review/revise skeletons and the split prompt, and the Phase-1 create barrier. A
# registered type whose pipeline.stages omits one is refused at `init`, before any state is
# written — otherwise _launch_block raises an uncaught ResolveError at the first wave.
ENGINE_STAGES = ("create", "review", "split", "auto-fix")


def _missing_engine_stages(ptype):
    stages = _TYPES.get(ptype).get("pipeline.stages", None) or type_registry.DEFAULT_STAGES
    return [stage for stage in ENGINE_STAGES if stage not in stages]


def _pipeline_type_row(desc):
    """One PIPELINE_TYPES row: the eight descriptor projections plus the two constants."""
    dirs = desc.dirs()
    # Typed prompt files render through Descriptor.launch_path: relative while the working
    # directory carries them (the checkout, or the types/ link the bootstrap makes), absolute
    # only when it does not — the subagent must see one path frame. Skeleton prompts stay
    # relative.
    dims = [
        {
            "name": d["name"],
            "prompt": desc.launch_path(d["prompt"]),
            "blocking": bool(d.get("blocking", True)),
            "condition": d.get("condition"),
            "skip_stub": d.get("skip_stub"),
        }
        for d in desc.get("pipeline.dimensions", None) or []
    ]
    by_name = {d["name"]: d for d in dims}
    return {
        "review_prompts": REVIEW_PROMPTS,
        "split_prompt": desc.launch_path(desc.get("pipeline.prompts.split_rules")),
        "scorer_type": desc.get("pipeline.scorer_agent"),
        "rubric_path": f"{type_registry.CONTEXT_DIR}/{desc.get('pipeline.rubric.path')}",
        "dimensions": dims,
        "feasibility_skill": by_name.get("feasibility", {}).get("prompt"),
        "alignment_skill": by_name.get("alignment", {}).get("prompt"),
        "tasks_dir": dirs["tasks"],
        "reviews_dir": dirs["reviews"],
        "originals_dir": dirs["originals"],
        "dispatch_skill": DISPATCH_SKILL,
        "poll_prefix": desc.get("pipeline.poll_prefix"),
    }


def _has_phase_table_facts(desc):
    return all(desc.get(dotted, None) is not None for dotted in _PHASE_TABLE_FACTS)


def _pipeline_types(registry):
    """The phase table of every registered type that carries the phase-table facts (D12)."""
    return {
        name: _pipeline_type_row(registry.get(name))
        for name in registry.names()
        if _has_phase_table_facts(registry.get(name))
    }


PIPELINE_TYPES = _pipeline_types(_TYPES)


def _launch_block(state):
    """The type's launch block for the auto-fix stage (KEY, value) pairs; cached per type.

    An interactive run that passed ``init --workspace-root`` carries the workspace file's
    ``bindings:`` in the state (``workspace_bindings``): the block then renders the effective
    ``PROJECT`` and ``BINDING_ENV`` (AISDLC-947), so the delegated agents write to the
    workspace's project. That block is never cached — it depends on the state, not the type.
    A headless state, or a headless/CI environment, ignores recorded bindings: the file is an
    interactive trust boundary, whatever a resumed or hand-edited state carries.
    """
    ptype = state.get("type", "rfe")
    workspace = state.get("workspace_bindings")
    if workspace and not type_registry.is_headless(_TYPES.env, state.get("headless", False)):
        # Render against the dispatcher's real environment: neither rfe-auto-fix nor the
        # speedrun that invokes it ever runs a command under a BINDING_ENV prefix (both stop at
        # Step 0 instead and ask for exported variables), so the environment holds only genuine
        # overrides. They outrank the file, so a field they cover is neither rendered from the
        # file nor re-emitted in BINDING_ENV.
        return type_registry.launch_vars(_TYPES.get(ptype), "auto-fix", workspace=workspace)
    if ptype not in _LAUNCH_BLOCKS:
        _LAUNCH_BLOCKS[ptype] = type_registry.launch_vars(_TYPES.get(ptype), "auto-fix")
    return _LAUNCH_BLOCKS[ptype]


_LAUNCH_BLOCKS = {}


def _collect_vars(launch_block, phase_vars, rfe_id):
    """``(launch, phase)`` ``KEY=value`` line lists: the launch block with ``{ID}`` left in, and
    the phase's own values with ``{ID}`` substituted. A key defined twice with two values (a
    dimension shadowing a launch-block line, two dimensions that normalise to one stem) is an
    error, never two lines the agent has to pick between; a phase var that repeats a
    launch-block line verbatim (the assess PROMPT_PATH) is left to the launch block."""
    seen = {}
    for key, value in launch_block:
        if key in seen:
            raise ValueError(f"duplicate launch var(s) for {rfe_id}: {key}")
        seen[key] = value
    launch = [f"{k}={v}" for k, v in launch_block]
    phase = []
    for key, value in phase_vars.items():
        if key in seen:
            if seen[key] != value:
                raise ValueError(f"duplicate launch var(s) for {rfe_id}: {key}")
            continue
        seen[key] = value
        phase.append(f"{key}={value.replace('{ID}', rfe_id)}")
    return launch, phase


def _split_vars(launch_block, phase_vars, rfe_id):
    """``(common, own)`` ``KEY=value`` line lists for the printed listing. ``common`` is the
    launch-block lines with no ``{ID}`` — identical for every agent, printed once per wave, so
    the orchestrator never substitutes anything. ``own`` is the agent's lines: the launch-block
    lines that carry ``{ID}`` rendered with the id, then the phase's own values."""
    launch, phase = _collect_vars(launch_block, phase_vars, rfe_id)
    common = [ln for ln in launch if "{ID}" not in ln]
    own = [ln.replace("{ID}", rfe_id) for ln in launch if "{ID}" in ln] + phase
    return common, own


# The printed launch_wave listing must fit one tool result (issue #247: well under 30,000
# characters); a wave whose listing would not is cut to the ids that do fit, and the rest
# launch in the next wave.
LAUNCH_LISTING_BUDGET = 28_000


def _fit_wave_ids(config, launch_block, wave_ids, phase, state):
    """The leading part of ``wave_ids`` whose printed listing stays within
    ``LAUNCH_LISTING_BUDGET`` characters (at least one id). A parallel companion whose
    condition does not hold for an id is not launched, so it is not counted. The agent listing
    entries hold only the id-bearing launch lines and the phase's own values, so the cost is
    per id; the shared ``common_vars`` block is paid once."""
    agent_configs = [config, *config.get("parallel", [])]
    common = _split_vars(launch_block, config.get("vars", {}), wave_ids[0])[0]
    used = len(
        yaml.dump(
            {
                "action": "launch_wave",
                "phase": phase,
                "message": f"{phase}: wave 999/999 ({len(wave_ids)} IDs)",
                "agents_file": LAUNCH_WAVE_FILE,
                "agent_count": 9999,
                "common_vars": "".join(f"{ln}\n" for ln in common),
                "agents": [],
            },
            Dumper=_BlockDumper,
            default_flow_style=False,
            sort_keys=False,
        )
    )
    for fitted, rfe_id in enumerate(wave_ids):
        entries = []
        for agent_config in agent_configs:
            cond = agent_config.get("condition")
            if cond and not _check_condition(cond, rfe_id, state):
                continue
            entry = {"id": rfe_id}
            if agent_config.get("subagent_type"):
                entry["subagent_type"] = agent_config["subagent_type"]
            entry["prompt_file"] = agent_config["prompt"]
            own = _split_vars(launch_block, agent_config.get("vars", {}), rfe_id)[1]
            entry["vars"] = "".join(f"{ln}\n" for ln in own)
            entries.append(entry)
        used += len(
            yaml.dump(entries, Dumper=_BlockDumper, default_flow_style=False, sort_keys=False)
        )
        if used > LAUNCH_LISTING_BUDGET:
            return wave_ids[: max(1, fitted)]
    return wave_ids


def _count_fitted_waves(config, launch_block, ids, phase, state, nominal):
    """How many waves ``ids`` take when partitioned the way the dispatcher does: repeatedly
    the leading ``nominal`` ids, cut by ``_fit_wave_ids``, until none is left."""
    count, start = 0, 0
    while start < len(ids):
        chunk = ids[start : start + nominal]
        start += len(_fit_wave_ids(config, launch_block, chunk, phase, state))
        count += 1
    return count


def _render_vars(launch_block, phase_vars, rfe_id):
    """``KEY=value`` lines: the launch block, then the phase's values; ``{ID}`` substituted
    (the agent's full vars, as written to the launch-wave file — see ``_collect_vars``)."""
    launch, phase = _collect_vars(launch_block, phase_vars, rfe_id)
    return "\n".join([ln.replace("{ID}", rfe_id) for ln in launch] + phase) + "\n"


# ---------- Conditional parallel agent helpers ----------


def _frontmatter_field(path, field):
    """One frontmatter field of a task file, or None when the file or block is unreadable."""
    if not os.path.exists(path):
        return None
    with open(path) as f:
        content = f.read()
    parts = content.split("---", 2)
    if len(parts) < 3:
        return None
    try:
        fm = yaml.safe_load(parts[1])
    except yaml.YAMLError:
        return None
    return (fm or {}).get(field)


def _check_condition(condition, rfe_id, state):
    """Evaluate a dimension's descriptor condition (pipeline.dimensions[].condition) for one id:
    ``{frontmatter_field, prefix}`` — the task file's field starts with the prefix — or
    ``{context_exists}`` — the path exists. No condition means always."""
    if not condition:
        return True
    if "frontmatter_field" in condition:
        t = PIPELINE_TYPES[state.get("type", "rfe")]
        value = _frontmatter_field(
            os.path.join(t["tasks_dir"], f"{rfe_id}.md"), condition["frontmatter_field"]
        )
        if not (isinstance(value, str) and value.startswith(condition["prefix"])):
            return False
        if condition["frontmatter_field"] != "parent_key":
            return True
        # The workspace rule, for parent_key only (the one field that can also mean "split
        # from"): a value that names a task of this workspace is a split parent (the split
        # skill writes the parent's id into each child's parent_key), not the hierarchy link
        # the condition asks about. Since Initiatives live in RHAISTRAT (2026-10-28) a split
        # parent and an Outcome share the key family, so the prefix alone cannot tell them
        # apart; the skip stub is written for such an id as for any other.
        return not os.path.isfile(os.path.join(t["tasks_dir"], f"{value}.md"))
    if "context_exists" in condition:
        return os.path.exists(condition["context_exists"])
    return True


def _has_rhaistrat_parent(rfe_id, state):
    """The initiative alignment condition, evaluated from the descriptor (kept as a named
    helper for its callers and tests)."""
    t = PIPELINE_TYPES.get(state.get("type", "rfe"))
    if not t:
        return False
    dim = next((d for d in t["dimensions"] if d["name"] == "alignment"), None)
    if not dim or not dim.get("condition"):
        return False
    return _check_condition(dim["condition"], rfe_id, state)


def _write_poll_stub(poll_phase, rfe_id, skip_stub=None):
    """Write a stub completion file for a skipped conditional agent: the dimension's
    descriptor ``skip_stub`` (``result``/``reason``) as the file's frontmatter."""
    from check_review_progress import PHASE_CHECKS

    path = PHASE_CHECKS[poll_phase](rfe_id)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if skip_stub is None:
        skip_stub = next(
            (
                dim.get("skip_stub")
                for row in PIPELINE_TYPES.values()
                for dim in row["dimensions"]
                if f"{row['poll_prefix']}{dim['name']}" == poll_phase
            ),
            None,
        )
    stub = skip_stub or {"result": "not_assessed", "reason": "skipped by pipeline"}
    # A YAML dumper, not f"{k}: {v}" lines: a descriptor reason may contain ": " or a value
    # such as "yes" that bare interpolation would render as broken or retyped YAML.
    body = yaml.safe_dump(dict(stub), sort_keys=False, default_flow_style=False, width=1000)
    with open(path, "w") as f:
        f.write(f"---\n{body}---\n")


# ---------- Phase config (built from pipeline type) ----------


def _build_phase_config(pipeline_type, reassess_cycle=0):
    """Build PHASE_CONFIG for the given pipeline type.

    ``reassess_cycle`` (the state's counter) renders REASSESS_REVISE's ``REVISE_CYCLE``: the
    revise pass a revise agent records as ``auto_revised_cycle`` with its completion flag
    (AISDLC-275). REVISE and SPLIT_REVISE are pass 0."""
    t = PIPELINE_TYPES[pipeline_type]
    pp = t["poll_prefix"]
    vfy = f"python3 scripts/verify_phase.py --type {pipeline_type}"

    def _assess_vars():
        return {
            "KEY": "{ID}",
            "DATA_FILE": "tmp/rfe-assess/single/{ID}.md",
            "RUN_DIR": "tmp/rfe-assess/single",
            "PROMPT_PATH": t["rubric_path"],
        }

    def _review_vars(first_pass):
        v = {
            "FIRST_PASS": first_pass,
            "ID": "{ID}",
            "ASSESS_PATH": "tmp/rfe-assess/single/{ID}.result.md",
        }
        # One <NAME>_PATH per declared dimension — pipeline.dimensions[] only, so a type
        # without a feasibility dimension gets no FEASIBILITY_PATH (D12). A key that a fixed
        # launch-block line or another dimension already defines is refused, never shadowed
        # (gate 1 reports the same collision; type_registry.LAUNCH_KEYS is the shared list).
        collisions = type_registry.dimension_key_collisions(d["name"] for d in t["dimensions"])
        if collisions:
            raise ValueError(
                f"{pipeline_type}: dimension "
                + "; ".join(f"{name!r} {why}" for name, why in collisions)
            )
        for dim in t["dimensions"]:
            var = f"{type_registry.dimension_key(dim['name'])}_PATH"
            if var in v:
                raise ValueError(f"{pipeline_type}: dimension {dim['name']!r} renders {var} twice")
            v[var] = f"{t['reviews_dir']}/{{ID}}-{dim['name']}.md"
        return v

    def _assess_parallel():
        # One companion per declared dimension (absent dimensions are simply not launched —
        # a drop-in type without a feasibility dimension gets a scorer-only wave, D12).
        parallel = []
        for dim in t["dimensions"]:
            entry = {
                "prompt": dim["prompt"],
                "poll_phase": f"{pp}{dim['name']}",
                "vars": {"ID": "{ID}"},
            }
            if dim.get("condition"):
                entry["condition"] = dim["condition"]
                entry["skip_stub"] = dim.get("skip_stub")
            parallel.append(entry)
        return parallel

    fixup_cmd = f"python3 scripts/check_revised.py --batch --type {pipeline_type}"

    return {
        "BATCH_START": {"type": "noop"},
        "FETCH": {
            "type": "agent",
            "prompt": f"{t['review_prompts']}/fetch-agent.md",
            "ids_file": "tmp/pipeline-active-ids.txt",
            "poll_phase": f"{pp}fetch",
            "post_verify": f"{vfy} --phase fetch --ids-file tmp/pipeline-active-ids.txt",
            "vars": {"KEY": "{ID}"},
        },
        "SETUP": {
            "type": "script",
            # Fail-fast first (AISDLC-194): the registry's gate 3 runs at the top of SETUP,
            # before this phase's own bootstrap and before the batch's first scoring wave.
            # Not before everything: the skill's pre-loop bootstrap (step 3) and the FETCH
            # wave precede SETUP, and a pin the bootstrap itself cannot read stops the run
            # there, with the bootstrap's own message and no report. Findings (exit 1) stop
            # the run with the gate's one-line diagnosis -- see _fail_setup; a gate that
            # cannot run (exit 2: a usage error; without jsonschema --verify skips only the
            # JSON-Schema shape check and still decides)
            # is a warning, not a verdict, and the run goes on as before.
            "verify": f"python3 scripts/validate_types.py --verify --type {pipeline_type}",
            # Then run concurrently. Exit codes are logged but do not fail the phase:
            # the previous `a & b & wait` form returned wait's status, which is
            # always 0, so this preserves behaviour. One command per
            # pipeline.context_sources entry (the rubric bootstrap, the architecture fetch);
            # the key is optional, and a type without it keeps the two commands every type
            # ran before (its rubric bootstrap and the default RHOAI architecture fetch).
            "commands": (
                [
                    type_registry.context_source_command(cs)
                    for cs in _TYPES.get(pipeline_type).get("pipeline.context_sources")
                ]
                if _TYPES.get(pipeline_type).get("pipeline.context_sources", None) is not None
                else [
                    f"bash scripts/bootstrap.sh --type {pipeline_type}",
                    type_registry.DEFAULT_ARCH_FETCH,
                ]
            ),
        },
        "ASSESS": {
            "type": "agent",
            "prompt": f"{t['review_prompts']}/assess-agent.md",
            "ids_file": "tmp/pipeline-active-ids.txt",
            "subagent_type": t["scorer_type"],
            "poll_phase": f"{pp}assess",
            "parallel": _assess_parallel(),
            "parallel_timeout": 300,
            "pre_script": "python3 scripts/prep_assess.py {ID}",
            "post_verify": f"{vfy} --phase assess --ids-file tmp/pipeline-active-ids.txt",
            "vars": _assess_vars(),
        },
        "REVIEW": {
            "type": "agent",
            "prompt": f"{t['review_prompts']}/review-agent.md",
            "ids_file": "tmp/pipeline-active-ids.txt",
            "poll_phase": f"{pp}review",
            "post_verify": f"{vfy} --phase review --ids-file tmp/pipeline-active-ids.txt",
            "vars": _review_vars("true"),
        },
        "REVISE": {
            "type": "agent",
            "prompt": f"{t['review_prompts']}/revise-agent.md",
            "ids_file": "tmp/pipeline-revise-ids.txt",
            "poll_phase": f"{pp}revise",
            "vars": {"ID": "{ID}", "REVISE_CYCLE": "0"},
        },
        "FIXUP": {
            "type": "script",
            "command": fixup_cmd,
            "ids_file": "tmp/pipeline-revise-ids.txt",
        },
        # --- Reassess loop ---
        "REASSESS_CHECK": {"type": "noop"},
        "REASSESS_SAVE": {
            "type": "script",
            "command": f"python3 scripts/reassess_save.py --type {pipeline_type}",
        },
        "REASSESS_ASSESS": {
            "type": "agent",
            "prompt": f"{t['review_prompts']}/assess-agent.md",
            "ids_file": "tmp/pipeline-reassess-ids.txt",
            "subagent_type": t["scorer_type"],
            "poll_phase": f"{pp}assess",
            "pre_script": "python3 scripts/prep_assess.py {ID}",
            # NO "parallel" — feasibility NOT re-checked (invariant 4.2/5.4)
            "post_verify": f"{vfy} --phase assess --ids-file tmp/pipeline-reassess-ids.txt",
            "vars": _assess_vars(),
        },
        "REASSESS_REVIEW": {
            "type": "agent",
            "prompt": f"{t['review_prompts']}/review-agent.md",
            "ids_file": "tmp/pipeline-reassess-ids.txt",
            "poll_phase": f"{pp}review",
            "post_verify": f"{vfy} --phase review --ids-file tmp/pipeline-reassess-ids.txt",
            "vars": _review_vars("false"),
        },
        "REASSESS_RESTORE": {
            "type": "script",
            # --keep-state: the state file survives until the COLLECT reconcile re-applies it
            # (AISDLC-33: a review agent's late write after this phase clobbered the restore).
            "command": "python3 scripts/preserve_review_state.py restore --keep-state",
            "ids_file": "tmp/pipeline-reassess-ids.txt",
        },
        "REASSESS_REVISE": {
            "type": "agent",
            "prompt": f"{t['review_prompts']}/revise-agent.md",
            "ids_file": "tmp/pipeline-revise-ids.txt",
            "poll_phase": f"{pp}revise",
            "vars": {"ID": "{ID}", "REVISE_CYCLE": str(reassess_cycle)},
        },
        "REASSESS_FIXUP": {
            "type": "script",
            # --clear-addressed-attention (AISDLC-442): feasibility is not re-run on the
            # revised text (invariant 4.2/5.4), so REASSESS_REVIEW reads the original's
            # feasibility note. A flag the review agent sourced to feasibility on a score
            # dimension is cleared once the revision passes with that dimension at its
            # maximum; every other flag is kept. Here only: at FIXUP / SPLIT_FIXUP the
            # scores still describe the text the flag was raised against. Idempotent, so
            # the loop back through REASSESS_CHECK may run it again.
            "command": f"{fixup_cmd} --clear-addressed-attention",
            # The reassess file, not the revise file. REASSESS_REVIEW recreates
            # every re-reviewed item's review file, which resets auto_revised to
            # the schema default (false); REASSESS_RESTORE then narrows the
            # reassess set through filter_for_revision into
            # tmp/pipeline-revise-ids.txt for REASSESS_REVISE, so an item that
            # PASSED after its revision is absent from that file. Scanning only
            # that subset left exactly those items with auto_revised=false (5 of
            # 5 revised items in the 2026-09-04 initiative eval; most production
            # RFEs with a moved score since April), and submit.py derives the
            # auto-revised Jira label from the flag. preserve_review_state.py
            # restore carries the flag across the re-review as well; this is the
            # diff-based safety net. Pinned by
            # tests/test_pipeline_state.py::TestReassessFixupIds.
            "ids_file": "tmp/pipeline-reassess-ids.txt",
        },
        # --- Collect + Split ---
        "COLLECT": {"type": "noop"},
        "SPLIT": {
            "type": "agent",
            "prompt": t["split_prompt"],
            "ids_file": "tmp/pipeline-split-ids.txt",
            "poll_phase": f"{pp}split",
            "vars": {
                "ID": "{ID}",
                "TASK_FILE": f"{t['tasks_dir']}/{{ID}}.md",
                "REVIEW_FILE": f"{t['reviews_dir']}/{{ID}}-review.md",
            },
        },
        "SPLIT_COLLECT": {
            "type": "script",
            "command": f"python3 scripts/split_collect.py --type {pipeline_type}",
        },
        "SPLIT_PIPELINE_START": {"type": "noop"},
        "SPLIT_ASSESS": {
            "type": "agent",
            "prompt": f"{t['review_prompts']}/assess-agent.md",
            "ids_file": "tmp/pipeline-split-children-ids.txt",
            "subagent_type": t["scorer_type"],
            "poll_phase": f"{pp}assess",
            "pre_script": "python3 scripts/prep_assess.py {ID}",
            "parallel": _assess_parallel(),
            "parallel_timeout": 300,
            "post_verify": f"{vfy} --phase assess --ids-file tmp/pipeline-split-children-ids.txt",
            "vars": _assess_vars(),
        },
        "SPLIT_REVIEW": {
            "type": "agent",
            "prompt": f"{t['review_prompts']}/review-agent.md",
            "ids_file": "tmp/pipeline-split-children-ids.txt",
            "poll_phase": f"{pp}review",
            "post_verify": f"{vfy} --phase review --ids-file tmp/pipeline-split-children-ids.txt",
            "vars": _review_vars("true"),
        },
        "SPLIT_REVISE": {
            "type": "agent",
            "prompt": f"{t['review_prompts']}/revise-agent.md",
            "ids_file": "tmp/pipeline-revise-ids.txt",
            "poll_phase": f"{pp}revise",
            "vars": {"ID": "{ID}", "REVISE_CYCLE": "0"},
        },
        "SPLIT_FIXUP": {
            "type": "script",
            "command": fixup_cmd,
            "ids_file": "tmp/pipeline-revise-ids.txt",
        },
        "SPLIT_SAVE": {
            "type": "script",
            "command": "python3 scripts/preserve_review_state.py save",
            "ids_file": "tmp/pipeline-revise-ids.txt",
        },
        "SPLIT_REASSESS": {
            "type": "agent",
            "prompt": f"{t['review_prompts']}/assess-agent.md",
            "ids_file": "tmp/pipeline-revise-ids.txt",
            "subagent_type": t["scorer_type"],
            "poll_phase": f"{pp}assess",
            "pre_script": "python3 scripts/prep_assess.py {ID}",
            "post_verify": f"{vfy} --phase assess --ids-file tmp/pipeline-revise-ids.txt",
            "vars": _assess_vars(),
        },
        "SPLIT_RE_REVIEW": {
            "type": "agent",
            "prompt": f"{t['review_prompts']}/review-agent.md",
            "ids_file": "tmp/pipeline-revise-ids.txt",
            "poll_phase": f"{pp}review",
            "post_verify": f"{vfy} --phase review --ids-file tmp/pipeline-revise-ids.txt",
            "vars": _review_vars("false"),
        },
        "SPLIT_RESTORE": {
            "type": "script",
            # --keep-state, as REASSESS_RESTORE: the SPLIT_CORRECTION_CHECK reconcile re-applies
            # and removes the state file (AISDLC-33).
            "command": "python3 scripts/preserve_review_state.py restore --keep-state",
            "ids_file": "tmp/pipeline-revise-ids.txt",
        },
        "SPLIT_CORRECTION_CHECK": {"type": "noop"},
        # --- Batch control + retry ---
        "BATCH_DONE": {"type": "noop"},
        "ERROR_COLLECT": {
            "type": "script",
            "command": f"python3 scripts/error_collect.py --type {pipeline_type}",
        },
        # --- Terminal ---
        "REPORT": {
            "type": "script",
            "command": (
                f"python3 scripts/generate_run_report.py --type {pipeline_type}"
                " --start-time {start_time}"
                " --batch-size {batch_size}"
                # This phase runs before submit — nothing is in Jira yet.
                " --report-stage pre_submit"
            ),
        },
    }


def _get_config(state):
    """Get PHASE_CONFIG for the pipeline type in the current state (validated first)."""
    _validate_state_values(state)
    return _build_phase_config(state.get("type", "rfe"), int(state.get("reassess_cycle", 0)))


def _wave_size(state, config):
    """IDs to launch per wave for an agent phase.

    Each ID costs 1 + n_parallel concurrent agents (the main agent plus its
    parallel companions — feasibility, and alignment for initiatives), so
    batch_size is spent as an agent budget rather than an ID count.

    The division rounds UP: flooring strands a partial slot on every batch
    that isn't an exact multiple of the divisor, which is what made small
    batches crawl — a speedrun batch of 5 ran 2 IDs per wave for RFEs and 1
    for initiatives. Rounding up costs at most n_parallel agents over budget
    and keeps a small batch to a single wave more often.
    """
    batch_size = int(state.get("batch_size", 50))
    n_parallel = len(config.get("parallel", []))
    return max(1, -(-batch_size // (1 + n_parallel)))


# ---------- State helpers ----------


def _export_headless_marker(state):
    """Export ``RFE_CREATOR_HEADLESS=1`` into this process when ``state`` says ``headless``.

    Every subprocess the pipeline launches inherits ``os.environ``, so a headless run marks
    itself here — at ``init --headless`` and on every state load — and the registry's
    ``is_headless`` predicate agrees with the pipeline's own flag in every child (design §3.5,
    PR-3 D4: one headless predicate). The state file is authoritative: ``init --headless``
    wrote it, so the marker is set to ``1`` even over a stale or false value the environment
    already carried — a child that saw ``0`` would treat the run as interactive and could
    stall a headless pipeline. A non-headless state exports nothing and never unsets a value.
    """
    if isinstance(state, dict) and state.get("headless"):
        os.environ[HEADLESS_MARKER_ENV] = "1"


def _load_state():
    """Load pipeline state from disk (and export the headless marker for a headless run)."""
    if not os.path.exists(STATE_FILE):
        print(f"State file not found: {STATE_FILE}", file=sys.stderr)
        sys.exit(1)
    with open(STATE_FILE) as f:
        state = yaml.safe_load(f)
    _export_headless_marker(state)
    return state


def _save_state(state):
    """Write pipeline state to disk."""
    os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
    with open(STATE_FILE, "w") as f:
        yaml.dump(state, f, default_flow_style=False, sort_keys=False)


_VALID_ID_RE = re.compile(r"[A-Z][A-Z0-9]*-[0-9]+")  # ASCII only: \d would admit e.g. RHAIRFE-١
_START_TIME_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
_ASCII_DIGITS_RE = re.compile(r"[0-9]+")  # str.isdigit() accepts "²", which int() rejects


def _validate_ids(ids, source=""):
    """Reject any id that is not ``<PREFIX>-<digits>`` before it can reach a shell.

    Every id list the pipeline reads — from ``tmp/*-ids.txt`` files or from a
    decision script's stdout — becomes subprocess arguments, prompt variables,
    or path components (``advance()``, ``cmd_run_phase``, ``_save_originals``),
    so both are argument-injection and path-traversal vectors. The grammar is
    deliberately type-neutral: it accepts every local and Jira id shape the
    pipeline produces (``RFE-001``, ``INIT-004``, ``RHAIRFE-2685``,
    ``RHAISTRAT-9876``) and nothing else. Per-type grammars belong to the type
    registry (design-proposals/work-item-types-unified.md §3.2); this is the floor.
    """
    bad = [i for i in ids if not _VALID_ID_RE.fullmatch(i)]
    if bad:
        where = f" in {source}" if source else ""
        # Show a bounded preview so the failure is diagnosable in a headless log
        # (these files are written by the pipeline itself from Jira keys), but
        # never echo a long line back verbatim.
        preview = [b[:40] + ("…" if len(b) > 40 else "") for b in bad[:5]]
        print(
            f"[validate-ids] rejected {len(bad)} invalid id(s){where}: {preview!r}",
            file=sys.stderr,
        )
        sys.exit(1)
    return ids


def _validate_state_values(state):
    """Reject state values that are formatted into subprocess commands.

    ``cmd_run_phase`` formats ``{start_time}`` and ``{batch_size}`` from
    ``tmp/pipeline-state.yaml`` into the REPORT command, and the phase table is
    selected by ``type``. Commands no longer go through a shell, but a tampered
    value would still become extra argv tokens (``--start-time x --foo``), so the
    three fields ``init`` writes are checked before use. ``reassess_cycle`` is checked
    too: it renders REASSESS_REVISE's ``REVISE_CYCLE`` launch var.
    """
    problems = []
    ptype = state.get("type", "rfe")
    if not isinstance(ptype, str) or ptype not in PIPELINE_TYPES:
        problems.append(f"type={ptype!r} is not one of {sorted(PIPELINE_TYPES)}")
    start_time = state.get("start_time", "")
    if not isinstance(start_time, str) or not _START_TIME_RE.fullmatch(start_time):
        problems.append("start_time is not an ISO-8601 UTC timestamp (YYYY-MM-DDTHH:MM:SSZ)")
    else:
        try:  # the regex checks shape only; reject impossible dates and clock values
            datetime.strptime(start_time, "%Y-%m-%dT%H:%M:%SZ")
        except ValueError:
            problems.append(f"start_time {start_time!r} is not a real date/time")
    batch_size = state.get("batch_size", 50)
    is_int = isinstance(batch_size, int) and not isinstance(batch_size, bool)
    is_digits = isinstance(batch_size, str) and _ASCII_DIGITS_RE.fullmatch(batch_size)
    if not (is_int or is_digits) or int(batch_size) < 1:
        problems.append("batch_size is not a positive integer")
    # Rendered into REASSESS_REVISE's REVISE_CYCLE launch var, which the revise agent pastes
    # into its frontmatter command (AISDLC-275).
    cycle = state.get("reassess_cycle", 0)
    if not isinstance(cycle, int) or isinstance(cycle, bool) or cycle < 0:
        problems.append("reassess_cycle is not a non-negative integer")
    workspace = state.get("workspace_bindings")
    if workspace is not None and not isinstance(workspace, dict):
        problems.append("workspace_bindings is not a mapping")
    if problems:
        print("[validate-state] refusing to run: " + "; ".join(problems), file=sys.stderr)
        sys.exit(1)
    return state


def _read_ids(path):
    """Read IDs from a file, one per line. Invalid ids abort (see _validate_ids)."""
    if not os.path.exists(path):
        return []
    with open(path) as f:
        return _validate_ids([line.strip() for line in f if line.strip()], source=path)


def _write_ids(path, ids):
    """Write IDs to a file, one per line. Validated first: nothing malformed is persisted."""
    _validate_ids(ids, source=path)
    os.makedirs(os.path.dirname(path) or "tmp", exist_ok=True)
    with open(path, "w") as f:
        for id_ in ids:
            f.write(f"{id_}\n")


def _write_wave_launch():
    """Record the launch time of the wave just written to WAVE_IDS_FILE."""
    os.makedirs("tmp", exist_ok=True)
    with open(WAVE_LAUNCH_FILE, "w") as f:
        f.write(f"{_now():.3f}\n")


def _read_wave_launch():
    """The current wave's launch epoch, or None when no launch was recorded."""
    try:
        with open(WAVE_LAUNCH_FILE) as f:
            return float(f.read().strip())
    except (OSError, ValueError):
        return None


def _write_phase_entry(phase):
    """Record that ``phase`` (an agent phase) was entered now."""
    os.makedirs("tmp", exist_ok=True)
    with open(PHASE_ENTRY_FILE, "w") as f:
        f.write(f"{phase}\n{_now():.3f}\n")


def _read_phase_entry(phase):
    """Epoch at which ``phase`` was entered, or None when the record is for another phase
    (or there is none): a repeat next-action for the same phase never re-stamps it."""
    try:
        with open(PHASE_ENTRY_FILE) as f:
            recorded, ts = f.read().split()[:2]
        return float(ts) if recorded == phase else None
    except (OSError, ValueError):
        return None


def _enter_phase(state, next_phase):
    """Move ``state`` to ``next_phase`` and save; stamp the entry time of an agent phase.

    Entering a phase restarts its wave count (``wave_ordinal``, bumped by each launch_wave).
    The state is validated BEFORE anything is saved: a rejected ``set-phase`` (an unregistered
    ``type:``, a stored family name since AISDLC-856) leaves the file as it was.
    """
    config = _get_config(state)
    state["phase"] = next_phase
    state["wave_ordinal"] = 0
    _save_state(state)
    if config.get(next_phase, {}).get("type") == "agent":
        _write_phase_entry(next_phase)


def _write_revise_baseline(ids, pipeline_type):
    """Record each revise id's review write time (AISDLC-45, check_review_progress).

    Written every time tmp/pipeline-revise-ids.txt is written, so the revise slot of the wave
    about to launch is pending until the revise agent has written the review — the re-raised
    auto_revised flag no longer counts as this wave's revision.
    """
    from check_review_progress import REVISE_BASELINE_FILE, revise_baseline_entry

    os.makedirs("tmp", exist_ok=True)
    baseline = {rid: revise_baseline_entry(pipeline_type, rid) for rid in ids}
    with open(REVISE_BASELINE_FILE, "w") as f:
        json.dump(baseline, f, indent=2)


# The state key of the revise pass the pipeline last launched per id (AISDLC-275): REVIEW →
# REVISE records pass 0, REASSESS_RESTORE → REASSESS_REVISE the reassess cycle. Kept across
# batches (BATCH_START drops only its own ids' entries, for the retry batch). submit.py's
# interrupted-revision hold compares a review's auto_revised_cycle, which only the revise
# agent writes, with it: a marker behind the launched pass is a revision cut off after its
# body edit. Per id, not the batch-wide reassess_cycle: an item whose first revision passed
# its re-review is not revised again while others go on to a second pass.
REVISE_PASSES_KEY = "revise_passes"


def _record_revise_passes(state, ids, cycle):
    """Record ``cycle`` as the revise pass launched for each of ``ids`` (saved with the state
    on the phase transition)."""
    passes = state.get(REVISE_PASSES_KEY)
    if not isinstance(passes, dict):
        passes = {}
    for rid in ids:
        passes[rid] = cycle
    state[REVISE_PASSES_KEY] = passes


def _final_reconcile(state, type_flag):
    """The run-level reconcile before REPORT (AISDLC-33): re-apply every kept review state
    over all ids of the run. A review agent can keep writing for minutes after its wave —
    past COLLECT — so the state files are kept once more: submit.py, production's last
    reader, reconciles again at start-up (after the agent process is torn down) and removes
    them. An id the reconcile could not repair gets the registry error stub, not a merged
    error field: the run report treats a review with a generic ``error`` as readable and
    would copy its stale scores. After the reconcile, the content guard
    (``check_revised.py --batch --lower-only``) lowers a set ``auto_revised`` on every task
    whose body still equals its original: a revise agent's last write can land after FIXUP
    (2026-09-21 stage dry run), and the run report must agree with what submit will
    label. Lower-only — raising stays FIXUP's job over the revise ids. The guard is
    best-effort: if it cannot run, REPORT goes ahead with the flags as written and the
    failure is logged with its exit status only."""
    all_ids = _read_ids("tmp/pipeline-all-ids.txt")
    if not all_ids:
        return ""
    out = _run_script(
        f"python3 scripts/reconcile_reviews.py {type_flag} --keep-state"
        f" --cycles {state.get('reassess_cycle', 0)} {' '.join(all_ids)}"
    )
    restored = _parse_line_ids(out, "RESTORED")
    flagged = _parse_line_ids(out, "FLAGGED")
    errored = _parse_line_ids(out, "RECONCILE_ERRORS")
    if errored:
        import verify_phase

        verify_phase.write_error_stubs(
            "review", errored, state.get("type", "rfe"), error="reconcile_failed"
        )
    rc, guard_out = _run_script_soft(
        f"python3 scripts/check_revised.py {type_flag} --batch --lower-only {' '.join(all_ids)}"
    )
    if rc != 0:
        print(
            f"REPORT flag guard: skipped (check_revised.py exit {rc}); flags left as written",
            file=sys.stderr,
        )
        lowered, stale, skipped = [], [], []
    else:
        lowered = _parse_line_ids(guard_out, "LOWERED")
        # Unrevised ids whose leftover removed-context companion the guard deleted.
        stale = _parse_line_ids(guard_out, "STALE_COMPANIONS")
        # Ids the guard could not read or update (per-id isolation; the rest were checked).
        skipped = _parse_line_ids(guard_out, "SKIPPED")
    lines = ""
    if restored or flagged or errored:
        lines += (
            f"REPORT reconcile: restored={len(restored)} flagged={len(flagged)}"
            f" errors={len(errored)}\n"
        )
    if lowered or stale or skipped:
        lines += f"REPORT flag guard: lowered={len(lowered)}"
        if stale:
            lines += f" stale_companions={len(stale)}"
        if skipped:
            lines += f" skipped={len(skipped)}"
        lines += "\n"
    return lines


def _sweep_review_state(ids):
    """Remove leftover ``{ID}-review-state.json`` files before a batch starts.

    Only REASSESS_SAVE / SPLIT_SAVE, which run strictly after BATCH_START for the same ids,
    may write one; a file present here is from an interrupted earlier run or batch and would
    be re-applied by the COLLECT reconcile onto a review it does not belong to.
    """
    from preserve_review_state import state_path

    for rid in ids:
        try:
            path = state_path(rid)
        except Exception:
            continue
        if os.path.exists(path):
            os.remove(path)


def _copy_ids(src, dst):
    """Copy an ID file."""
    os.makedirs(os.path.dirname(dst) or "tmp", exist_ok=True)
    shutil.copy2(src, dst)


def _save_originals(ids, pipeline_type):
    """Save task files to originals dir for IDs that don't have one yet.

    Needed for newly-created items (not fetched from Jira) so that
    check_revised.py --batch can detect whether the revise agent changed
    anything.
    """
    _validate_ids(ids, source="_save_originals")  # ids become path components below
    t = PIPELINE_TYPES[pipeline_type]
    tasks_dir = t["tasks_dir"]
    originals_dir = t["originals_dir"]
    os.makedirs(originals_dir, exist_ok=True)
    for rfe_id in ids:
        orig = os.path.join(originals_dir, f"{rfe_id}.md")
        task = os.path.join(tasks_dir, f"{rfe_id}.md")
        if not os.path.exists(orig) and os.path.exists(task):
            shutil.copy2(task, orig)


def _argv(cmd):
    """Split a command template into an argument list; nothing goes through a shell."""
    return shlex.split(cmd)


def _run_script(cmd):
    """Run a script (given as a string, split with shlex, no shell) and return stdout."""
    result = subprocess.run(_argv(cmd), capture_output=True, text=True)
    if result.returncode != 0:
        print(f"Script failed (exit code {result.returncode})", file=sys.stderr)
        if result.stderr:
            print(result.stderr, file=sys.stderr)
        sys.exit(1)
    return result.stdout.strip()


def _run_script_soft(cmd):
    """Run a best-effort script and return ``(returncode, stdout)``.

    Unlike ``_run_script`` it neither exits on failure nor echoes the child's stderr: a
    frontmatter parse error quotes the offending source line, which can carry issue
    content, and a guard that cannot run must not abort the transition it guards."""
    result = subprocess.run(_argv(cmd), capture_output=True, text=True)
    return result.returncode, result.stdout.strip()


def _ids_from_output(output, source):
    """Whitespace-separated ids printed by a decision script, validated."""
    return _validate_ids(output.split() if output else [], source=source)


def _parse_line_ids(output, prefix):
    """Parse IDs from a KEY=ID1,ID2 output line, validated."""
    for line in output.splitlines():
        if line.startswith(f"{prefix}="):
            val = line.split("=", 1)[1].strip()
            if not val:
                return []
            return _validate_ids(
                [x.strip() for x in val.split(",") if x.strip()], source=f"{prefix}= line"
            )
    return []


# ---------- Transition logic ----------

MAIN_SEQUENCE = ["FETCH", "SETUP", "ASSESS", "REVIEW", "REVISE", "FIXUP"]
REASSESS_SEQUENCE = [
    "REASSESS_SAVE",
    "REASSESS_ASSESS",
    "REASSESS_REVIEW",
    "REASSESS_RESTORE",
    "REASSESS_REVISE",
    "REASSESS_FIXUP",
]
SPLIT_SEQUENCE = [
    "SPLIT_PIPELINE_START",
    "SPLIT_ASSESS",
    "SPLIT_REVIEW",
    "SPLIT_REVISE",
    "SPLIT_FIXUP",
    "SPLIT_SAVE",
    "SPLIT_REASSESS",
    "SPLIT_RE_REVIEW",
    "SPLIT_RESTORE",
    "SPLIT_CORRECTION_CHECK",
]


def _no_batches(state):
    """True when the run has no batch to start: ``total_batches`` is exactly 0 (the
    orchestrator found zero process ids and wrote no batch file). Anything else — a count,
    a negative, a boolean (``set total_batches=false`` stores one), an unparseable value —
    is treated as a batch, so a malformed value fails loudly at its batch file instead of
    passing silently as an idle run."""
    value = state.get("total_batches", 1)
    if isinstance(value, bool):
        return False
    try:
        return int(value) == 0
    except (TypeError, ValueError):
        return False


def advance(state, dry_run=False):
    """Compute and apply the next phase transition.

    Returns (next_phase, summary_line).
    """
    _validate_state_values(state)  # type/start_time/batch_size feed decision-script argv
    phase = state["phase"]
    pipeline_type = state.get("type", "rfe")
    type_flag = f"--type {pipeline_type}"

    # --- BATCH_START: reset counters, populate active IDs ---
    if phase == "BATCH_START":
        if _no_batches(state):
            # The idle run: in JQL mode the fetch selected nothing (nothing new or changed
            # since the last run), so the orchestrator wrote no batch file and set
            # total_batches=0. Starting batch 1 would dead-end at a batch file that does
            # not exist (FileNotFoundError; production 2026-10-04 15:21 and 2026-10-05
            # 03:07, where the orchestrator improvised `set-phase DONE` out of the
            # traceback). Straight to DONE, not through REPORT: the run report is what
            # the results push keys on, and a pre_submit-only report under `latest` is
            # the signature of an aborted run, not of a run that had nothing to do. The
            # completion marker still goes out, as REPORT → DONE would have sent it.
            # Idle is a positive statement, not an absence: the resume check's output
            # must exist (check_resume.py writes it even when it lists nothing, and init
            # removes the previous run's). Without it, "nothing to process" is only an
            # orchestrator that skipped step 4 — fail closed and say what to run.
            if not os.path.exists(PROCESS_IDS_FILE):
                print(
                    f"BATCH_START: total_batches=0 but {PROCESS_IDS_FILE} does not exist."
                    " Run the resume check (skill step 4) before starting the pipeline;"
                    " an empty file there is what makes a run idle.",
                    file=sys.stderr,
                )
                sys.exit(1)
            # total_batches=0 next to ids still to process is the orchestrator
            # contradicting itself; ending the run here would leave them silently
            # unprocessed, with no report to say so. Two signals, because init also
            # writes total_batches=0: the resume check's output, and any batch file —
            # init removes the batch files, so one present now was written for this run
            # by an orchestrator that then skipped `set total_batches=<M>`.
            pending = _read_ids(PROCESS_IDS_FILE)
            batch_files = sorted(glob.glob("tmp/pipeline-batch-*-ids.txt"))
            if pending or batch_files:
                found = []
                if pending:
                    found.append(f"{PROCESS_IDS_FILE} lists {len(pending)} id(s) to process")
                if batch_files:
                    found.append(f"batch file(s) present: {', '.join(batch_files)}")
                print(
                    f"BATCH_START: total_batches=0 but {'; '.join(found)}. Finish skill"
                    " step 4 before starting the pipeline: split the process ids into"
                    " batch files and set total_batches to the batch count (re-run the"
                    " resume check if that file is stale).",
                    file=sys.stderr,
                )
                sys.exit(1)
            if not dry_run and state.get("announce_complete"):
                _run_script("python3 scripts/finish.py")
            return "DONE", "BATCH_START: no items to process → DONE"
        batch = state.get("batch", 0) + 1
        if not dry_run:
            batch_file = f"tmp/pipeline-batch-{batch}-ids.txt"
            if not os.path.exists(batch_file):
                # total_batches says there is a batch, but its file was never written:
                # name the file and the two ways out instead of a bare traceback.
                print(
                    f"BATCH_START: {batch_file} does not exist (total_batches="
                    f"{state.get('total_batches', 1)}). Write the batch files"
                    " (skill step 4), or set total_batches=0 when there is nothing"
                    " to process.",
                    file=sys.stderr,
                )
                sys.exit(1)
            state["batch"] = batch
            state["reassess_cycle"] = 0
            state["correction_cycle"] = 0
            _copy_ids(batch_file, "tmp/pipeline-active-ids.txt")
            active_ids = _read_ids("tmp/pipeline-active-ids.txt")
            _sweep_review_state(active_ids)
            # The batch processes its ids from scratch (the retry batch re-runs ids an
            # earlier batch launched passes for): their launched-pass records start over.
            passes = state.get(REVISE_PASSES_KEY)
            if isinstance(passes, dict):
                for rid in active_ids:
                    passes.pop(rid, None)
        return "FETCH", f"BATCH_START → FETCH: batch={batch}"

    # --- Filter before REVISE phases ---
    if phase == "REVIEW":
        if not dry_run:
            active_ids = _read_ids("tmp/pipeline-active-ids.txt")
            out = _run_script(f"python3 scripts/filter_for_revision.py {' '.join(active_ids)}")
            revise_ids = _ids_from_output(out, "filter_for_revision.py output")
            _write_ids("tmp/pipeline-revise-ids.txt", revise_ids)
            if revise_ids:
                _save_originals(revise_ids, pipeline_type)
            _write_revise_baseline(revise_ids, pipeline_type)
            _record_revise_passes(state, revise_ids, 0)
        return "REVISE", "REVIEW → REVISE"

    if phase == "REASSESS_RESTORE":
        if not dry_run:
            cycle = state.get("reassess_cycle", 0)
            if cycle >= 2:
                # Last cycle: no further revision (it would go unreviewed), but the filter's
                # regression rule must still run — a second revision that scored below
                # before_score becomes autorevise_reject instead of shipping as revise.
                reassess_ids = _read_ids("tmp/pipeline-reassess-ids.txt")
                if reassess_ids:
                    _run_script(f"python3 scripts/filter_for_revision.py {' '.join(reassess_ids)}")
                _write_ids("tmp/pipeline-revise-ids.txt", [])
                _write_revise_baseline([], pipeline_type)
            else:
                reassess_ids = _read_ids("tmp/pipeline-reassess-ids.txt")
                out = _run_script(
                    f"python3 scripts/filter_for_revision.py {' '.join(reassess_ids)}"
                )
                revise_ids = _ids_from_output(out, "filter_for_revision.py output")
                _write_ids("tmp/pipeline-revise-ids.txt", revise_ids)
                if revise_ids:
                    _save_originals(revise_ids, pipeline_type)
                # Taken after REASSESS_RESTORE rewrote the review: the re-raised flag is in
                # the baseline, so only this wave's revise agent can move the slot.
                _write_revise_baseline(revise_ids, pipeline_type)
                _record_revise_passes(state, revise_ids, cycle)
        return "REASSESS_REVISE", "REASSESS_RESTORE → REASSESS_REVISE"

    if phase == "SPLIT_REVIEW":
        if not dry_run:
            child_ids = _read_ids("tmp/pipeline-split-children-ids.txt")
            out = _run_script(f"python3 scripts/filter_for_revision.py {' '.join(child_ids)}")
            revise_ids = _ids_from_output(out, "filter_for_revision.py output")
            _write_ids("tmp/pipeline-revise-ids.txt", revise_ids)
            if revise_ids:
                _save_originals(revise_ids, pipeline_type)
            _write_revise_baseline(revise_ids, pipeline_type)
        return "SPLIT_REVISE", "SPLIT_REVIEW → SPLIT_REVISE"

    # --- SETUP fail-fast (AISDLC-194): the verify gate found the type broken. Every active
    # id carries a setup_failed: stub; go straight to the report so the run says so and
    # nothing is launched, re-scored or submitted on a type that cannot be trusted.
    if phase == "SETUP" and state.get("setup_error"):
        return "REPORT", f"SETUP → REPORT: setup failed ({state['setup_error']})"

    # --- Linear sequences ---
    for seq in [MAIN_SEQUENCE, REASSESS_SEQUENCE, SPLIT_SEQUENCE]:
        if phase in seq[:-1]:
            nxt = seq[seq.index(phase) + 1]
            return nxt, f"{phase} → {nxt}"

    # --- FIXUP → REASSESS_CHECK ---
    if phase == "FIXUP":
        return "REASSESS_CHECK", "FIXUP → REASSESS_CHECK"

    # --- REASSESS_CHECK decision ---
    if phase == "REASSESS_CHECK":
        active_ids = _read_ids("tmp/pipeline-active-ids.txt")
        ids_str = " ".join(active_ids)
        out = _run_script(
            f"python3 scripts/collect_recommendations.py {type_flag} --reassess {ids_str}"
        )
        reassess_ids = _parse_line_ids(out, "REASSESS")
        cycle = state.get("reassess_cycle", 0)
        if reassess_ids and cycle < 2:
            if not dry_run:
                state["reassess_cycle"] = cycle + 1
                _write_ids("tmp/pipeline-reassess-ids.txt", reassess_ids)
            return (
                "REASSESS_SAVE",
                f"REASSESS_CHECK → REASSESS_SAVE: reassess={len(reassess_ids)} cycle={cycle + 1}/2",
            )
        return "COLLECT", "REASSESS_CHECK → COLLECT: no reassess needed"

    # --- REASSESS_FIXUP loops back ---
    if phase == "REASSESS_FIXUP":
        return "REASSESS_CHECK", "REASSESS_FIXUP → REASSESS_CHECK"

    # --- COLLECT decision ---
    if phase == "COLLECT":
        active_ids = _read_ids("tmp/pipeline-active-ids.txt")
        # Reconcile before routing (AISDLC-33): re-apply every saved review state a late
        # agent write may have clobbered since REASSESS_RESTORE, and flag every item still
        # failing now that no further revision can happen in this batch.
        reconcile = ""
        if active_ids and not dry_run:
            out = _run_script(
                f"python3 scripts/reconcile_reviews.py {type_flag} --keep-state"
                f" --cycles {state.get('reassess_cycle', 0)} {' '.join(active_ids)}"
            )
            restored = _parse_line_ids(out, "RESTORED")
            flagged = _parse_line_ids(out, "FLAGGED")
            errored = _parse_line_ids(out, "RECONCILE_ERRORS")
            # An item the reconcile could not repair may still hold a readable but stale
            # review: mark it through the error contract so collect_recommendations routes
            # it to ERRORS (retryable) instead of submitting it on that review.
            for rid in errored:
                _mark_review_or_stub(
                    rid,
                    {
                        "error": "reconcile_failed",
                        "needs_attention": True,
                        "needs_attention_reason": "COLLECT reconcile could not repair this"
                        " review (see the RECONCILE_ERROR line in the run log)",
                    },
                    pipeline_type,
                    "review",
                    error="reconcile_failed",
                )
            if restored or flagged or errored:
                reconcile = (
                    f"COLLECT reconcile: restored={len(restored)} flagged={len(flagged)}"
                    f" errors={len(errored)}\n"
                )
        out = _run_script(
            f"python3 scripts/collect_recommendations.py {type_flag} {' '.join(active_ids)}"
        )
        split_ids = _parse_line_ids(out, "SPLIT")
        # Build summary counts from collect output. RECLASSIFY ids are counted, not routed:
        # like SUBMIT they stay in the active set through BATCH_DONE to REPORT and submit.
        counts = {}
        for key in ("SUBMIT", "SPLIT", "REVISE", "REJECT", "RECLASSIFY", "ERRORS"):
            ids = _parse_line_ids(out, key)
            counts[key.lower()] = len(ids)
        stats = " ".join(f"{k}={v}" for k, v in counts.items())
        if split_ids:
            if not dry_run:
                _write_ids("tmp/pipeline-split-ids.txt", split_ids)
            return ("SPLIT", f"{reconcile}COLLECT complete: {stats}\nCOLLECT → SPLIT")
        return "BATCH_DONE", f"{reconcile}COLLECT complete: {stats}\nCOLLECT → BATCH_DONE"

    # --- SPLIT → SPLIT_COLLECT ---
    if phase == "SPLIT":
        return "SPLIT_COLLECT", "SPLIT → SPLIT_COLLECT"

    # --- SPLIT_COLLECT decision ---
    if phase == "SPLIT_COLLECT":
        child_ids = _read_ids("tmp/pipeline-split-children-ids.txt")
        if child_ids:
            return (
                "SPLIT_PIPELINE_START",
                f"SPLIT_COLLECT → SPLIT_PIPELINE_START: children={len(child_ids)}",
            )
        return ("BATCH_DONE", "SPLIT_COLLECT → BATCH_DONE: no children")

    # --- SPLIT_CORRECTION_CHECK ---
    if phase == "SPLIT_CORRECTION_CHECK":
        child_ids = _read_ids("tmp/pipeline-split-children-ids.txt")
        if child_ids and not dry_run:
            # The children's COLLECT equivalent (AISDLC-33): re-apply kept review state, flag
            # what still fails, before their sizes and recommendations are read.
            _run_script(
                f"python3 scripts/reconcile_reviews.py {type_flag} --keep-state --cycles 1"
                f" {' '.join(child_ids)}"
            )
        if child_ids:
            out = _run_script(
                f"python3 scripts/check_right_sized.py {type_flag} {' '.join(child_ids)}"
            )
            undersized = out.split("RESPLIT=")[1].split() if "RESPLIT=" in out else []
        else:
            undersized = []
        cycle = state.get("correction_cycle", 0)
        if undersized and cycle < 1:
            if not dry_run:
                state["correction_cycle"] = cycle + 1
                _write_ids("tmp/pipeline-split-ids.txt", undersized)
            return (
                "SPLIT",
                f"SPLIT_CORRECTION_CHECK → SPLIT:"
                f" undersized={len(undersized)} correction={cycle + 1}/1",
            )
        return "BATCH_DONE", "SPLIT_CORRECTION_CHECK → BATCH_DONE"

    # --- BATCH_DONE decision ---
    if phase == "BATCH_DONE":
        batch = state.get("batch", 0)
        total = state.get("total_batches", 1)
        retry = state.get("retry_cycle", 0)
        # Batch completion summary
        active_ids = _read_ids("tmp/pipeline-active-ids.txt")
        batch_stats = ""
        if active_ids:
            try:
                out = _run_script(
                    f"python3 scripts/batch_summary.py {type_flag}"
                    f" --counts-only {' '.join(active_ids)}"
                )
                batch_stats = out.strip()
            except Exception:
                pass
        prefix = "Retry batch" if retry > 0 else "Batch"
        summary = f"{prefix} {batch}/{total} complete: {batch_stats}"
        if batch < total:
            return ("BATCH_START", f"{summary}\nBATCH_DONE → BATCH_START")
        if retry < 1:
            all_ids = _read_ids("tmp/pipeline-all-ids.txt")
            if all_ids:
                out = _run_script(
                    f"python3 scripts/collect_recommendations.py {type_flag}"
                    f" --errors {' '.join(all_ids)}"
                )
                error_ids = _parse_line_ids(out, "ERRORS")
                if error_ids:
                    return (
                        "ERROR_COLLECT",
                        f"{summary}\nBATCH_DONE → ERROR_COLLECT: errors={len(error_ids)}",
                    )
        final = _final_reconcile(state, type_flag) if not dry_run else ""
        return "REPORT", f"{summary}\n{final}BATCH_DONE → REPORT"

    # --- ERROR_COLLECT → BATCH_START (or REPORT when nothing is retryable) ---
    if phase == "ERROR_COLLECT":
        retry_ids = _read_ids("tmp/pipeline-retry-ids.txt")
        n = len(retry_ids)
        if n == 0:
            # BATCH_DONE routed here on error-classified reviews, but
            # error_collect.py found none worth retrying (the two checks can
            # disagree — reviews change under them). Starting a retry batch
            # with no IDs dead-ends the machine at a batch file that does not
            # exist, and the run's report never gets generated. Observed in
            # production 2026-08-24 (RHAIFIRST-581).
            final = _final_reconcile(state, type_flag) if not dry_run else ""
            return (
                "REPORT",
                f"ERROR_COLLECT: no retryable errors\n{final}ERROR_COLLECT → REPORT",
            )
        batch = state.get("total_batches", 0)
        return (
            "BATCH_START",
            f"ERROR_COLLECT: retry batch {batch} with {n} error IDs\nERROR_COLLECT → BATCH_START",
        )

    # --- REPORT → DONE (optional announce) ---
    if phase == "REPORT":
        if not dry_run and state.get("announce_complete"):
            _run_script("python3 scripts/finish.py")
        return "DONE", "REPORT → DONE"

    print(f"No transition defined for phase: {phase}", file=sys.stderr)
    sys.exit(1)


# ---------- CLI commands ----------


def cmd_init(args):
    parser = argparse.ArgumentParser(prog="pipeline_state.py init")
    # Registered type names (rfe first) that this script has a phase table for: an unknown
    # --type fails with that list (design §5 rung 1). PIPELINE_TYPES is projected from the
    # registry (PR-5b), so a registered descriptor that carries the phase-table facts gets a
    # table automatically (D12); one that lacks them (a partial drop-in), or one whose
    # pipeline.stages omits a stage the table launches, is refused HERE, before any state is
    # written, rather than by _validate_state_values or _launch_block later.
    parser.add_argument(
        "--type",
        type=type_registry.type_arg(_TYPES),
        choices=[n for n in _TYPES.choices() if n in PIPELINE_TYPES],
        default="rfe",
    )
    parser.add_argument("--batch-size", type=int, default=50)
    parser.add_argument("--headless", action="store_true")
    parser.add_argument("--announce-complete", action="store_true")
    # The directory holding rfe-creator.yaml (AISDLC-947). Honoured in an interactive run only:
    # a headless or CI run ignores the file, as `launch-vars` does.
    parser.add_argument("--workspace-root", default=None)
    opts = parser.parse_args(args)
    missing = _missing_engine_stages(opts.type)
    if missing:
        parser.exit(
            2,
            f"{parser.prog}: error: type {opts.type!r} declares pipeline.stages without "
            f"{', '.join(missing)}; the dispatcher launches every one of "
            f"{', '.join(ENGINE_STAGES)} — add the missing stage(s) to the descriptor's "
            "pipeline.stages or drive the type another way\n",
        )

    os.makedirs("tmp", exist_ok=True)
    # Clean stale artifacts from prior runs. The resume check's output goes too: BATCH_START
    # reads it to tell an idle run from a forgotten `set total_batches`, and a previous
    # run's ids in it (interactive use shares tmp/) would misname that run's ids as pending.
    for f in glob.glob("tmp/pipeline-batch-*-ids.txt"):
        os.remove(f)
    for f in (DISPATCH_MARKER, PROCESS_IDS_FILE, SETUP_ERROR_FILE):
        if os.path.exists(f):
            os.remove(f)
    state = {
        "phase": "INIT",
        "type": opts.type,
        "batch": 0,
        "total_batches": 0,
        "headless": opts.headless,
        "announce_complete": opts.announce_complete,
        "batch_size": opts.batch_size,
        "start_time": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "reassess_cycle": 0,
        "correction_cycle": 0,
        "retry_cycle": 0,
        # Batch slot error_collect allocates for the retry pass. Recorded so a
        # re-run refills that slot instead of allocating a second one.
        "retry_batch": None,
    }
    if opts.workspace_root:
        try:
            registry = copy.copy(_TYPES)
            registry.workspace_root = Path(opts.workspace_root).expanduser()
            registry.headless = opts.headless
            workspace = registry.workspace_bindings()
        except type_registry.RegistryError as exc:
            parser.exit(2, f"{parser.prog}: error: {exc}\n")
        if workspace:
            state["workspace_bindings"] = workspace
    _save_state(state)
    _export_headless_marker(state)
    print(f"Initialized pipeline state: type={opts.type} batch_size={opts.batch_size}")


def cmd_get_phase(args):
    state = _load_state()
    print(state["phase"])


def cmd_set_phase(args):
    if not args or args[0] not in PHASES:
        print(f"Usage: set-phase <PHASE>\nValid phases: {', '.join(PHASES)}", file=sys.stderr)
        sys.exit(1)
    state = _load_state()
    _enter_phase(state, args[0])
    print(args[0])


def cmd_get_phase_config(args):
    state = _load_state()
    phase = state["phase"]
    config = dict(_get_config(state).get(phase, {"type": "noop"}))
    config["phase"] = phase
    config.pop("command", None)
    config.pop("pre_script", None)
    config.pop("post_verify", None)
    config.pop("verify", None)
    if config.get("type") == "script":
        config.pop("ids_file", None)
    if config.get("type") == "agent":
        config["wave_size"] = _wave_size(state, config)
    print(yaml.dump(config, default_flow_style=False, sort_keys=False), end="")


def _run_setup_verify(cmd):
    """Run SETUP's ``verify`` gate. Returns ``(verdict, diagnosis)``: ``("ok", None)``,
    ``("finding", <one line>)`` or ``("unavailable", None)``.

    ``validate_types.py --verify`` exits 0 (one ``OK:`` line), 1 (one ``ERROR <type>:
    <message>`` line per finding) or 2 (a usage error; a missing jsonschema no longer makes
    the gate exit 2 -- --verify skips only the JSON-Schema shape check and still decides on
    the structural rules). 1 is a verdict on the type.
    2, like a gate that cannot be started at all, is reported on stderr and the phase
    continues as it did before the gate was wired (AISDLC-194) -- unless an earlier
    failure of the same run stands, which nothing has disproved (cmd_run_phase keeps it).
    Any other exit (a signal, an interpreter that started and died) is outside the gate's
    contract and is a failure too: no verdict was given, so the type is not known sound.
    """
    try:
        result = subprocess.run(_argv(cmd), capture_output=True, text=True)
    except OSError as exc:
        print(f"[run-phase] SETUP: verify could not run ({exc}); continuing", file=sys.stderr)
        return "unavailable", None
    out = (getattr(result, "stdout", "") or "") + (getattr(result, "stderr", "") or "")
    lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
    if result.returncode == 0:
        print(f"[run-phase] SETUP: verify {lines[0] if lines else 'OK'}")
        return "ok", None
    if result.returncode == 1:
        findings = [ln for ln in lines if ln.startswith("ERROR")] or lines
        return "finding", (findings[0] if findings else f"exit {result.returncode} from: {cmd}")
    if result.returncode == 2:
        print(
            f"[run-phase] SETUP: verify unavailable (exit 2"
            f"{': ' + lines[0] if lines else ''}); continuing",
            file=sys.stderr,
        )
        return "unavailable", None
    return "finding", (
        f"the verify gate did not complete (exit {result.returncode}"
        f"{': ' + lines[0] if lines else ''})"
    )


def _fail_setup(state, diagnosis):
    """Stop the batch before any scoring wave is launched and paid for (FETCH already ran).

    Three records, so no reader depends on another: the finding in the state (advance
    routes SETUP to REPORT on it); the diagnosis in SETUP_ERROR_FILE (the run report reads
    it and marks every id ``failed_reason: setup_failed: ...`` whatever review the id
    carries -- a restored one from an earlier run included -- and names it in
    ``setup_error``); and the registry error stub with that error on the review of every id
    of the run -- the active ids first, then PROCESS_IDS_FILE's later batches, each once, so
    a stale passing review from an earlier run cannot make the next run's resume check skip
    an id -- which is what submit reads (it skips a ``setup_failed:`` review without a Jira
    write) and what keeps a stale review from being published. An id whose stub could not
    be written is named on stderr and in the state; the report still covers it through the
    file. bootstrap_snapshot never counts a failed_reason entry as processed, so the next
    run selects them all again.
    """
    print(f"[run-phase] SETUP: FAILED -- {diagnosis}", file=sys.stderr)
    state["setup_error"] = diagnosis
    # Whole or absent, never truncated: the report and submit read an existing but empty or
    # unreadable marker as a failure whose text was lost, so a half-written one must not exist.
    tmp_marker = f"{SETUP_ERROR_FILE}.tmp"
    with open(tmp_marker, "w") as f:
        f.write(f"{SETUP_FAILED_PREFIX} {diagnosis}\n")
    os.replace(tmp_marker, SETUP_ERROR_FILE)
    # The failure aborts every remaining batch, so the stub covers every id of the run: the
    # active ids first, then the later batches' (each once, in that order).
    ids = list(
        dict.fromkeys(_read_ids("tmp/pipeline-active-ids.txt") + _read_ids(PROCESS_IDS_FILE))
    )
    unwritten = []
    if ids:
        import verify_phase

        unwritten = verify_phase.write_error_stubs(
            "setup",
            ids,
            state.get("type", "rfe"),
            outcome="failed",
            error=f"{SETUP_FAILED_PREFIX} {diagnosis}",
        )
    if unwritten:
        state["setup_unwritten"] = list(unwritten)
        print(
            f"[run-phase] SETUP: no setup_failed stub written for {', '.join(unwritten)};"
            " the run report still carries the diagnosis for them",
            file=sys.stderr,
        )
    _save_state(state)


def _clear_setup_failure(state):
    """A SETUP that passes its gate after an earlier failure in the same run -- an operator
    fixed the descriptor and retried -- must not keep routing to REPORT on the stale
    diagnosis (Qodo on #257). Only a pass clears it: a gate that cannot run disproves
    nothing, so the failure stands (fullsend on #257)."""
    stale = state.pop("setup_error", None) is not None
    stale |= state.pop("setup_unwritten", None) is not None
    if stale:
        _save_state(state)
    try:
        os.remove(SETUP_ERROR_FILE)
    except FileNotFoundError:
        pass


def cmd_run_phase(args):
    """Execute the current script phase's command internally.

    Loads state, resolves the command from PHASE_CONFIG, appends IDs
    from ids_file if configured, and runs the command. The orchestrator
    never sees the underlying script name.
    """
    state = _validate_state_values(_load_state())
    phase = state["phase"]
    config = _get_config(state).get(phase, {"type": "noop"})
    phase_type = config.get("type", "noop")
    if phase_type != "script":
        print(f"run-phase: phase {phase} is type '{phase_type}', not 'script'", file=sys.stderr)
        sys.exit(1)
    if config.get("verify"):
        verdict, diagnosis = _run_setup_verify(config["verify"].format_map(state))
        if verdict == "finding":
            _fail_setup(state, diagnosis)
            with open(DISPATCH_MARKER, "w") as f:
                f.write(phase)
            return
        if verdict == "ok":
            _clear_setup_failure(state)
        elif state.get("setup_error"):
            # The gate could not run and an earlier failure of this run stands: nothing has
            # shown the type sound since, so the batch still stops here (fail closed).
            print(
                f"[run-phase] {phase}: verify unavailable and the earlier failure stands --"
                f" {state['setup_error']}",
                file=sys.stderr,
            )
            with open(DISPATCH_MARKER, "w") as f:
                f.write(phase)
            return
    if config.get("commands"):
        # Concurrent commands (SETUP). See the phase config for why exit codes
        # are logged rather than fatal.
        print(f"[run-phase] {phase}")
        procs = [(c, subprocess.Popen(_argv(c.format_map(state)))) for c in config["commands"]]
        for c, proc in procs:
            rc = proc.wait()
            if rc != 0:
                print(f"[run-phase] {phase}: exit {rc} from: {c}", file=sys.stderr)
        with open(DISPATCH_MARKER, "w") as f:
            f.write(phase)
        return
    argv = _argv(config["command"].format_map(state))
    if config.get("ids_file"):
        ids = _read_ids(config["ids_file"])
        if ids:
            argv += ids
        else:
            print(f"[run-phase] {phase}: no IDs, skipping")
            # Write dispatch marker and return — nothing to do
            with open(DISPATCH_MARKER, "w") as f:
                f.write(phase)
            return
    print(f"[run-phase] {phase}")
    result = subprocess.run(argv)
    if result.returncode != 0:
        sys.exit(result.returncode)
    # Write dispatch marker — advance checks this for script phases
    with open(DISPATCH_MARKER, "w") as f:
        f.write(phase)


def cmd_set_wave(args):
    """Write the current wave's IDs to the wave file.

    Called before launching agents for a wave so the wait command
    can use --id-file without the caller passing IDs.
    """
    if not args:
        print("Usage: set-wave ID1 ID2 ...", file=sys.stderr)
        sys.exit(1)
    _write_ids(WAVE_IDS_FILE, args)
    _write_wave_launch()
    _clear_wave_progress()  # a new wave starts a fresh stall window (see cmd_next_action)
    print(f"Wave: {len(args)} IDs")


def cmd_next_action(args):
    """Compute and return the next action for the dispatch loop.

    Chains through noop phases and completed script phases internally,
    returning only when the LLM needs to act: launch_wave, run_script,
    or done.
    """
    import check_review_progress as crp
    from check_review_progress import check_id

    state = _load_state()
    phase = state["phase"]

    if phase == "DONE":
        print(
            yaml.dump(
                {"action": "done", "message": "Pipeline complete"},
                default_flow_style=False,
                sort_keys=False,
            ),
            end="",
        )
        return

    if phase not in PHASES:
        print(
            f"next-action: phase '{phase}' is not dispatchable."
            " Run init and set-phase BATCH_START first.",
            file=sys.stderr,
        )
        sys.exit(1)

    phase_config = _get_config(state)
    for _ in range(MAX_NEXT_ACTION_ITERATIONS):
        phase = state["phase"]
        config = phase_config.get(phase, {"type": "noop"})
        phase_type = config.get("type", "noop")

        # --- DONE ---
        if phase == "DONE":
            print(
                yaml.dump(
                    {"action": "done", "message": "Pipeline complete"},
                    default_flow_style=False,
                    sort_keys=False,
                ),
                end="",
            )
            return

        # --- Noop: advance and loop ---
        if phase_type == "noop":
            next_phase, summary = advance(state)
            _enter_phase(state, next_phase)
            print(summary, file=sys.stderr)
            continue

        # --- Script: check dispatch marker ---
        if phase_type == "script":
            if os.path.exists(DISPATCH_MARKER):
                with open(DISPATCH_MARKER) as f:
                    marker_phase = f.read().strip()
                if marker_phase == phase:
                    # Script already ran — advance past it
                    os.remove(DISPATCH_MARKER)
                    next_phase, summary = advance(state)
                    _enter_phase(state, next_phase)
                    print(summary, file=sys.stderr)
                    continue
                else:
                    # Stale marker from a different phase — remove it
                    os.remove(DISPATCH_MARKER)
            # No marker (or stale removed) — tell LLM to run the script
            print(
                yaml.dump(
                    {"action": "run_script", "phase": phase, "message": f"{phase}: run-phase"},
                    default_flow_style=False,
                    sort_keys=False,
                ),
                end="",
            )
            return

        # --- Agent: compute next wave ---
        if phase_type == "agent":
            ids_file = config.get("ids_file", "")
            all_ids = _read_ids(ids_file)
            poll_phase = config.get("poll_phase", "")

            # Build list of all phases to check (main + parallel)
            phases_to_check = [poll_phase] if poll_phase else []
            for p in config.get("parallel", []):
                if p.get("poll_phase"):
                    phases_to_check.append(p["poll_phase"])

            # Pre-filter: keep only IDs where ANY phase is still pending. Assess/review files
            # older than this phase's entry are stale (AISDLC-33) and keep their id in the wave.
            crp.set_wave_launch(_read_phase_entry(phase))
            remaining = []
            for rfe_id in all_ids:
                for pphase in phases_to_check:
                    if check_id(pphase, rfe_id) == "pending":
                        remaining.append(rfe_id)
                        break

            if not remaining:
                # All done — run post_verify if set, then advance
                if config.get("post_verify"):
                    _run_script(config["post_verify"])
                next_phase, summary = advance(state)
                _enter_phase(state, next_phase)
                print(summary, file=sys.stderr)
                continue

            wave_size = _wave_size(state, config)

            launch_block = _launch_block(state)
            wave_ids = remaining[:wave_size]
            fitted_ids = _fit_wave_ids(config, launch_block, wave_ids, phase, state)
            if len(fitted_ids) < len(wave_ids):
                wave_ids = fitted_ids
            # Waves are counted as they are generated, not derived from a divisor: a wave cut
            # to fit the listing budget is shorter than the nominal size, so a divisor would
            # shift or restart the numbering on the next call. The same pending wave listed
            # again (after a compaction, say) keeps its number. The total is this wave plus
            # the waves the remaining ids take under the dispatcher's own partition.
            ordinal = int(state.get("wave_ordinal", 0))
            relisted = ordinal > 0 and _read_ids(WAVE_IDS_FILE) == wave_ids
            wave_num = ordinal if relisted else ordinal + 1
            total_waves = wave_num + _count_fitted_waves(
                config, launch_block, remaining[len(wave_ids) :], phase, state, wave_size
            )

            # Run pre_script for each ID in the wave
            if config.get("pre_script"):
                for rfe_id in wave_ids:
                    cmd = config["pre_script"].replace("{ID}", rfe_id)
                    _run_script(cmd)

            # Write wave IDs. Writing a wave also drops the stall guard's progress tracker:
            # the previous barrier may never have observed exit 0 (an orchestrator that ran
            # next-action instead of re-running wait-for-wave leaves the tracker behind), and
            # a later wave over the same phase and ids — the retry batch, the next reassess
            # cycle — would otherwise inherit its deadline and be declared stalled on its
            # first poll.
            _write_ids(WAVE_IDS_FILE, wave_ids)
            _write_wave_launch()
            _clear_wave_progress()
            # Saved only now that the wave exists: a pre_script failure above leaves the
            # ordinal alone, so the retry gets the same number.
            state["wave_ordinal"] = wave_num
            _save_state(state)

            # Build agent entries. Every agent's vars are the type's launch block (the typed
            # literals the skeletons and typed files read — design §8.3, PR-5b) followed by
            # the phase's own values, with {ID} substituted throughout. The full blocks go to
            # LAUNCH_WAVE_FILE; the printed listing carries the launch-block lines that do not
            # depend on the id once (common_vars, no placeholder) and each agent's own lines
            # (the id-bearing launch lines, rendered, then the phase's), so a 50-agent wave
            # fits in one tool result (AISDLC-453) and the orchestrator substitutes nothing.
            agents, listing, common = [], [], []

            def add_agent(agent_config, rfe_id):
                common[:], own = _split_vars(launch_block, agent_config.get("vars", {}), rfe_id)
                full, short = {"id": rfe_id}, {"id": rfe_id}
                for entry in (full, short):
                    if agent_config.get("subagent_type"):
                        entry["subagent_type"] = agent_config["subagent_type"]
                    entry["prompt_file"] = agent_config["prompt"]
                full["vars"] = _render_vars(launch_block, agent_config.get("vars", {}), rfe_id)
                short["vars"] = "".join(f"{ln}\n" for ln in own)
                agents.append(full)
                listing.append(short)

            for rfe_id in wave_ids:
                # Main agent
                add_agent(config, rfe_id)

                # Parallel agents
                for par in config.get("parallel", []):
                    cond = par.get("condition")
                    if cond and not _check_condition(cond, rfe_id, state):
                        if par.get("poll_phase"):
                            _write_poll_stub(par["poll_phase"], rfe_id, par.get("skip_stub"))
                        continue
                    add_agent(par, rfe_id)

            msg = f"{phase}: wave {wave_num}/{total_waves} ({len(wave_ids)} IDs)"
            os.makedirs(os.path.dirname(LAUNCH_WAVE_FILE), exist_ok=True)
            with open(LAUNCH_WAVE_FILE, "w") as f:
                yaml.dump(
                    {"phase": phase, "message": msg, "agent_count": len(agents), "agents": agents},
                    f,
                    Dumper=_BlockDumper,
                    default_flow_style=False,
                    sort_keys=False,
                )
            output = {
                "action": "launch_wave",
                "phase": phase,
                "message": msg,
                "agents_file": LAUNCH_WAVE_FILE,
                "agent_count": len(agents),
                "common_vars": "".join(f"{ln}\n" for ln in common),
                "agents": listing,
            }
            print(
                yaml.dump(output, Dumper=_BlockDumper, default_flow_style=False, sort_keys=False),
                end="",
            )
            return

    # Safety: should never reach here
    print(
        f"next-action: exceeded {MAX_NEXT_ACTION_ITERATIONS} iterations at phase {state['phase']}",
        file=sys.stderr,
    )
    sys.exit(1)


# ---------- Wave stall guard ----------


def _now():
    """Wall clock (the tracker persists across processes, so monotonic time cannot be used)."""
    return time.time()


def _env_int(var, default):
    raw = os.environ.get(var)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw)
    except ValueError:
        print(
            f"wait-for-wave: ignoring {var}={raw!r} (not an integer), using {default}",
            file=sys.stderr,
        )
        return default


def _wave_stall_secs():
    return max(0, _env_int("PIPELINE_WAVE_STALL_SECS", DEFAULT_WAVE_STALL_SECS))


def _wave_retry_cap():
    return max(0, _env_int("PIPELINE_WAVE_RETRY_CAP", DEFAULT_WAVE_RETRY_CAP))


def _stall_window(policy):
    """No-progress window in seconds for a wave under ``policy``; 0 when the guard is off."""
    secs = _wave_stall_secs()
    if secs <= 0:
        return 0
    return secs if policy == RETRY else secs * ESCALATE_ONLY_WINDOW_FACTOR


def _env_budget_secs(var):
    """Whole seconds of a Claude Code Bash budget variable (milliseconds), or None when the
    variable is unset, malformed or non-positive. Silent: an unusable budget falls back to the
    floor without changing the barrier's output."""
    raw = os.environ.get(var)
    if raw is None:
        return None
    raw = raw.strip()
    if not _ASCII_DIGITS_RE.fullmatch(raw):
        return None  # int() alone would accept "6_00000" and non-ASCII digits
    try:
        ms = int(raw)
    except ValueError:
        return None  # a digit string past the interpreter's int-conversion limit
    if ms <= 0:
        return None
    return ms // 1000


def _barrier_block_secs():
    """Seconds one wait-for-wave poll may block (the ``--max-wait`` of check_review_progress).

    BASH_DEFAULT_TIMEOUT_MS minus BARRIER_BLOCK_MARGIN_SECS, so the poll returns before the
    Bash call is killed; capped by BASH_MAX_TIMEOUT_MS minus the same margin when that is set
    and smaller; never below BARRIER_BLOCK_FLOOR_SECS. Unset, malformed or non-positive
    BASH_DEFAULT_TIMEOUT_MS gives the floor (90). Assumes the barrier is called with the
    default budget, as the skill's command line (no ``timeout``) implies; the telemetry does
    not record the Bash ``timeout`` parameter.
    """
    default = _env_budget_secs("BASH_DEFAULT_TIMEOUT_MS")
    if default is None:
        return BARRIER_BLOCK_FLOOR_SECS
    block = default - BARRIER_BLOCK_MARGIN_SECS
    cap = _env_budget_secs("BASH_MAX_TIMEOUT_MS")
    if cap is not None:
        block = min(block, cap - BARRIER_BLOCK_MARGIN_SECS)
    return max(BARRIER_BLOCK_FLOOR_SECS, block)


def _wave_poll_phases(config):
    """The poll phases a wave barrier watches: the phase's own plus its parallel agents'."""
    phases = [config["poll_phase"]] if config.get("poll_phase") else []
    for p in config.get("parallel", []) or []:
        if p.get("poll_phase"):
            phases.append(p["poll_phase"])
    return phases


def _terminal_slots(poll_phases, ids):
    """Number of (poll phase, id) slots no longer pending — the wave's progress metric."""
    from check_review_progress import check_id

    return sum(1 for ph in poll_phases for rid in ids if check_id(ph, rid) != "pending")


def _stuck_ids(poll_phases, ids):
    """id -> its still-pending poll phases, in wave order, for the ids that have any."""
    from check_review_progress import check_id

    stuck = {}
    for rid in ids:
        pending = [ph for ph in poll_phases if check_id(ph, rid) == "pending"]
        if pending:
            stuck[rid] = pending
    return stuck


def _read_yaml_file(path):
    if not os.path.exists(path):
        return None
    try:
        with open(path) as f:
            return yaml.safe_load(f)
    except Exception:
        return None


def _write_yaml_file(path, data, **dump_kwargs):
    os.makedirs(os.path.dirname(path) or "tmp", exist_ok=True)
    with open(path, "w") as f:
        yaml.dump(data, f, default_flow_style=False, **dump_kwargs)


def _read_wave_progress():
    prog = _read_yaml_file(WAVE_PROGRESS_FILE)
    return prog if isinstance(prog, dict) else None


def _write_wave_progress(prog):
    _write_yaml_file(WAVE_PROGRESS_FILE, prog, sort_keys=False)


def _clear_wave_progress():
    try:
        os.remove(WAVE_PROGRESS_FILE)
    except OSError:
        pass


def _read_stall_retries():
    """Per (phase, id) retry counters, normalized: only a non-negative non-bool int counts;
    a missing, null, string, float, bool or negative value (a hand-edited or truncated file)
    reads as 0, so a stalled wave can never fail on ``None < cap`` and a bogus value cannot
    buy or deny a retry."""
    counts = _read_yaml_file(STALL_RETRIES_FILE)
    if not isinstance(counts, dict):
        return {}
    clean = {}
    for key, value in counts.items():
        if not isinstance(key, str):
            continue
        ok = isinstance(value, int) and not isinstance(value, bool) and value >= 0
        clean[key] = value if ok else 0
    return clean


def _write_stall_retries(counts):
    _write_yaml_file(STALL_RETRIES_FILE, counts, sort_keys=True)


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _track_wave_progress(sig, phase, done_now):
    """Record the wave's terminal-slot count and when it last grew (reset-on-progress).

    Keyed by a signature of the wave so a new wave starts a fresh window; the deadline resets
    whenever the count of terminal slots increases, never on a poll that merely returned.
    A record for the current wave without a usable ``last_progress_ts`` (key missing, null, or
    not a number: a hand-edited or truncated file) is treated as absent and replaced by a
    fresh record, so the caller never reads a timestamp that is not there; a ``done`` that is
    not an integer is normalized to 0, which at worst resets the deadline once.
    """
    prog = _read_wave_progress()
    now = _now()
    if not prog or prog.get("sig") != sig or not _is_number(prog.get("last_progress_ts")):
        prog = {"sig": sig, "phase": phase, "last_progress_ts": now, "done": done_now}
    else:
        done = prog.get("done")
        prog["done"] = done if isinstance(done, int) and not isinstance(done, bool) else 0
        if done_now > prog["done"]:
            prog["last_progress_ts"], prog["done"] = now, done_now
    _write_wave_progress(prog)
    return prog


def _stall_reason(phase, idle, window):
    return (
        f"wave stalled in {phase}: no agent reached a terminal state for {int(idle)}s"
        f" (window {window}s); the subagent produced no output"
    )


def _mark_review_or_stub(rid, updates, pipeline_type, base, error, failures=None):
    """Merge ``updates`` into ``rid``'s review, or write the registry error stub carrying ``error``.

    The stub is the fallback when there is no review to update or the review is one the
    schema rejects (a hand-written or half-written file). Escalation must never raise: it
    runs before the wave and ids files are rewritten, so an exception here would turn the
    bounded barrier into a crash loop in which every re-run repeats the 90s poll and the same
    traceback. Returns True when a marker is on disk (the merge succeeded, or the stub writer
    reported no unwritten id) and False when neither writer could produce one; in that case
    the writer's reason, when it gave one, is recorded in ``failures[rid]``. The caller must
    not retire an id this returns False for: with no marker, error_collect would never
    retry it and the run report would show it failed for no reason.
    """
    import verify_phase
    from artifact_utils import update_frontmatter

    review_path = f"{_TYPES.get(pipeline_type).dirs()['reviews']}/{rid}-review.md"
    if os.path.exists(review_path):
        try:
            update_frontmatter(review_path, updates, f"{pipeline_type}-review")
            return True
        except Exception as exc:
            detail = " ".join(str(exc).split())
            print(
                f"wait-for-wave: could not mark {rid}'s review ({detail}); replacing it with"
                f" the {base} error stub (error={error})",
                file=sys.stderr,
            )
    unwritten = verify_phase.write_error_stubs(
        base, [rid], pipeline_type, error=error, failures=failures
    )
    return rid not in (unwritten or [])


def _mark_revise_stalled(ids, pipeline_type):
    """Revise escalation: the review keeps its real score and recommendation and gains the
    retryable ``revise_stalled`` error; ``auto_revised`` is left as it is (no revision is
    claimed). error_collect restores the task file from its original before the retry, which
    also undoes anything a half-finished revise agent may have written.
    Returns ``(error, failures)``: the marker's name for the operator line and ``id ->
    reason`` (reason may be None) for the ids no marker could be written for."""
    error = "revise_stalled"
    updates = {
        "error": error,
        "needs_attention": True,
        "needs_attention_reason": f"Agent failed: {error}",
    }
    failures = {}
    for rid in ids:
        if not _mark_review_or_stub(rid, updates, pipeline_type, "revise", error, failures):
            failures.setdefault(rid, None)
    return error, failures


def _mark_split_not_attempted(ids, pipeline_type, reason):
    """Split escalation: the non-retryable ``split_not_attempted:`` class submit.py already
    records for parents a split pass skipped (error_collect keeps it out of the retry batch,
    generate_run_report counts it failed, not split), plus the ``no-split`` status file that
    makes the split slot terminal and routes the parent to the safe R8 branch of
    split_collect if anything reads it. ``needs_attention`` is set because, unlike
    submit.py's own not-attempted path (which exits before Phase 2), a parent escalated here
    is still ``status: Ready`` with no children and reaches Phase 2 as a regular item: the
    flag is what gets it the needs-attention label and comment instead of a silent
    label-only disposal. Nothing else is created or cleaned up: the agent may still be
    alive, so a cleanup here would race it.
    The review marker comes first and the status file only once it is on disk: a parent no
    marker could be written for stays in the wave (see _escalate_stuck), and a status file
    would make its slot terminal and let the next poll release it with no error recorded.
    Returns ``("split_not_attempted", failures)`` like _mark_revise_stalled."""
    error = f"split_not_attempted: {reason}"
    updates = {
        "error": error,
        "needs_attention": True,
        "needs_attention_reason": f"Agent failed: {error}",
    }
    reviews_dir = _TYPES.get(pipeline_type).dirs()["reviews"]
    failures = {}
    for rid in ids:
        if not _mark_review_or_stub(rid, updates, pipeline_type, "split", error, failures):
            failures.setdefault(rid, None)
            continue
        try:
            _write_yaml_file(
                f"{reviews_dir}/{rid}-split-status.yaml",
                {"status": "failed", "action": "no-split", "reason": error},
                sort_keys=False,
            )
        except OSError as exc:
            # The review marker is the record; the status file only serves a consumer that
            # re-reads the parent, so its loss is reported, not treated as an escalation failure.
            print(
                f"wait-for-wave: could not write {rid}'s no-split status file"
                f" ({type(exc).__name__}: {exc}); the review marker stands",
                file=sys.stderr,
            )
    return "split_not_attempted", failures


def _escalate_stuck(state, phase, config, wave_ids, stuck, idle, window):
    """Escalate ``stuck`` ids through the post-barrier failure contract and release their slots.

    fetch / assess / review-class waves get the registry error-stub review (the exact shape a
    verify_phase failure writes, with ``<phase base>_stalled`` naming the agent that died: the
    stuck poll phase minus the type's ``poll_prefix``, so ``assess_stalled`` for ``assess`` and
    ``initiative-assess`` alike); revise and split waves get the truthful terminal marking their
    consumers already handle.
    The ids whose marker is on disk are then removed from the wave file and from the phase's
    ids file, exactly as verify_phase drops a failed id: the barrier releases, next-action
    does not re-dispatch them, post_verify runs on the remaining ids and ERROR_COLLECT picks
    the error up at BATCH_DONE. An id no marker could be written for is left in both files:
    retiring it would make it vanish from every consumer (collect_recommendations --errors,
    error_collect, the run report) with no trace, so the caller reports it and exits 1
    instead. No assess result, dimension file or fetch output is ever fabricated.
    Returns ``(marker, unrecorded)``: a short description of the marker for the operator
    line, and ``id -> reason`` (reason may be None) for the ids left in place.
    """
    import verify_phase

    pipeline_type = state.get("type", "rfe")
    prefix = PIPELINE_TYPES[pipeline_type]["poll_prefix"]
    base = config["poll_phase"][len(prefix) :]
    ids = list(stuck)
    if base == "split":
        marker, unrecorded = _mark_split_not_attempted(
            ids, pipeline_type, _stall_reason(phase, idle, window)
        )
        marker += " error + no-split status file"
    elif base == "revise":
        marker, unrecorded = _mark_revise_stalled(ids, pipeline_type)
        marker += " error (auto_revised untouched)"
    else:
        errors, unrecorded = [], {}
        for rid in ids:
            stuck_base = stuck[rid][0][len(prefix) :]  # the first agent that never finished
            unwritten = verify_phase.write_error_stubs(
                stuck_base, [rid], pipeline_type, outcome="stalled", failures=unrecorded
            )
            if rid in (unwritten or []):
                unrecorded.setdefault(rid, None)
            else:
                errors.append(f"{stuck_base}_stalled")
        marker = "+".join(sorted(set(errors))) + " error-stub review"
    recorded = {i for i in ids if i not in unrecorded}
    _write_ids(WAVE_IDS_FILE, [i for i in wave_ids if i not in recorded])
    ids_file = config.get("ids_file")
    dropped_from = "the wave"
    if ids_file:
        _write_ids(ids_file, [i for i in _read_ids(ids_file) if i not in recorded])
        dropped_from += f" and {ids_file}"
    return f"{marker}, removed from {dropped_from}", unrecorded


def _handle_stall(state, phase, config, poll_phases, wave_ids, policy, window, idle):
    """A wave made no progress for a full window: re-dispatch or escalate every stuck id.

    Under the retry policy a stuck id below the per (phase, id) cap is left pending with its
    counter bumped — the caller exits 0, the orchestrator runs next-action, and next-action
    re-derives a wave from the still-pending ids and launches them again. Ids at the cap, and
    every stuck id of an escalate-only phase, go through ``_escalate_stuck``. The progress
    tracker is cleared so the next barrier starts a fresh window. One stderr line reports it.
    """
    stuck = _stuck_ids(poll_phases, wave_ids)
    cap = _wave_retry_cap()
    counts = _read_stall_retries()
    retried, escalated = [], {}
    for rid, pending in stuck.items():
        key = f"{phase}:{rid}"
        if policy == RETRY and counts.get(key, 0) < cap:
            counts[key] = counts.get(key, 0) + 1
            retried.append((rid, counts[key]))
        else:
            escalated[rid] = pending
    if retried:
        _write_stall_retries(counts)
    marker, unrecorded = None, {}
    if escalated:
        marker, unrecorded = _escalate_stuck(
            state, phase, config, wave_ids, escalated, idle, window
        )
    _clear_wave_progress()

    parts = []
    if retried:
        parts.append(
            "re-dispatching " + ", ".join(f"{rid} (attempt {n}/{cap})" for rid, n in retried)
        )
    if escalated:
        why = f" (retry cap {cap} reached)" if policy == RETRY else ""
        recorded = [rid for rid in escalated if rid not in unrecorded]
        if recorded:
            parts.append(f"escalating {', '.join(recorded)}{why} -> {marker}")
        if unrecorded:
            parts.append(f"escalation FAILED for {', '.join(unrecorded)}{why} (see next line)")
    if not parts:
        parts.append("nothing pending any more")
    label = "retry" if policy == RETRY else "escalate-only"
    print(
        f"wait-for-wave: STALL in {phase} ({'+'.join(poll_phases)}): no wave slot reached a"
        f" terminal state for {int(idle)}s (window {window}s, policy {label}); " + "; ".join(parts),
        file=sys.stderr,
    )
    if unrecorded:
        # Loud, not silent: the id is still in the wave and its ids file (the files for the
        # recorded ids are already written and the tracker cleared), so nothing downstream
        # can mistake it for done or retired. Exit 1 stops the orchestrator's re-run loop.
        reasons = "; ".join(f"{rid}: {why}" for rid, why in unrecorded.items() if why)
        detail = f" ({reasons})" if reasons else ""
        left_in = "the wave" + (f" and {config['ids_file']}" if config.get("ids_file") else "")
        print(
            f"wait-for-wave: ESCALATION FAILED for {', '.join(unrecorded)}: no error marker"
            f" could be written{detail}; left in {left_in} - fix the reviews directory and"
            " re-run",
            file=sys.stderr,
        )
        sys.exit(1)


def cmd_wait_for_wave(args):
    """Block until all agents in the current wave complete.

    Zero-argument command. Reads phase and wave IDs from state files,
    builds the correct check_review_progress.py flags internally,
    and delegates. Exits 0 (done) or 3 (pending).

    Stall guard (docs/wave-stall-guard.md): each call is one bounded poll, so a
    subagent that silently dies would otherwise keep the barrier on exit 3 until
    the job timeout. The number of terminal (poll phase, id) slots is tracked
    across calls in tmp/pipeline-wave-progress.yaml and re-checked after the poll
    returns; the deadline resets whenever it grows. Once a wave has made no
    progress for PIPELINE_WAVE_STALL_SECS (default 900; escalate-only phases use
    twice that; 0 disables), the stuck ids are re-dispatched (retry-eligible
    phases, up to PIPELINE_WAVE_RETRY_CAP per phase and id, counted in
    tmp/pipeline-stall-retries.yaml) or escalated through the post-barrier
    failure contract (see WAVE_STALL_POLICY and _escalate_stuck), one stderr line
    says which, and the command exits 0 so the orchestrator runs next-action.
    When no error marker could be written for an escalated id, that id is left
    in the wave and its ids file, a ``wait-for-wave: ESCALATION FAILED`` line
    names it, and the command exits 1. Without a stall, the command's files,
    output and exit codes are unchanged.

    Block length (AISDLC-453 item 2): the poll's ``--max-wait`` is
    _barrier_block_secs(), computed once per call from the Bash budget Claude
    Code applies to a call that names no timeout (BASH_DEFAULT_TIMEOUT_MS,
    capped by BASH_MAX_TIMEOUT_MS) minus a 30-second margin, floor 90; with no
    budget set it is 90, as before. This assumes the barrier is called with the
    default budget, as the skill's command line implies (the telemetry does not
    record the Bash ``timeout`` parameter). The stall guard re-counts after each
    poll, so a longer poll delays stall detection by at most one poll length;
    the window and the retry cap are unchanged.
    """
    if not os.path.exists(WAVE_IDS_FILE):
        print(
            f"wait-for-wave: no wave file found ({WAVE_IDS_FILE}). Run next-action first.",
            file=sys.stderr,
        )
        sys.exit(1)

    wave_ids = _read_ids(WAVE_IDS_FILE)
    if not wave_ids:
        print(
            "wait-for-wave: wave file is empty. All agents may already be complete.",
            file=sys.stderr,
        )
        # Empty wave = nothing to wait for
        return

    state = _load_state()
    phase = state["phase"]
    config = _get_config(state).get(phase, {"type": "noop"})

    poll_phase = config.get("poll_phase")
    if not poll_phase:
        print(f"wait-for-wave: phase {phase} has no poll_phase", file=sys.stderr)
        sys.exit(1)

    # Wave freshness (AISDLC-33): the in-process slot counts and the poll subprocess both
    # ignore assess/review/revise files older than this wave's launch.
    since = _read_wave_launch()
    import check_review_progress as crp

    crp.set_wave_launch(since)

    # Stall tracking. A phase missing from the policy table is treated as escalate-only (the
    # policy that never launches a second concurrent agent); the pin test keeps the table full.
    poll_phases = _wave_poll_phases(config)
    policy = WAVE_STALL_POLICY.get(phase, ESCALATE)
    window = _stall_window(policy)
    sig = f"{phase}|{','.join(sorted(wave_ids))}"
    if window:
        _track_wave_progress(sig, phase, _terminal_slots(poll_phases, wave_ids))

    # Build check_review_progress.py command
    cmd_parts = [
        sys.executable,
        os.path.join(os.path.dirname(__file__), "check_review_progress.py"),
        "--wait",
        "--max-wait",
        str(_barrier_block_secs()),
        "--phase",
        poll_phase,
    ]
    for p in config.get("parallel", []):
        if p.get("poll_phase"):
            cmd_parts.extend(["--also-phase", p["poll_phase"]])
    if not state.get("headless", True):
        cmd_parts.append("--fast-poll")
    if since is not None:
        cmd_parts.extend(["--since", f"{since:.3f}"])
    cmd_parts.extend(["--id-file", WAVE_IDS_FILE])

    result = subprocess.run(cmd_parts)
    if result.returncode == 0:
        if window:
            _clear_wave_progress()
        return
    if result.returncode == 3:
        if window:
            # The poll blocked for up to --max-wait; count again before judging the wave stalled.
            prog = _track_wave_progress(sig, phase, _terminal_slots(poll_phases, wave_ids))
            idle = _now() - prog["last_progress_ts"]
            if idle >= window:
                _handle_stall(state, phase, config, poll_phases, wave_ids, policy, window, idle)
                return
        print("Re-run: python3 scripts/pipeline_state.py wait-for-wave")
        sys.exit(3)
    # Unexpected exit code
    print(
        f"wait-for-wave: check_review_progress.py exited with code {result.returncode}",
        file=sys.stderr,
    )
    sys.exit(result.returncode)


def _check_agent_phase_complete(config, phase=None):
    """Return True if all agents for an agent phase are complete (files older than the
    phase's entry do not count, see PHASE_ENTRY_FILE)."""
    ids_file = config.get("ids_file")
    poll_phase = config.get("poll_phase")
    if not ids_file or not poll_phase:
        return True
    ids = _read_ids(ids_file)
    if not ids:
        return True
    import check_review_progress as crp
    from check_review_progress import check_id

    crp.set_wave_launch(_read_phase_entry(phase) if phase else None)

    phases_to_check = [poll_phase]
    for p in config.get("parallel", []):
        if p.get("poll_phase"):
            phases_to_check.append(p["poll_phase"])
    for phase in phases_to_check:
        for rfe_id in ids:
            if check_id(phase, rfe_id) == "pending":
                return False
    return True


def cmd_advance(args):
    dry_run = "--dry-run" in args
    state = _load_state()
    phase = state["phase"]
    config = _get_config(state).get(phase, {"type": "noop"})
    phase_type = config.get("type", "noop")
    # Guard: script phases must be dispatched via run-phase first
    if phase_type == "script" and not dry_run:
        if not os.path.exists(DISPATCH_MARKER):
            print(
                f"advance: script phase {phase} was not dispatched."
                " Run: python3 scripts/pipeline_state.py next-action",
                file=sys.stderr,
            )
            sys.exit(1)
        with open(DISPATCH_MARKER) as f:
            marker_phase = f.read().strip()
        os.remove(DISPATCH_MARKER)
        if marker_phase != phase:
            print(
                f"advance: dispatch marker is for {marker_phase}, not current phase {phase}",
                file=sys.stderr,
            )
            sys.exit(1)
    # Guard: agent phases must have all agents complete before advancing
    if phase_type == "agent" and not dry_run:
        if not _check_agent_phase_complete(config, phase):
            config.get("poll_phase", "")
            config.get("ids_file", "")
            also = ""
            for p in config.get("parallel", []):
                if p.get("poll_phase"):
                    also += f" --also-phase {p['poll_phase']}"
            print(
                f"advance: agent phase {phase} has pending agents."
                f" Run: python3 scripts/pipeline_state.py"
                f" wait-for-wave",
                file=sys.stderr,
            )
            sys.exit(1)
    next_phase, summary = advance(state, dry_run=dry_run)
    if not dry_run:
        _enter_phase(state, next_phase)
    print(summary)


def cmd_set(args):
    if not args:
        print("Usage: set key=value ...", file=sys.stderr)
        sys.exit(1)
    state = _load_state()
    for arg in args:
        if "=" not in arg:
            print(f"Invalid key=value: {arg}", file=sys.stderr)
            sys.exit(1)
        k, v = arg.split("=", 1)
        # Auto-convert numeric and boolean values
        if v.isdigit():
            v = int(v)
        elif v.lower() in ("true", "false"):
            v = v.lower() == "true"
        state[k] = v
    _save_state(state)


def cmd_get(args):
    if not args:
        print("Usage: get <key>", file=sys.stderr)
        sys.exit(1)
    state = _load_state()
    val = state.get(args[0])
    if val is None:
        sys.exit(1)
    print(val)


def cmd_status(args):
    state = _load_state()
    print(yaml.dump(state, default_flow_style=False, sort_keys=False), end="")


def cmd_diagnose(args):
    """Cross-reference state with disk artifacts for debugging."""
    state = _load_state()
    phase = state["phase"]
    print(f"Phase: {phase}")
    print(f"Batch: {state.get('batch', 0)}/{state.get('total_batches', 0)}")
    print(f"Reassess cycle: {state.get('reassess_cycle', 0)}/2")
    print(f"Correction cycle: {state.get('correction_cycle', 0)}/1")
    print(f"Retry cycle: {state.get('retry_cycle', 0)}/1")

    # Check ID files
    id_files = [
        "tmp/pipeline-all-ids.txt",
        "tmp/pipeline-active-ids.txt",
        "tmp/pipeline-revise-ids.txt",
        "tmp/pipeline-reassess-ids.txt",
        "tmp/pipeline-split-ids.txt",
        "tmp/pipeline-split-children-ids.txt",
        "tmp/pipeline-retry-ids.txt",
    ]
    print("\nID files:")
    for f in id_files:
        if os.path.exists(f):
            ids = _read_ids(f)
            print(f"  {f}: {len(ids)} IDs")
        else:
            print(f"  {f}: (missing)")

    # Check for retry errors
    retry_err = "tmp/pipeline-retry-errors.yaml"
    if os.path.exists(retry_err):
        with open(retry_err) as fh:
            data = yaml.safe_load(fh) or {}
        print(f"\nRetry errors: {len(data)} IDs")

    # Check active IDs against artifacts
    active = _read_ids("tmp/pipeline-active-ids.txt")
    t = PIPELINE_TYPES.get(state.get("type", "rfe"), PIPELINE_TYPES["rfe"])
    if active:
        missing_task = []
        missing_review = []
        error_ids = []
        for rfe_id in active:
            if not os.path.exists(f"{t['tasks_dir']}/{rfe_id}.md"):
                missing_task.append(rfe_id)
            review = f"{t['reviews_dir']}/{rfe_id}-review.md"
            if os.path.exists(review):
                try:
                    from artifact_utils import read_frontmatter

                    data, _ = read_frontmatter(review)
                    if data.get("error"):
                        error_ids.append(rfe_id)
                except Exception:
                    pass
            else:
                missing_review.append(rfe_id)
        print(f"\nActive IDs: {len(active)}")
        if missing_task:
            print(f"  Missing task files: {', '.join(missing_task)}")
        if missing_review:
            print(f"  Missing review files: {', '.join(missing_review)}")
        if error_ids:
            print(f"  Error IDs: {', '.join(error_ids)}")


DISPATCH_LOOP = """\
Resume the dispatch loop:
  1. python3 scripts/pipeline_state.py next-action
  2. If action == done: exit loop, run teardown
  3. If action == run_script: python3 scripts/pipeline_state.py run-phase, then go to 1
  4. If action == launch_wave:
     a. For each agent in agents: launch background Agent(prompt=common_vars \
+ the agent's vars \
+ "\\n\\nRead " + prompt_file + " and follow all instructions exactly.", \
subagent_type if present). Every agent's full block is in agents_file \
(tmp/pipeline-launch-wave.yaml); recover a lost listing with \
python3 scripts/state.py read-launch tmp/pipeline-launch-wave.yaml --agent N \
(N = 1..agent_count), never by searching files
     b. python3 scripts/pipeline_state.py wait-for-wave \
(re-run on exit 3), then go to 1

Barrier contract: On exit 3 the wave is still pending: wait by re-running \
`python3 scripts/pipeline_state.py wait-for-wave`. The barrier re-dispatches \
a stuck agent itself after the stall window and escalates when it cannot \
(docs/wave-stall-guard.md). While a wave is pending, launch no agent, read \
no artifact and run no command other than the barrier. If the launch list \
is lost mid-launch, recover it with \
`python3 scripts/state.py read-launch tmp/pipeline-launch-wave.yaml --agent <N>`, \
never by searching files."""


def cmd_dispatch_context(args):
    """Print current phase + dispatch instructions for post-compaction recovery."""
    if not os.path.exists(STATE_FILE):
        return  # Not in a pipeline run — nothing to inject
    state = _load_state()
    phase = state["phase"]
    t = PIPELINE_TYPES.get(state.get("type", "rfe"), PIPELINE_TYPES["rfe"])
    # INIT is a setup marker, not a dispatchable phase
    if phase not in PHASES:
        print(f"[PIPELINE STATE RECOVERY] Setup in progress (phase: {phase})")
        print(
            "Setup is not yet complete. Re-read SKILL.md"
            f" ({t['dispatch_skill']}) and resume"
            " the setup steps from where you left off."
        )
        return
    # DONE is terminal — nothing to dispatch
    if phase == "DONE":
        print("[PIPELINE STATE RECOVERY] Pipeline complete (phase: DONE)")
        return
    config = _get_config(state).get(phase, {"type": "noop"})
    phase_type = config.get("type", "noop")
    print(f"[PIPELINE STATE RECOVERY] Current phase: {phase} (type: {phase_type})")
    print(f"Batch: {state.get('batch', 0)}/{state.get('total_batches', 0)}")
    print()
    print(DISPATCH_LOOP)


def cmd_post_compact_hook(args):
    """Entry point for SessionStart compact hook — guarded by env var."""
    if not os.environ.get("RFE_CREATOR_ENABLE_CONTEXT_HOOK"):
        return
    _trace_hook("post-compact-hook")
    cmd_dispatch_context(args)


HOOKS_SEEN_FILE = "tmp/pipeline-hooks-seen.txt"


def _trace_hook(name, note=""):
    """Append one line per hook invocation to HOOKS_SEEN_FILE: the proof, in a
    workspace that is synced back (the fullsend dry job keeps tmp/ as a job
    artifact), that the repository hooks loaded and the gate variable reached the
    session. Claude Code marks the sandbox workspace untrusted and names only
    permissions.allow as held back; no transcript event records a hook that ran,
    and the Stop guard leaves STOP_GUARD_FILE only when it blocks (AISDLC-662).
    Best effort: a hook never fails because its trace could not be written."""
    try:
        os.makedirs(os.path.dirname(HOOKS_SEEN_FILE), exist_ok=True)
        with open(HOOKS_SEEN_FILE, "a", encoding="utf-8") as f:
            stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            f.write(f"{stamp} {name}{' ' + note if note else ''}\n")
    except OSError:
        pass


STOP_GUARD_FILE = "tmp/pipeline-stop-guard.txt"
# Consecutive blocks tolerated while the state file does not change. Claude
# Code caps consecutive stop-hook continuations at 8 on its own; staying below
# that keeps the guard's own escape hatch the one that fires, with a message.
STOP_GUARD_MAX_BLOCKS = 6
# Two registrations of the guard (settings and plugin) see the same Stop within
# milliseconds; a Stop that repeats the same assistant text seconds later is a new
# event. The dedupe therefore holds only inside this window (CodeRabbit on #209).
STOP_GUARD_DEDUPE_SECS = 2


def _file_signature(path):
    """mtime and size of a bookkeeping file, or 0|0 when it does not exist."""
    try:
        st = os.stat(path)
        # Nanosecond mtime: two waves of the same phase launched within one second
        # rewrite the wave files with the same size, and an integer-second signature
        # would read that as no progress (CodeRabbit on #209).
        return f"{st.st_mtime_ns}|{st.st_size}"
    except OSError:
        return "0|0"


def _stop_guard_fingerprint(state):
    """What must change between two blocked stops for the pipeline to count as
    progressing: the phase, the batch and the state file, plus the wave
    bookkeeping (`next-action` records a new wave of the same phase in
    WAVE_IDS_FILE / WAVE_LAUNCH_FILE without touching the state file, so those
    files are part of the signature -- otherwise waves progressing inside one
    phase would look stuck)."""
    return "|".join(
        [
            str(state.get("phase")),
            str(state.get("batch")),
            _file_signature(STATE_FILE),
            _file_signature(WAVE_IDS_FILE),
            _file_signature(WAVE_LAUNCH_FILE),
        ]
    )


def _stop_guard_event_key():
    """Identify the Stop event from the hook's stdin, so that two registrations
    of the guard (the checkout's settings hook and the plugin's copy, when both
    are present) count one Stop once. Best effort: no stdin, or stdin that is
    not the hook JSON, yields an empty key and every call counts."""
    try:
        if sys.stdin is None or sys.stdin.isatty():
            return ""
        raw = sys.stdin.read()
    except (OSError, ValueError):
        return ""
    if not raw.strip():
        return ""
    try:
        data = json.loads(raw)
    except ValueError:
        return ""
    if not isinstance(data, dict):
        return ""
    import hashlib

    material = "|".join(
        str(data.get(k, "")) for k in ("session_id", "stop_hook_active", "last_assistant_message")
    )
    return hashlib.sha256(material.encode("utf-8", "replace")).hexdigest()[:16]


def _stop_guard_count(fingerprint, event_key=""):
    """Consecutive blocks seen for this fingerprint, after recording this one.

    The record is read and written under an exclusive lock, and a Stop whose
    event key equals the recorded one within STOP_GUARD_DEDUPE_SECS is the other
    registration of the same event: it reads the count back instead of
    incrementing it. Returns None when the bookkeeping itself fails (the file
    cannot be made, opened, locked or written): the caller then lets the stop
    through rather than block on a counter that cannot advance.
    """
    count = 1
    now = int(time.time())
    try:
        os.makedirs(os.path.dirname(STOP_GUARD_FILE), exist_ok=True)
        with open(STOP_GUARD_FILE, "a+", encoding="utf-8") as f:
            try:
                import fcntl
            except ImportError:
                fcntl = None  # no advisory locks on this platform; count unlocked
            if fcntl is not None:
                fcntl.flock(f.fileno(), fcntl.LOCK_EX)
            f.seek(0)
            parts = f.read().split("\n")
            prev_fp = parts[0] if parts else ""
            prev_count = parts[1].strip() if len(parts) > 1 else ""
            prev_event = parts[2].strip() if len(parts) > 2 else ""
            prev_ts = parts[3].strip() if len(parts) > 3 else ""
            if prev_fp == fingerprint:
                try:
                    prev = int(prev_count or 0)
                except ValueError:
                    prev = 0
                same_event = bool(event_key) and prev_event == event_key
                recent = prev_ts.isdigit() and now - int(prev_ts) <= STOP_GUARD_DEDUPE_SECS
                if same_event and recent:
                    return prev  # the other registration of this Stop, already counted
                count = prev + 1
            f.seek(0)
            f.truncate()
            f.write(f"{fingerprint}\n{count}\n{event_key}\n{now}\n")
            f.flush()
    except OSError:
        return None
    return count


def _fullsend_result_path():
    """The result file a fullsend run owes, or None outside fullsend.

    fullsend exports FULLSEND_OUTPUT_DIR to the agent and validates
    ``agent-result.json`` there after the agent exits (the validation loop of
    .fullsend/rfe-creator/rfe-creator.yaml). An unset or blank variable is a
    plain Claude Code session, which owes nothing.
    """
    out_dir = os.environ.get("FULLSEND_OUTPUT_DIR", "").strip()
    if not out_dir:
        return None
    return os.path.join(out_dir, "agent-result.json")


def _stop_guard_fullsend_result(status):
    """Block the Stop while a fullsend run's result file is missing.

    Called when the pipeline banner has nothing to say: the pipeline is DONE
    (``status`` "done"), never started ("absent") or its state cannot be read
    ("unreadable"). The task may still owe work: for /rfe-speedrun the rest of
    Phase 2 (the completion check and its retries), the submit and summary
    phases (``phase`` in tmp/speedrun-config.yaml) and, for every prompt, the
    result file itself. Both iterations of job 17766180996 ended their turn on
    the submit skill's report without writing it. The block tells the model
    what remains and not to restart the pipeline; the speedrun guidance is
    conditional, since a speedrun config left in the checkout may belong to an
    earlier task. The escape hatch (STOP_GUARD_MAX_BLOCKS blocks with the
    file still missing and the speedrun phase unchanged) releases a model
    that cannot comply.
    """
    path = _fullsend_result_path()
    if path is None or os.path.exists(path):
        return
    config_name, speedrun_phase = _speedrun_phase()
    fingerprint = "|".join(["fullsend-result", path, status, str(config_name), str(speedrun_phase)])
    count = _stop_guard_count(fingerprint, _stop_guard_event_key())
    if count is None:
        print(
            "[PIPELINE STOP GUARD] cannot keep the block counter "
            f"({STOP_GUARD_FILE}); allowing the stop. {path} is MISSING: fullsend will "
            "fail validation and discard the run.",
            file=sys.stderr,
        )
        return
    if count > STOP_GUARD_MAX_BLOCKS:
        print(
            f"[PIPELINE STOP GUARD] {path} still missing across {count - 1} blocked stops; "
            "allowing the stop. fullsend will fail validation and discard the run.",
            file=sys.stderr,
        )
        return
    if status == "unreadable":
        pipeline = (
            f"The pipeline state file {STATE_FILE} cannot be read, so whether the auto-fix "
            "pipeline finished is unknown: check its artifacts (the run report under "
            "artifacts/) and finish the task if it is not finished. "
        )
    elif status == "absent":
        # Standalone skills (/rfe-create, /rfe-review, /rfe-split, /rfe-submit)
        # finish without a pipeline state; telling the model to "run the task"
        # here would run /rfe-create twice and create duplicate items.
        pipeline = (
            "No pipeline state exists. If the task already ran (a standalone skill such as "
            "/rfe-create or /rfe-review leaves its artifacts under artifacts/ and no pipeline "
            "state), do not run it again: write the result file from what it produced. If "
            "the task was skipped, say so in the result file (action skipped). Run or resume "
            "the task only if nothing of it has been done yet. "
        )
    else:
        pipeline = "The auto-fix pipeline is DONE; nothing else of it is owed. "
    owed = {
        "autofix": (
            "the rest of Phase 2 (run scripts/check_autofix_complete.py with the type flag and "
            "retry auto-fix for any MISSING_IDS, as the skill's Phase 2 says, then record "
            "phase=submit), Phase 3 (Submit) and Phase 4 (Summary) of /rfe-speedrun"
        ),
        "submit": "Phase 3 (Submit) and Phase 4 (Summary) of /rfe-speedrun",
        "summary": "Phase 4 (Summary) of /rfe-speedrun",
    }
    if config_name == "ambiguous":
        speedrun = (
            "Several speedrun configs exist under tmp/; if this session's task is a speedrun, "
            "read its own config's `phase` and finish the phases after it. "
        )
    elif speedrun_phase in owed:
        speedrun = (
            f"The speedrun config tmp/{config_name} records phase `{speedrun_phase}`. If that "
            f"speedrun is this session's task, {owed[speedrun_phase]} are still owed: resume "
            "there, following the skill's SKILL.md, without re-running Step 0 or Phase 1 "
            "(the pipeline must not be restarted). If it is not, finish the task you were given. "
        )
    else:
        speedrun = ""
    remaining = pipeline + speedrun
    # The model-facing text names the file through the variable, never the
    # resolved value: the path comes from the environment, and nothing it
    # contains should read as an instruction. The real path stays in the
    # fingerprint and the stderr warnings (the job log).
    reason = (
        "fullsend expects the result file $FULLSEND_OUTPUT_DIR/agent-result.json and it "
        "does not exist: the run is not over. Ending the turn without it makes fullsend fail "
        "validation, skip the post-script and discard everything this run produced. "
        + remaining
        + "Then write $FULLSEND_OUTPUT_DIR/agent-result.json as the prompt's Output section "
        "describes (valid JSON, no fences) and validate it with "
        '`fullsend-check-output "$FULLSEND_OUTPUT_DIR/agent-result.json"`. '
        "Do not stop before the file exists."
    )
    print(json.dumps({"decision": "block", "reason": reason}))


# The speedrun config's name is `<STATE_PREFIX>speedrun-config.yaml`, the prefix
# a type's `pipeline.state_prefix` ("" for rfe, "initiative-"): lowercase
# letters, digits and dashes. Only such a name is read and quoted in the Stop
# reason; anything else under tmp/ is not this skill's file.
_SPEEDRUN_CONFIG_RE = re.compile(r"^[a-z0-9-]*speedrun-config\.yaml$")


def _speedrun_phase():
    """``(config file name, phase)`` of the speedrun config under tmp/, for any
    type prefix; ``(None, None)`` without one and ``("ambiguous", None)`` when
    several exist, since the guard cannot tell which is this session's."""
    try:
        names = sorted(n for n in os.listdir("tmp") if _SPEEDRUN_CONFIG_RE.match(n))
    except OSError:
        return None, None
    if not names:
        return None, None
    if len(names) > 1:
        return "ambiguous", None
    data = _read_yaml_file(os.path.join("tmp", names[0]))
    phase = data.get("phase") if isinstance(data, dict) else None
    return names[0], (str(phase) if phase not in (None, "") else None)


def cmd_stop_guard(args):
    """Entry point for the Stop hook — keep the orchestrator in the dispatch loop.

    A pipeline run ends when the state reaches DONE, not when the model ends a
    turn: a text-only turn (or an empty tool call, as after the 2026-09-29
    auto-compaction) would otherwise end the session mid-pipeline and hand a
    partial run to the submit step. While `tmp/pipeline-state.yaml` exists and
    its phase is not DONE, the guard answers the Stop with
    ``{"decision": "block", "reason": <the recovery banner>}``, which Claude
    Code shows to the model as the reason to continue.

    Under fullsend the run also owes the result file the harness validates
    (``$FULLSEND_OUTPUT_DIR/agent-result.json``, see
    .fullsend/rfe-creator/prompt.md "Output"): with the pipeline DONE or never
    started, a Stop while that file is missing is blocked too, with the reason
    naming what the task still owes. Without it fullsend fails validation,
    skips the post-script and discards the run (rfe-creator-eval job
    17766180996, 2026-11-05: both iterations ended on the submit skill's own
    report). Its escape hatch counts blocks under its own fingerprint.

    Fails open: no state file, an unreadable one, the gate variable unset, or
    any error lets the stop through. Escape hatch: when STOP_GUARD_MAX_BLOCKS
    consecutive blocks see the same phase, batch, state file and wave
    bookkeeping, the pipeline is not progressing and the stop is allowed with a
    warning, so a stuck run cannot hold the session until the job timeout. The
    counter resets as soon as any of those changes, and a Stop event seen by
    both registrations of the guard (settings and plugin) is counted once.
    """
    if not os.environ.get("RFE_CREATOR_ENABLE_CONTEXT_HOOK"):
        return
    state, status = None, "absent"
    if os.path.exists(STATE_FILE):
        try:
            state = _load_state()
        except (SystemExit, Exception):  # noqa: BLE001 - a hook must fail open
            state = None
        if isinstance(state, dict):
            status = "done" if state.get("phase") == "DONE" else "running"
        else:
            # The pipeline banner fails open on a state it cannot read; the
            # result file is owed regardless, with wording that assumes nothing.
            state, status = None, "unreadable"
    _trace_hook("stop-guard", status)
    if status != "running":
        _stop_guard_fullsend_result(status)
        return
    fingerprint = _stop_guard_fingerprint(state)
    count = _stop_guard_count(fingerprint, _stop_guard_event_key())
    if count is None:
        # Fail open: a counter that cannot be kept would block without an escape hatch.
        print(
            "[PIPELINE STOP GUARD] cannot keep the block counter "
            f"({STOP_GUARD_FILE}); allowing the stop. The run is INCOMPLETE.",
            file=sys.stderr,
        )
        return
    if count > STOP_GUARD_MAX_BLOCKS:
        print(
            f"[PIPELINE STOP GUARD] phase {state.get('phase')} unchanged across "
            f"{count - 1} blocked stops; allowing the stop. The run is INCOMPLETE.",
            file=sys.stderr,
        )
        return
    import io
    from contextlib import redirect_stdout

    buf = io.StringIO()
    try:
        with redirect_stdout(buf):
            cmd_dispatch_context([])
    except (SystemExit, Exception):  # noqa: BLE001
        return
    reason = (
        f"The auto-fix pipeline is at phase {state.get('phase')}, not DONE: the run is not "
        "over, and ending the turn now would hand a partial run to the submit step. "
        "Do not stop. Continue the dispatch loop now.\n\n" + buf.getvalue().rstrip()
    )
    print(json.dumps({"decision": "block", "reason": reason}))


COMMANDS = {
    "init": cmd_init,
    "get-phase": cmd_get_phase,
    "set-phase": cmd_set_phase,
    "get-phase-config": cmd_get_phase_config,
    "run-phase": cmd_run_phase,
    "set-wave": cmd_set_wave,
    "next-action": cmd_next_action,
    "wait-for-wave": cmd_wait_for_wave,
    "advance": cmd_advance,
    "set": cmd_set,
    "get": cmd_get,
    "status": cmd_status,
    "diagnose": cmd_diagnose,
    "dispatch-context": cmd_dispatch_context,
    "post-compact-hook": cmd_post_compact_hook,
    "stop-guard": cmd_stop_guard,
}

if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] not in COMMANDS:
        print(f"Commands: {', '.join(COMMANDS)}", file=sys.stderr)
        sys.exit(1)
    COMMANDS[sys.argv[1]](sys.argv[2:])
