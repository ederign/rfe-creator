#!/usr/bin/env python3
"""Generate a structured YAML run report from review frontmatter."""

import argparse
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from functools import partial
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import yaml

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import type_registry
from artifact_utils import (
    _is_companion_file,
    find_review_file,
    read_frontmatter,
    resolve_ids,
    scan_tasks,
)

DEFAULT_ARTIFACTS_DIR = os.path.join(os.getcwd(), "artifacts")

# The work-item type registry (types/<name>/type.yaml), read once at import; every
# per-type value below is a projection of a descriptor (design work-item-types-unified.md
# §10 item 2). Deliberately the DESCRIPTOR values, not the effective binding: the artifact
# layout and the id grammars this table drives are not overridable (§3.2.1 names the
# binding-only fields). The one effective value the report carries is its ``binding``
# header (``_binding_header``), computed at report time.
_TYPES = type_registry.load()


def _type_config(desc):
    """Project one descriptor onto the TYPE_CONFIG entry build_report and submit.py read."""
    dirs = desc.dirs("bare")
    return {
        "score_fields": desc.score_fields,
        "reviews_dir": dirs["reviews"],
        "tasks_dir": dirs["tasks"],
        "item_key": desc.get("reporting.item_key"),
        # rfe's empty prefix is grandfathered (the report file is named by the run id alone).
        "output_prefix": desc.get("snapshot.report_prefix", ""),
        "extra_entry_fields": list(desc.get("reporting.run_report.extra_entry_fields", [])),
        # artifact_utils.scan_tasks bound to this descriptor (dirs.tasks, validated as
        # <type>-task, sorted by identity.id_field); called as scan_tasks(artifacts_dir).
        "scan_tasks": partial(scan_tasks, desc=desc),
        "id_field": desc.id_field,
        # parent_key values that MAY mean "split from"; see split_children_map. The local
        # prefix plus the tracker key prefixes — NOT conventions.parent_key_patterns — narrow
        # a parent to the type's own key family; since Initiatives live in RHAISTRAT
        # (2026-10-28) the Outcome rollup is in that family too, and only
        # split_children_map's workspace check (the parent has a task here) tells a split
        # parent from a hierarchy link. Do not simplify that function to the prefix test.
        "child_parent_prefixes": (desc.local_prefix, *desc.key_prefixes),
        "tracker_prefix": desc.write_prefix,
        # The tracker key prefixes as a union (write prefix first, then read prefixes): the
        # pre-migration fallback for tracker_ref tests membership here, not the write
        # prefix alone, so an artifact fetched under a read prefix is still a ticket.
        "key_prefixes": tuple(desc.key_prefixes),
        "local_prefix": desc.local_prefix,
    }


TYPE_CONFIG = {name: _type_config(_TYPES.get(name)) for name in _TYPES.names()}

SCORE_FIELDS = TYPE_CONFIG["rfe"]["score_fields"]

# Bumped only on a breaking change to the report shape. Absent means a report
# written before versioning existed — consumers must treat those as legacy.
REPORT_SCHEMA_VERSION = 1

# Whether the per-entry values are final. The pipeline's REPORT phase runs
# before submit, so the report it writes is a snapshot: nothing has been
# created in Jira yet and no refusal has been recorded. submit.py regenerates
# it afterwards. Defaults to pre_submit so a caller that forgets to say
# understates its authority rather than overstating it.
REPORT_STAGES = ("pre_submit", "final")

# submit.py writes this marker into review frontmatter when split_submit refuses
# a split outright — too many leaf children (exit 2) or a Jira conflict (exit 3).
# Nothing was created in Jira, so the parent is blocked, not split.
SPLIT_REFUSED_PREFIX = "split_refused:"

# submit.py writes this marker when split_submit CRASHED partway (as opposed
# to refusing before any Jira write): children and links may exist in Jira.
SPLIT_FAILED_PREFIX = "split_submit_failed:"

# submit.py writes this LOCAL-ONLY marker on split parents a phase abort
# skipped (systemic failure, circuit breaker, dead preflight): nothing was
# attempted in Jira, but counting them as successful splits would report an
# abort as an outcome.
SPLIT_NOT_ATTEMPTED_PREFIX = "split_not_attempted:"
# submit.py held an existing item whose body changed while its review never recorded
# auto_revised (an interrupted revision, reference §5.12): nothing was published and the
# item stays unprocessed for the next run. Reported as blocked, like a refused split, so
# bootstrap_snapshot agrees with the live snapshot (RHAIFIRST-571).
REVISION_INTERRUPTED_PREFIX = "revision_interrupted:"
# submit.py --hold-splits withheld a split (AISDLC-278, reference §5.12): the review recommends
# splitting the parent and its children exist locally, but no child was created and the parent
# was left as it was, with a comment listing the proposal and the needs-attention label. Blocked
# like a refused split: the parent stays unprocessed for a run without the hold.
SPLIT_HELD_PREFIX = "split_held:"
# The pipeline's SETUP fail-fast (AISDLC-194): the verify gate found the type broken, so
# nothing was assessed, reviewed or submitted. pipeline_state._fail_setup writes this prefix
# on every active id's review error and the diagnosis to SETUP_ERROR_FILE; the report carries
# it as failed_reason (an undisposed outcome bootstrap_snapshot never counts as processed).
SETUP_FAILED_PREFIX = "setup_failed:"
# A `reclassify` recommendation (review-rules.md, misfiled item) is a disposition the REVIEW
# wrote, not a submit-time marker: no error prefix, no blocked_reason, hence no constant here.
# submit.py labels and comments the issue and marks it processed (Label only), so the report
# counts it under results.reclassify and leaves the entry free of outcome keys for
# bootstrap_snapshot, which reads error / failed_reason / blocked_reason as NOT processed.
# Mirror of pipeline_state.SETUP_ERROR_FILE: present while a SETUP failure ended the run.
SETUP_ERROR_FILE = "tmp/pipeline-setup-error.txt"
# Mirror of pipeline_state.PROCESS_IDS_FILE: every id the run was to process, all batches.
PROCESS_IDS_FILE = "tmp/pipeline-process-ids.txt"


def split_children_map(artifacts_dir, config, tasks=None):
    """Map parent ID -> child IDs for split children found in the task dir.

    A child declares its parent with `parent_key`. On the initiative side that
    same field also carries the Outcome link, a strategy rollup, not a split —
    and since Initiatives live in RHAISTRAT (2026-10-28) an Outcome parent is in
    the type's own key family. So a parent counts only when it carries a
    same-family prefix AND is a task of this workspace: a split parent is always
    here (archived by the split), an Outcome never is — the rule `submit.py`'s
    `_has_jira_ancestor` applies to a chain. The task may be torn mid-write (the
    frontmatter scan skips it, RHAIFIRST-582), so the file's existence counts too.

    `config` is a TYPE_CONFIG entry. `tasks` lets a caller that already
    scanned the tree reuse the rows instead of walking it again.
    """
    if tasks is None:
        tasks = config["scan_tasks"](artifacts_dir)
    task_ids = {task_data.get(config["id_field"]) for _, task_data in tasks}
    tasks_dir = os.path.join(artifacts_dir, config["tasks_dir"])

    def in_workspace(parent):
        return parent in task_ids or os.path.isfile(os.path.join(tasks_dir, f"{parent}.md"))

    children_map = {}
    for _, task_data in tasks:
        parent = task_data.get("parent_key")
        if parent and parent.startswith(config["child_parent_prefixes"]) and in_workspace(parent):
            children_map.setdefault(parent, []).append(task_data[config["id_field"]])
    return children_map


def _ids_from_filenames(artifacts_dir, config):
    """Ids recoverable from task FILENAMES ({ID}.md).

    The frontmatter scan silently skips a task file torn mid-write (the
    orchestrator died while writing it), which would make the item vanish
    from the report exactly like a missing review does — the filename is
    the one part of a torn task that survives (RHAIFIRST-582).
    """
    tasks_dir = os.path.join(artifacts_dir, config["tasks_dir"])
    if not os.path.isdir(tasks_dir):
        return []
    prefixes = (config["local_prefix"], *config["key_prefixes"])
    ids = []
    for filename in os.listdir(tasks_dir):
        if not filename.endswith(".md") or _is_companion_file(filename):
            continue
        tid = filename[:-3]
        if tid.startswith(prefixes):
            ids.append(tid)
    return ids


def _task_map(tasks, config):
    """Map item id -> task frontmatter (the validated rows scan_tasks returned), for the
    tracker_ref and role of each entry."""
    return {task_data[config["id_field"]]: task_data for _, task_data in tasks}


def _is_tracker_key(item_id, config):
    """``item_id`` carries one of the type's tracker key prefixes (the ``key_prefixes`` union).

    The pre-migration fallback for ``tracker_ref``: an artifact whose frontmatter carries the
    field is never prefix-sniffed (design work-item-types-unified.md §5).
    """
    return item_id.startswith(config["key_prefixes"])


def _frontmatter_tracker_ref(task_fm):
    """The ``tracker_ref`` a task's frontmatter carries, or None (pre-migration artifact,
    unsubmitted item, or no task file)."""
    if not task_fm:
        return None
    return task_fm.get("tracker_ref") or None


def _usable_score(value):
    """An integer that is not a bool — the only shape the aggregates accept."""
    return isinstance(value, int) and not isinstance(value, bool)


# The header keys of the effective tracker binding a run report records (design §3.2.1 e,
# PR-3 D11): where the run's items live. ``source`` says whether a deployment override was
# in force (``descriptor`` when none was).
BINDING_HEADER_KEYS = ("tracker", "project", "issue_type", "source")


def _binding_header(entry_type, env=None):
    """The ``binding`` header: the resolved type's EFFECTIVE binding at report time.

    ``type_registry.resolve`` with the report's type as the explicit signal returns the
    binding the writers of the same run resolved — ``identity.<tracker>`` overlaid with the
    ``RFE_CREATOR_BINDING_<TYPE>_*`` variables and the ``JIRA_PROJECT`` / ``JIRA_ISSUE_TYPE``
    shorthand of ``env`` (default: the process environment). Projected to
    ``BINDING_HEADER_KEYS``; with no override set every value is the descriptor's own.
    """
    if env is None:
        env = os.environ
    binding = type_registry.resolve(_TYPES, explicit_type=entry_type, env=env).binding
    return {key: binding.get(key) for key in BINDING_HEADER_KEYS}


PROVENANCE_RUBRIC_KEYS = ("repo", "ref", "path", "source", "commit")
# Mirror of bootstrap.sh CONTEXT_DIR: where the bootstrap vendors the assess-rfe checkout.
ASSESS_CONTEXT_DIR = ".context/assess-rfe"
# bootstrap.sh copies plain files (no .git) into CONTEXT_DIR and records the commit it came
# from in the sibling ".context/assess-rfe.commit" (issue #334).
RUBRIC_COMMIT_MARKER = "assess-rfe.commit"
_SHA_RE = re.compile(r"[0-9a-f]{40}")
# The bootstrap's ad-hoc overrides of the descriptor's rubric pin (bootstrap.sh REPO_SOURCE /
# REF_SOURCE): when either is set, the run scored against something other than the pin.
RUBRIC_REPO_ENV = "ASSESS_RFE_REPO"
RUBRIC_REF_ENV = "ASSESS_RFE_REF"
# git's remote-helper prefix, <transport>::<rest>: a bare transport word at the very start.
_TRANSPORT_PREFIX = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*::")


def _plugin_version():
    """The plugin manifest's ``version`` (the release marketplace users see), or None when
    the manifest next to the scripts cannot be read."""
    manifest = type_registry.PLUGIN_ROOT / ".claude-plugin" / "plugin.json"
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    version = data.get("version") if isinstance(data, dict) else None
    return version if isinstance(version, str) else None


def _head_of_checkout(root):
    """HEAD of the git checkout whose top level is exactly ``root``, or None.

    None when ``root`` is not a git checkout, when git is unavailable, and when git would
    answer from an enclosing repository -- a plugin or rubric directory that is not a
    checkout itself but sits inside one must not be attributed that repository's commit
    (Qodo on #256). A linked worktree's top level is the worktree itself, so it qualifies.
    """
    try:
        root = Path(root).resolve()
    except OSError:
        return None
    try:
        result = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--show-toplevel", "--verify", "HEAD"],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    lines = [ln for ln in result.stdout.splitlines() if ln.strip()]
    if len(lines) != 2:
        return None
    toplevel, sha = lines[0].strip(), lines[1].strip()  # the path may contain spaces
    try:
        if Path(toplevel).resolve() != root:
            return None
    except OSError:
        return None
    return sha if _SHA_RE.fullmatch(sha) else None


def _plugin_commit():
    """The commit of the rfe-creator tree the scripts run from, or None when that tree is
    not a git checkout (a marketplace install under the plugin cache) or git is unavailable.
    ``PLUGIN_ROOT`` is resolved through symlinks, so a working directory that only links
    ``scripts/`` in (the eval harness's run directory) reports the linked checkout."""
    return _head_of_checkout(type_registry.PLUGIN_ROOT)


def _repo_url(value):
    """A credential-free identity for the rubric repository, spelled as the bootstrap reads it.

    bootstrap.sh's rule: a bare ``owner/repo`` slug is a GitHub repository. The report is
    pushed to a results repository, and an ad-hoc ``ASSESS_RFE_REPO`` override may carry a
    credential, so everything that can hold one is dropped before the value is recorded:
    the userinfo of a URL (``https://user:TOKEN@host/...``) and of the scp-like spelling
    (``TOKEN@host:path``), and a URL's query and fragment (``?access_token=...``), none of
    which identify a repository. A bare slug is turned into its GitHub URL first and goes
    through the same sanitization. The host keeps its brackets and port (the netloc is cut at
    its last ``@``, never rebuilt), so an IPv6 literal cannot break the report; a URL the
    parser rejects outright, one with a non-numeric port or an "@" in its query or fragment
    (an unescaped ``?``/``#`` in the userinfo ended the authority early, leaving the
    credential in the netloc), one with no host, or one with a second URL in its path, is
    recorded as None. git's ``<transport>::<rest>`` spelling is reduced to
    ``<rest>``, and a value without a scheme separator is cut at its first query or fragment
    before anything else is read from it (an "@" after that first "?" or "#" records no
    identity, and a value that is neither scp-like nor an owner/repo slug records none).
    """
    if not value:
        return value
    # git's remote-helper spelling, <transport>::<rest> (bootstrap.sh passes it through), in
    # front of a URL or an scp-like value alike: the identity is what follows the prefix,
    # sanitized on its own. Only a value that STARTS with a bare transport word and "::" has a
    # prefix; a "::" anywhere else (a path, a query) is just part of the value.
    prefix = _TRANSPORT_PREFIX.match(value)
    if prefix:
        return _repo_url(value[prefix.end() :]) or None
    if "://" in value:
        try:
            parts = urlsplit(value)
        except ValueError:
            # A URL the parser rejects (an unmatched IPv6 bracket, say) cannot be made
            # credential-free, so no identity is recorded -- never the raw value, and never
            # an exception that would cost the whole report.
            return None
        try:
            parts.port  # noqa: B018 -- reading it is the check: a non-numeric port raises
        except ValueError:
            # A colon-separated userinfo cut off from the host by an unescaped "?" or "#"
            # leaves the credential in the netloc, and its tail reads as a non-numeric port.
            return None
        if "@" in parts.query or "@" in parts.fragment:
            # The authority was ended early by an unescaped delimiter inside the userinfo,
            # so the real host (and the rest of the credential) sits in the query/fragment.
            return None
        if not parts.netloc or "://" in parts.path or "@" in parts.path:
            # Nothing a host could be cut from, or a second URL (with whatever it carries)
            # hiding in the path: not safely normalizable, so no identity.
            return None
        netloc = parts.netloc.rsplit("@", 1)[-1]
        return urlunsplit((parts.scheme, netloc, parts.path, "", ""))
    # An "@" after the first "?" or "#" is either in the query or in a userinfo that holds the
    # delimiter; the two cannot be told apart, so no identity (the URL branch's policy).
    delimiter = re.search(r"[?#]", value)
    if delimiter and "@" in value[delimiter.end() :]:
        return None
    # A query or fragment (``?access_token=...``) identifies no repository, and may itself hold
    # a ":" or a "::": cut it FIRST, before the userinfo and host:path are read.
    value = value[: delimiter.start()] if delimiter else value
    if not value:
        return None  # nothing usable left
    if "@" in value or ":" in value:
        # scp-like git spelling, [userinfo@]host:path. Everything up to the LAST "@" is
        # userinfo (a token may itself hold a ":"), so only the part after it is kept.
        candidate = value.rpartition("@")[2] if "@" in value else value
        m = re.fullmatch(r"([^/:\s]+):(.+)", candidate)
        if not m:
            return None  # not safely normalizable: no identity rather than the raw value
        path = m.group(2)
        if "@" in path:
            return None  # not safely normalizable: no identity
        return f"{m.group(1)}:{path}"
    # A bare owner/repo slug is a GitHub repository; the URL it stands for is sanitized like
    # any other, so a query or fragment riding on the slug is dropped too. Only an owner/repo
    # slug qualifies: anything else is not safely a repository, so no identity.
    if not re.fullmatch(r"[A-Za-z0-9._-]+/[A-Za-z0-9._-]+", value):
        return None
    return _repo_url(f"https://github.com/{value}")


def _materialized_commit(root):
    """The commit bootstrap.sh recorded for a materialized rubric tree, or None.

    The bootstrap fetches the rubric repository into a per-run temporary directory outside
    the workspace and copies plain files into ``.context/assess-rfe`` (issue #334), writing
    the revision beside it as ``.context/assess-rfe.commit``. Absent or malformed -> None.
    """
    try:
        tree = Path(root)
        if not tree.is_dir():
            return None
        value = (tree.parent / RUBRIC_COMMIT_MARKER).read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return None
    return value if _SHA_RE.fullmatch(value) else None


def _rubric_provenance(entry_type, env=None, context_dir=None, workspace_root=None):
    """What the run scored against: the rubric the bootstrap was asked for and the checkout
    it left behind. ``repo`` and ``ref`` are the descriptor's ``pipeline.rubric`` pin unless
    the bootstrap's ad-hoc overrides (``ASSESS_RFE_REPO`` / ``ASSESS_RFE_REF``) were set, which
    ``source`` records (``descriptor`` or ``env``), spelled as the bootstrap spells them.
    ``commit`` is HEAD of the vendored checkout in ``context_dir`` (bootstrap.sh CONTEXT_DIR)
    when it is a git checkout of its own -- the revision the scorer read, whatever was
    requested -- else the commit the bootstrap recorded for the materialized tree (#334), and
    None when there is neither (the bootstrap then proceeded with the files as they were and
    said so in its log). A default ``context_dir`` is looked up under ``workspace_root`` (the
    working directory when None), where the bootstrap vendored it for the workspace the
    artifacts belong to."""
    if env is None:
        env = os.environ
    if context_dir is None:
        context_dir = os.path.join(workspace_root or os.getcwd(), ASSESS_CONTEXT_DIR)
    desc = _TYPES.get(entry_type)
    repo_override = env.get(RUBRIC_REPO_ENV) or None
    ref_override = env.get(RUBRIC_REF_ENV) or None
    if ref_override:
        # Like the repo, the override is written to a pushed report: only a plausible git ref
        # name (branch, tag, SHA) is recorded, never something that can carry a credential.
        # ``source`` still reads "env", so the report shows an override was in effect.
        ref = ref_override if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]*", ref_override) else None
    else:
        ref = desc.get("pipeline.rubric.ref", None)
    return {
        "repo": _repo_url(repo_override or desc.get("pipeline.rubric.repo", None)),
        "ref": ref,
        "path": desc.get("pipeline.rubric.path", None),
        "source": "env" if (repo_override or ref_override) else "descriptor",
        "commit": _head_of_checkout(context_dir) or _materialized_commit(context_dir),
    }


def _provenance_header(entry_type, env=None, workspace_root=None):
    """The ``provenance`` header (AISDLC-193): what judged this run. ``pipeline_version``
    is the plugin manifest's version and ``pipeline_commit`` the checkout's own commit (None
    outside a git checkout); ``rubric`` is what the scorer read -- see _rubric_provenance.
    A rubric or descriptor change can then be told apart from a model change after the
    fact, from the report alone. Additive under ``report_schema_version`` 1: readers that
    predate it ignore it. ``workspace_root`` is where the rubric checkout is looked up."""
    return {
        "pipeline_version": _plugin_version(),
        "pipeline_commit": _plugin_commit(),
        "rubric": _rubric_provenance(entry_type, env=env, workspace_root=workspace_root),
    }


def _process_ids():
    """The ids the run was to process (PROCESS_IDS_FILE, one per line), or none."""
    try:
        with open(PROCESS_IDS_FILE, encoding="utf-8") as f:
            return [ln.strip() for ln in f if ln.strip()]
    except OSError:
        return []


def _setup_error():
    """The SETUP fail-fast diagnosis of the run this report closes, prefixed, or None.
    Read from SETUP_ERROR_FILE in the working directory (the pipeline's tmp/), which only
    exists between pipeline_state._fail_setup and the next init. The marker is written whole
    or not at all (a rename into place), so an existing one that is empty or cannot be read
    is a failure whose text was lost, never "no failure": submit gates its Jira writes on
    this answer, and an absent marker is the only thing that means a sound SETUP."""
    try:
        with open(SETUP_ERROR_FILE, encoding="utf-8") as f:
            text = f.read().strip()
    except FileNotFoundError:
        return None
    except OSError as exc:
        text = (
            f"marker {SETUP_ERROR_FILE} unreadable ({type(exc).__name__}); the diagnosis is"
            " in the pipeline log"
        )
    if not text:
        text = f"marker {SETUP_ERROR_FILE} is empty; the diagnosis is in the pipeline log"
    return text if text.startswith(SETUP_FAILED_PREFIX) else f"{SETUP_FAILED_PREFIX} {text}"


def _parse_run_id(start_time):
    """Derive run_id from a timestamp. Accepts YYYYMMDD-HHMMSS or ISO format."""
    if re.match(r"^\d{8}-\d{6}$", start_time):
        return start_time
    return datetime.fromisoformat(start_time.replace("Z", "+00:00")).strftime("%Y%m%d-%H%M%S")


def build_report(
    ids,
    start_time,
    batch_size=0,
    retried_ids=None,
    retry_success_ids=None,
    artifacts_dir=None,
    entry_type="rfe",
    report_stage="pre_submit",
):
    if report_stage not in REPORT_STAGES:
        # argparse guards the CLI; this guards programmatic callers. Consumers switch on this
        # field, so an unknown value must fail at write time, not at the reader.
        raise ValueError(f"unsupported report stage: {report_stage!r} (expected {REPORT_STAGES})")
    if artifacts_dir is None:
        artifacts_dir = DEFAULT_ARTIFACTS_DIR
    if retried_ids is None:
        retried_ids = []
    if retry_success_ids is None:
        retry_success_ids = []
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    config = TYPE_CONFIG[entry_type]
    score_fields = config["score_fields"]
    reviews_dir = os.path.join(artifacts_dir, config["reviews_dir"])

    # Expand ID list to include split children discovered from task files
    tasks = list(config["scan_tasks"](artifacts_dir))
    children_map = split_children_map(artifacts_dir, config, tasks=tasks)
    task_map = _task_map(tasks, config)
    all_children = [c for kids in children_map.values() for c in kids]
    expanded_ids = list(ids) + [c for c in all_children if c not in ids]
    setup_error = _setup_error()
    if setup_error:
        # A SETUP failure ends the run at its first batch: the ids of later batches have no
        # task or review yet. They failed for the same reason and are reported with it.
        for pid in _process_ids():
            if pid not in expanded_ids:
                expanded_ids.append(pid)
    # ...and every task file the run left behind. The CLI's default population
    # scans the REVIEWS directory, so an item whose review was never written —
    # or was cleared for a reassess cycle that never ran — simply vanished
    # from the report while its task file sat in the run: RHAIRFE-3201 was
    # marked processed yet absent from all 77 entries (RHAIFIRST-582). Tasks
    # without a review land in the review-file-not-found error path below.
    known = set(expanded_ids)
    expanded_ids += [tid for tid in task_map if tid not in known]
    known.update(task_map)
    # A task file torn mid-write (orchestrator killed) fails the frontmatter
    # scan and would vanish the same way — recover the id from the filename,
    # which is {ID}.md for every task the pipeline writes.
    expanded_ids += sorted(
        tid for tid in _ids_from_filenames(artifacts_dir, config) if tid not in known
    )

    per_item = []
    before_totals = {f: [] for f in score_fields}
    after_totals = {f: [] for f in score_fields}
    before_score_list, after_score_list = [], []
    counts = {"passed": 0, "failed": 0, "split": 0, "blocked": 0, "reclassify": 0, "errors": 0}

    for item_id in expanded_ids:
        if entry_type == "rfe":
            review_path = find_review_file(artifacts_dir, item_id)
        else:
            review_path = os.path.join(reviews_dir, f"{item_id}-review.md")
            if not os.path.exists(review_path):
                review_path = None
        # The pre-migration derivation of tracker_ref: the id itself when it carries one
        # of the type's tracker key prefixes. Error entries carry tracker_ref too and keep
        # this derivation — it needs nothing but the id, so without it these are the only
        # rows a consumer would still have to prefix-sniff.
        fallback_ref = item_id if _is_tracker_key(item_id, config) else None

        if not review_path:
            if setup_error:
                per_item.append(
                    {"id": item_id, "tracker_ref": fallback_ref, "failed_reason": setup_error}
                )
                counts["failed"] += 1
                continue
            per_item.append(
                {"id": item_id, "tracker_ref": fallback_ref, "error": "review file not found"}
            )
            counts["errors"] += 1
            continue
        try:
            data, _ = read_frontmatter(review_path)
            # read_frontmatter normalizes missing/empty/non-mapping frontmatter
            # to {} — which would sail through as a normal entry with score 0
            # and recommendation 'revise', silently dragging the averages.
            if not isinstance(data, dict) or not data:
                raise ValueError("review frontmatter is missing, empty or not a mapping")
            # Deliberately narrower than full schema validation: an aggregator
            # has to tolerate field drift across review vintages (historical
            # re-scoring), but a review whose score is not an integer would
            # feed a phantom value into every average. Note error stubs are
            # written schema-complete with score=0, so they pass and count as
            # failed — which is their design.
            if not _usable_score(data.get("score")):
                raise ValueError(f"review has no usable score (got {data.get('score')!r})")
            # Every other numeric the aggregates consume gets the same rule: a
            # single malformed value would otherwise reach avg()'s sum() and
            # abort the WHOLE report over one corrupt review, instead of that
            # review becoming an error entry.
            if data.get("before_score") is not None and not _usable_score(data["before_score"]):
                raise ValueError(f"review has unusable before_score ({data['before_score']!r})")
            for field_name in ("scores", "before_scores"):
                members = data.get(field_name)
                if isinstance(members, dict):
                    bad = {
                        k: v
                        for k, v in members.items()
                        if k in score_fields and not _usable_score(v)
                    }
                    if bad:
                        raise ValueError(f"review has unusable {field_name} members: {bad!r}")
        except Exception as e:
            per_item.append({"id": item_id, "tracker_ref": fallback_ref, "error": str(e)})
            counts["errors"] += 1
            continue

        entry = {"id": item_id}

        # The canonical remote reference (work-item-types-unified.md §5): read from
        # the task frontmatter when the artifact carries it (stamped at fetch and at
        # rename), null while no ticket exists. A pre-migration artifact has no
        # field and falls back to the derivation above. Consumers must never
        # infer "is this a real ticket" from the id prefix again.
        task_fm = task_map.get(item_id)
        fm_ref = _frontmatter_tracker_ref(task_fm)
        entry["tracker_ref"] = fm_ref if fm_ref is not None else fallback_ref

        # A local-id node that was split again is a structural stepping stone —
        # archived, never submitted, its children re-parented at submit time by
        # split_submit._collect_leaves. Everything else is a leaf. Absent means
        # the task file was not found, so the role could not be determined. An
        # artifact carrying tracker_ref is a ticket whatever its id looks like;
        # without the field the id's local prefix decides, as before.
        if task_fm is not None:
            task_status = task_fm.get("status")
            is_local_id = fm_ref is None and item_id.startswith(config["local_prefix"])
            entry["role"] = "intermediary" if is_local_id and task_status == "Archived" else "leaf"

        # Provenance: the pre-submission id, persisted by the rename. Only
        # meaningful once the entry id has become the Jira key.
        local_id = data.get("local_id")
        if local_id and local_id != item_id:
            entry["local_id"] = local_id

        rec = data.get("recommendation", "revise")
        entry["recommendation"] = rec
        entry["auto_revised"] = data.get("auto_revised", False)

        for field in config["extra_entry_fields"]:
            val = data.get(field)
            if val is not None:
                entry[field] = val

        score = data.get("score", 0)
        entry["after_score"] = score
        after_score_list.append(score)

        before = data.get("before_score")
        if before is not None:
            entry["before_score"] = before
        # An item that was never revised has no before_score, but its "before"
        # is its "after". Averaging only the revised items would compare two
        # different populations and report a phantom regression.
        before_score_list.append(before if before is not None else score)

        if data.get("auto_revised") and before is not None and before != score:
            entry["revision_cycles"] = 1
        else:
            entry["revision_cycles"] = 0

        scores = data.get("scores")
        scores = scores if isinstance(scores, dict) else {}
        before_scores = data.get("before_scores")
        before_scores = before_scores if isinstance(before_scores, dict) else {}
        for f in score_fields:
            if f in scores:
                after_totals[f].append(scores[f])
                # Same rule as before_score_list above: an unrevised item's
                # "before" is its "after", so a criterion with no recorded
                # before falls back to its own score. A criterion present
                # only in before_scores is counted on neither side — on one
                # side it would compare different populations again.
                before_totals[f].append(before_scores.get(f, scores[f]))

        kids = children_map.get(item_id)
        if kids:
            entry["children"] = kids

        # A refused or held split recommended `split` but produced nothing in Jira.
        # Read the outcome submit.py recorded rather than re-deriving it here — the
        # cap lives in split_submit and refusal has more than one cause.
        review_error = data.get("error") or ""
        blocked_reason = None
        failed_reason = None
        if review_error.startswith(SETUP_FAILED_PREFIX) or setup_error:
            # SETUP fail-fast, checked FIRST: the stub (or, for an id whose stub could not
            # be written, the run-level diagnosis) says the type was broken before any
            # scoring wave ran. Whatever older marker the review carries -- a restored
            # split_held: or revision_interrupted: from an earlier run -- says nothing
            # about this run, so it is neither blocked nor failed for that old reason.
            # failed_reason, not error: bootstrap_snapshot reads neither as processed,
            # and the diagnosis stays legible next to whatever review the id carried.
            failed_reason = (
                review_error if review_error.startswith(SETUP_FAILED_PREFIX) else setup_error
            )
            entry["failed_reason"] = failed_reason
        elif review_error.startswith(
            (SPLIT_REFUSED_PREFIX, REVISION_INTERRUPTED_PREFIX, SPLIT_HELD_PREFIX)
        ):
            blocked_reason = data.get("needs_attention_reason") or review_error
            entry["blocked_reason"] = blocked_reason
        elif review_error.startswith((SPLIT_FAILED_PREFIX, SPLIT_NOT_ATTEMPTED_PREFIX)):
            # A crashed split still carries recommendation: split — counting
            # it as a successful split reported the crash as an outcome
            # (RHAIFIRST-571). Not an `error` entry: the review is fully
            # readable and the entry keeps its scores; failed_reason marks
            # the disposition.
            failed_reason = data.get("needs_attention_reason") or review_error
            entry["failed_reason"] = failed_reason

        if blocked_reason:
            counts["blocked"] += 1
        elif failed_reason:
            counts["failed"] += 1
        elif rec == "split":
            counts["split"] += 1
        elif rec == "reclassify":
            # Held for a human: the review found the item reads as another registered type
            # (review-rules.md, misfiled item). Deliberately NOT blocked: submit.py's
            # Label-only path marked it processed and set its status, and an entry with no
            # outcome key (error / failed_reason / blocked_reason) is what bootstrap_snapshot
            # reads as processed too, so the two snapshots agree (RHAIFIRST-571). Not passed
            # either: nothing was approved, whatever `pass` says. Submit-time markers above
            # (a hold, a setup failure) still outrank the recommendation.
            counts["reclassify"] += 1
        elif data.get("pass", False):
            counts["passed"] += 1
        else:
            counts["failed"] += 1

        per_item.append(entry)

    def avg(lst):
        return round(sum(lst) / len(lst), 1) if lst else 0.0

    results = {**counts}
    if entry_type == "rfe":
        results["retried"] = len(retried_ids)
        results["retry_successes"] = len(retry_success_ids)

    report = {
        "report_schema_version": REPORT_SCHEMA_VERSION,
        "type": entry_type,
        "report_stage": report_stage,
        # Additive (design §3.2.1 rule e, PR-3 D11): the effective tracker binding the run
        # wrote under, after the self-describing header and before everything else, whose
        # order is unchanged. Readers that predate it ignore it (bootstrap_snapshot reads
        # ``type`` and the item list only); no schema version bump.
        "binding": _binding_header(entry_type),
        # Additive too (AISDLC-193): the commit, plugin version and rubric pin that judged
        # the run, right after the binding; no schema version bump.
        # The rubric checkout sits in the workspace root: the parent of the artifacts
        # directory (the current directory in every standard invocation).
        "provenance": _provenance_header(
            entry_type, workspace_root=os.path.dirname(os.path.abspath(artifacts_dir))
        ),
        "run_id": _parse_run_id(start_time),
        "started": start_time,
        "completed": now,
        "input_count": len(ids),
        "results": results,
        "before_scores_avg": {
            "total": avg(before_score_list),
            **{f: avg(before_totals[f]) for f in score_fields},
        },
        "after_scores_avg": {
            "total": avg(after_score_list),
            **{f: avg(after_totals[f]) for f in score_fields},
        },
        config["item_key"]: per_item,
        "errors": [e for e in per_item if "error" in e],
    }
    if entry_type == "rfe":
        report["batch_size"] = batch_size
    if setup_error:
        # Additive, last: the run-level reason every entry above failed.
        report["setup_error"] = setup_error
    return report


def main():
    parser = argparse.ArgumentParser(description="Generate auto-fix run report")
    parser.add_argument(
        "--start-time", required=True, help="Timestamp (YYYYMMDD-HHMMSS or ISO format)"
    )
    parser.add_argument("--batch-size", type=int, default=5)
    parser.add_argument("--retried", default="", help="Comma-separated retried IDs")
    parser.add_argument("--retry-successes", default="", help="Comma-separated retry success IDs")
    parser.add_argument(
        "--artifacts-dir",
        default=None,
        help="Artifacts directory (default: ./artifacts)",
    )
    parser.add_argument("--ids-file", help="Read IDs from a file (one per line)")
    parser.add_argument(
        "--type",
        type=type_registry.type_arg(_TYPES),
        choices=_TYPES.choices(),
        default="rfe",
        help="Entry type (default: rfe)",
    )
    parser.add_argument(
        "--report-stage",
        choices=REPORT_STAGES,
        default="pre_submit",
        help=(
            "Whether per-entry values are final. The pipeline's REPORT phase runs "
            "before submit, so it writes pre_submit; submit.py regenerates with "
            "final (default: pre_submit)"
        ),
    )
    parser.add_argument("ids", nargs="*", help="IDs (default: scan review files)")
    args = parser.parse_args()

    artifacts_dir = args.artifacts_dir or DEFAULT_ARTIFACTS_DIR
    config = TYPE_CONFIG[args.type]

    ids = resolve_ids(args.ids, args.ids_file)
    if not ids:
        # A run that reviewed nothing still gets a zero-count report. Only a
        # missing reviews directory is an error — unless the SETUP marker explains it: a run
        # whose every stub write failed has no reviews directory, and build_report then lists
        # every id of the run's process-ids file with the setup_failed diagnosis.
        reviews_dir = os.path.join(artifacts_dir, config["reviews_dir"])
        if os.path.isdir(reviews_dir):
            ids = [
                f.replace("-review.md", "")
                for f in sorted(os.listdir(reviews_dir))
                if f.endswith("-review.md")
            ]
        elif _setup_error() is not None:
            ids = []
        else:
            parser.error(f"no IDs provided and no reviews directory at {reviews_dir}")

    retried = [x for x in args.retried.split(",") if x]
    retry_ok = [x for x in args.retry_successes.split(",") if x]

    try:
        report = build_report(
            ids,
            args.start_time,
            batch_size=args.batch_size,
            retried_ids=retried,
            retry_success_ids=retry_ok,
            artifacts_dir=artifacts_dir,
            entry_type=args.type,
            report_stage=args.report_stage,
        )
    except type_registry.RegistryError as exc:
        # A malformed binding override (RFE_CREATOR_BINDING_<TYPE>_* / JIRA_PROJECT): the
        # binding header cannot be computed, and a report that misstates where the run wrote
        # is worse than none (design §3.2.1 g: a hard failure, not a warning).
        print(f"Error: {exc.args[0] if exc.args else exc}", file=sys.stderr)
        sys.exit(1)

    out_dir = os.path.join(artifacts_dir, "auto-fix-runs")
    os.makedirs(out_dir, exist_ok=True)
    prefix = config["output_prefix"]
    out_path = os.path.join(out_dir, f"{prefix}{report['run_id']}.yaml")

    with open(out_path, "w", encoding="utf-8") as f:
        yaml.dump(report, f, default_flow_style=False, sort_keys=False, allow_unicode=True)

    print(out_path)


if __name__ == "__main__":
    main()
