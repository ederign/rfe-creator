"""Save and restore cumulative review state across re-assessment cycles.

Saves before_scores, the auto_revised flag, the auto_revised_cycle marker, the first review's
split verdict (before_recommendation), a
classification needs-attention flag (AISDLC-191) and revision history to a JSON state file before
re-review, then restores them after
the new review file is written. The re-review recreates the review file from
scratch, so the flag would otherwise fall back to the schema default (false) for
every re-reviewed item; submit.py derives the auto-revised Jira label from it.

Usage:
    python3 scripts/preserve_review_state.py save <ID> [<ID> ...]
    python3 scripts/preserve_review_state.py restore [--keep-state] <ID> [<ID> ...]
    python3 scripts/preserve_review_state.py cleanup <ID> [<ID> ...]

``restore`` is idempotent: it only raises ``auto_revised`` and
``auto_revised_cycle``, fills ``before_*`` and prepends the saved history when it
is not already there, so it can run
again after a late review-agent write (AISDLC-33). With ``--keep-state`` the
state file survives the restore for that later re-application; the pipeline's
COLLECT reconcile (``scripts/reconcile_reviews.py``) does the final restore and
removes it. ``cleanup`` removes state files without touching the review.
"""

import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(__file__))
import type_registry
from artifact_utils import classification_sentence, read_frontmatter, update_frontmatter

_TYPES = type_registry.load()


def _descriptor(item_id):
    """The type that owns ``item_id``; anything unrecognised is an rfe (the default branch of
    the prefix sniff this replaces)."""
    return _TYPES.detect(item_id) or _TYPES.get("rfe")


# Artifacts root for callers that do not run from the workspace (submit.py --artifacts-dir);
# None keeps the workspace-relative "artifacts/<reviews>" paths every pipeline step uses.
ARTIFACTS_ROOT = None


def set_artifacts_root(root):
    """Resolve review and state paths under ``root`` instead of the workspace (None resets)."""
    global ARTIFACTS_ROOT
    ARTIFACTS_ROOT = root


def _reviews_dir(item_id):
    desc = _descriptor(item_id)
    if ARTIFACTS_ROOT:
        return os.path.join(ARTIFACTS_ROOT, desc.dirs(form="bare")["reviews"])
    return desc.dirs()["reviews"]


def _schema(item_id):
    return f"{_descriptor(item_id).name}-review"


def validate_item_id(item_id):
    """Refuse an id that is not a plain file-name stem (absolute, empty, or with a path
    component): the pipeline validates ids before calling, this guards direct CLI use."""
    if (
        not isinstance(item_id, str)
        or not item_id
        or item_id in (".", "..")
        or os.path.isabs(item_id)
        or os.path.basename(item_id) != item_id
    ):
        raise ValueError(f"invalid item id: {item_id!r}")
    return item_id


def state_path(item_id):
    return os.path.join(_reviews_dir(validate_item_id(item_id)), f"{item_id}-review-state.json")


def review_path(item_id):
    return os.path.join(_reviews_dir(validate_item_id(item_id)), f"{item_id}-review.md")


def extract_revision_history(filepath):
    """Extract the ## Revision History section content from a review file."""
    with open(filepath) as f:
        content = f.read()

    # Skip frontmatter
    if content.startswith("---"):
        end = content.find("---", 3)
        if end != -1:
            content = content[end + 3 :].lstrip("\n")

    # Find ## Revision History section
    match = re.search(r"^## Revision History\s*\n(.*)", content, re.MULTILINE | re.DOTALL)
    if not match:
        return ""

    section = match.group(1)

    # Trim at the next ## heading (if any)
    next_heading = re.search(r"^## ", section, re.MULTILINE)
    if next_heading:
        section = section[: next_heading.start()]

    return section.strip()


def _cycle_marker(value):
    """``value`` when it is a revise-pass marker (a non-negative int), else None."""
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


def _classification_flag(data):
    """The classification flag to save from review frontmatter ``data``, or None.

    A flag sourced to classification is saved with its reason as is. Another source may hold
    the field while its reason still carries the classification sentence (the restore appends
    it to a fresh flag of another source, and a later save would otherwise lose it): that
    sentence is saved as the reason.
    """
    reason = data.get("needs_attention_reason")
    if data.get("needs_attention_source") == "classification":
        return {"reason": reason}
    sentence = classification_sentence(reason)
    if sentence is not None:
        return {"reason": sentence}
    return None


def save(rfe_id):
    """Save before_scores, the flag, its pass marker and revision history to a state file."""
    rpath = review_path(rfe_id)
    if not os.path.exists(rpath):
        print(f"SKIP={rfe_id} (no review file)")
        return

    data, _ = read_frontmatter(rpath)
    state = {
        "before_score": data.get("before_score"),
        "before_scores": data.get("before_scores"),
        # Verified by check_revised.py --batch (FIXUP) before this save runs.
        "auto_revised": bool(data.get("auto_revised", False)),
        # The revise pass the agent recorded as complete (AISDLC-275); None when it wrote
        # none. Saved as the agent wrote it, never derived.
        "auto_revised_cycle": _cycle_marker(data.get("auto_revised_cycle")),
        "revision_history": extract_revision_history(rpath),
        # AISDLC-191: a classification flag ("likely an Initiative ...") is a human's call,
        # never cleared automatically; the re-review reads the revised text, which may no
        # longer read as the other type, so the flag survives only through this file.
        # The recommendation is NOT carried: a review that says `reclassify` is never
        # revised (filter_for_revision.py skips it first) and never re-reviewed within a
        # run (collect_recommendations.py --reassess buckets it DONE), so the verdict is
        # never overwritten and there is nothing to restore.
        "classification_flag": _classification_flag(data),
        # The first review's split verdict, kept by split_collect.py before its rewrite to
        # revise; a re-review writes a fresh review that would otherwise drop it.
        "before_recommendation": data.get("before_recommendation"),
    }

    spath = state_path(rfe_id)
    with open(spath, "w") as f:
        json.dump(state, f, indent=2)

    print(f"SAVED={rfe_id}")


def restore(rfe_id, keep_state=False):
    """Restore before_scores, the flag, its pass marker and the revision history from the
    state file.

    Idempotent. ``keep_state`` leaves the state file in place so the restore can be
    re-applied later (the pipeline's REASSESS_RESTORE); the default removes it.
    """
    spath = state_path(rfe_id)
    if not os.path.exists(spath):
        print(f"SKIP={rfe_id} (no state file)")
        return

    with open(spath) as f:
        state = json.load(f)

    rpath = review_path(rfe_id)
    if not os.path.exists(rpath):
        print(f"SKIP={rfe_id} (no review file to restore into)")
        return

    # Restore before_scores and the auto_revised flag via frontmatter
    fm_updates = {}
    if state.get("before_score") is not None:
        fm_updates["before_score"] = state["before_score"]
    if state.get("before_scores"):
        fm_updates["before_scores"] = state["before_scores"]
    # The first review's verdict is set once and never changes: restore it only where the
    # fresh review has none. A state file written before this key existed restores nothing.
    if state.get("before_recommendation") is not None:
        current, _ = read_frontmatter(rpath)
        if current.get("before_recommendation") is None:
            fm_updates["before_recommendation"] = state["before_recommendation"]
    # Only ever raise the flag: the fresh review defaults it to false, and a
    # revision that happened in an earlier cycle stays a revision. A state file
    # written before this key existed simply leaves the flag alone.
    if state.get("auto_revised"):
        fm_updates["auto_revised"] = True
    # The pass marker likewise only rises, and only to the value a revise agent wrote (the
    # saved one): a revise pass that completed after the save (REASSESS_REVISE, before the
    # COLLECT reconcile re-applies this file) keeps its higher marker, and no marker is
    # ever made up. submit.py holds a changed body whose marker is behind the last
    # launched pass (§5.12), so forging one would publish an interrupted revision.
    saved_cycle = _cycle_marker(state.get("auto_revised_cycle"))
    if saved_cycle is not None:
        current, _ = read_frontmatter(rpath)
        current_cycle = _cycle_marker(current.get("auto_revised_cycle"))
        if current_cycle is None or current_cycle < saved_cycle:
            fm_updates["auto_revised_cycle"] = saved_cycle
    # A saved classification flag is re-raised when the fresh review carries no flag (no
    # needs_attention, or no source). A fresh review that raised its own classification flag
    # keeps its own reason. A fresh flag of another source keeps that source and reason, and
    # the saved classification sentence is appended to the reason (once), so the human's
    # classification call is not lost behind the other flag.
    saved_flag = state.get("classification_flag")
    if isinstance(saved_flag, dict):
        current, _ = read_frontmatter(rpath)
        fresh_source = current.get("needs_attention_source")
        saved_reason = saved_flag.get("reason")
        if not current.get("needs_attention") or not fresh_source:
            fm_updates["needs_attention"] = True
            fm_updates["needs_attention_source"] = "classification"
            fm_updates["needs_attention_reason"] = saved_reason
            # The held-item rule keys on the recommendation alone (submit, revise, split and
            # auto-approval never look at the flag), so the re-raised flag must carry it.
            fm_updates["recommendation"] = "reclassify"
        elif fresh_source != "classification" and isinstance(saved_reason, str) and saved_reason:
            fresh_reason = current.get("needs_attention_reason")
            fresh_reason = fresh_reason if isinstance(fresh_reason, str) else ""
            # Same hold rule as above: the other source keeps its flag, but the carried
            # classification call must still keep the item out of revise, split and approve.
            fm_updates["recommendation"] = "reclassify"
            if classification_sentence(fresh_reason) is None:
                fm_updates["needs_attention_reason"] = (
                    f"{fresh_reason}; {saved_reason}" if fresh_reason else saved_reason
                )
    if fm_updates:
        update_frontmatter(rpath, fm_updates, _schema(rfe_id))

    # Restore revision history
    saved_history = state.get("revision_history", "").strip()
    if saved_history:
        with open(rpath) as f:
            content = f.read()

        # Find ## Revision History and prepend saved history — once: a second restore
        # over a review that already carries it must not duplicate the entries. A review
        # written without the heading gets it appended: the saved history is the only copy.
        marker = "## Revision History"
        idx = content.find(marker)
        if idx == -1:
            content = content.rstrip("\n") + f"\n\n{marker}\n{saved_history}\n"
            with open(rpath, "w") as f:
                f.write(content)
        elif saved_history not in extract_revision_history(rpath):
            after_marker = idx + len(marker)
            # Get current revision history (new pass content)
            current_after = content[after_marker:]
            # Rebuild: marker + saved history + new content
            content = (
                content[:after_marker] + "\n" + saved_history + "\n" + current_after.lstrip("\n")
            )
            with open(rpath, "w") as f:
                f.write(content)

    if not keep_state:
        os.remove(spath)
    print(f"RESTORED={rfe_id}")


def cleanup(rfe_id):
    """Remove the state file, if any, without touching the review."""
    spath = state_path(rfe_id)
    if os.path.exists(spath):
        os.remove(spath)
        print(f"CLEANED={rfe_id}")
    else:
        print(f"SKIP={rfe_id} (no state file)")


def main():
    if len(sys.argv) < 3:
        print("Usage: preserve_review_state.py save|restore <ID> [<ID> ...]", file=sys.stderr)
        sys.exit(2)

    action = sys.argv[1]
    ids = sys.argv[2:]
    keep_state = "--keep-state" in ids
    ids = [i for i in ids if i != "--keep-state"]

    if action == "save":
        for rfe_id in ids:
            save(rfe_id)
    elif action == "restore":
        for rfe_id in ids:
            restore(rfe_id, keep_state=keep_state)
    elif action == "cleanup":
        for rfe_id in ids:
            cleanup(rfe_id)
    else:
        print(f"Unknown action: {action}", file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()
