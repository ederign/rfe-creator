#!/usr/bin/env python3
"""Tests for scripts/submit.py --type initiative — dry-run unit tests."""

import os
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import type_registry  # noqa: E402

# The registered Initiative type: the sole member of the `initiative` family (AISDLC-851);
# `--type initiative` is the family alias, kept below as a CLI input.
MEMBER = "initiative-rhaistrat"

SCRIPT = os.path.join(os.path.dirname(__file__), "..", "scripts", "submit.py")


def _write(path, content):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(content)


def _clean_env(**extra):
    """The developer's registry seams and the headless/CI markers stay out of subprocess runs
    (an RFE_CREATOR_EXTRA_TYPES root would change the --type choices; a runner's ``CI`` would
    gate it)."""
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("RFE_CREATOR_") and k not in type_registry.HEADLESS_MARKER_VARS
    }
    env.update(extra)
    return env


FAKE_CREDS = {
    "JIRA_SERVER": "https://fake.atlassian.net",
    "JIRA_USER": "fake@example.com",
    "JIRA_TOKEN": "fake-token",
}
NO_CREDS = {"JIRA_SERVER": "", "JIRA_USER": "", "JIRA_TOKEN": ""}


def _run_submit(artifacts_dir, extra_flags=None):
    """Run submit.py --type initiative --dry-run and return stdout."""
    env = _clean_env(**FAKE_CREDS)
    cmd = [
        "python3",
        SCRIPT,
        "--type",
        "initiative",
        "--dry-run",
        "--artifacts-dir",
        artifacts_dir,
    ]
    if extra_flags:
        cmd.extend(extra_flags)
    result = subprocess.run(cmd, capture_output=True, text=True, env=env)
    return result.stdout, result.stderr, result.returncode


TASK_FM = """\
---
initiative_id: {initiative_id}
title: Test Initiative
priority: Major
status: Ready
---

## Problem Statement

Users need a unified model serving platform.

## Acceptance Criteria

- Platform supports multi-model inference
"""

REVIEW_FM = """\
---
initiative_id: {initiative_id}
score: 9
pass: true
recommendation: submit
feasibility: feasible
auto_revised: {auto_revised}
needs_attention: false
alignment: {alignment}
scores:
  what: 2
  why: 2
  scope: 2
  open_to_how: 2
  right_sized: 1
---

## Assessor Feedback
Looks good.
"""

REJECT_REVIEW_FM = """\
---
initiative_id: {initiative_id}
score: 3
pass: false
recommendation: reject
feasibility: feasible
auto_revised: false
needs_attention: false
scores:
  what: 0
  why: 1
  scope: 1
  open_to_how: 1
  right_sized: 0
---

## Assessor Feedback
Does not meet rubric.
"""


@pytest.fixture
def art_dir(tmp_path):
    """Create a minimal artifacts directory for initiative tests."""
    for d in ["initiatives", "initiative-reviews", "initiative-originals"]:
        os.makedirs(tmp_path / d)
    orig = os.getcwd()
    os.chdir(tmp_path)
    yield str(tmp_path)
    os.chdir(orig)


def _default_review(initiative_id, auto_revised="false", alignment="strong"):
    return REVIEW_FM.format(
        initiative_id=initiative_id,
        auto_revised=auto_revised,
        alignment=alignment,
    )


class TestUnrevisedFlagGuard:
    def test_set_flag_on_unchanged_text_is_lowered_before_labels(self, art_dir):
        """The submit-time content guard runs for every type: a set auto_revised on an
        initiative whose body equals its original is lowered before the label is derived."""
        body = "## Objective\n\nSame content.\n"
        _write(f"{art_dir}/initiative-originals/RHAISTRAT-1234.md", body)
        _write(
            f"{art_dir}/initiatives/RHAISTRAT-1234.md",
            f"---\ninitiative_id: RHAISTRAT-1234\ntitle: Test Initiative\n"
            f"priority: Major\nstatus: Ready\n---\n{body}",
        )
        _write(
            f"{art_dir}/initiative-reviews/RHAISTRAT-1234-review.md",
            _default_review("RHAISTRAT-1234", auto_revised="true"),
        )

        stdout, _, rc = _run_submit(art_dir)
        assert rc == 0
        assert (
            "Lowered auto_revised on 1 item(s) whose text equals the original: RHAISTRAT-1234"
            in stdout
        )
        assert "auto-revised" not in stdout


class TestNewInitiative:
    def test_new_initiative_would_create(self, art_dir):
        """INIT-NNN → Would create RHAISTRAT Initiative."""
        _write(f"{art_dir}/initiatives/INIT-001.md", TASK_FM.format(initiative_id="INIT-001"))
        _write(
            f"{art_dir}/initiative-reviews/INIT-001-review.md",
            _default_review("INIT-001"),
        )

        stdout, _, rc = _run_submit(art_dir)
        assert rc == 0
        assert "Would create" in stdout
        assert "RHAISTRAT" in stdout
        assert "Initiative" in stdout


class TestExistingInitiative:
    def test_existing_initiative_would_update(self, art_dir):
        """RHAISTRAT-NNNN → Would update."""
        _write(
            f"{art_dir}/initiatives/RHAISTRAT-1234.md",
            TASK_FM.format(initiative_id="RHAISTRAT-1234"),
        )
        _write(
            f"{art_dir}/initiative-reviews/RHAISTRAT-1234-review.md",
            _default_review("RHAISTRAT-1234"),
        )

        stdout, _, rc = _run_submit(art_dir)
        assert rc == 0
        assert "Would update" in stdout


class TestSkipLogic:
    def test_rejected_initiative_skipped(self, art_dir):
        """Initiative with recommendation=reject → SKIP rejected."""
        _write(f"{art_dir}/initiatives/INIT-001.md", TASK_FM.format(initiative_id="INIT-001"))
        _write(
            f"{art_dir}/initiative-reviews/INIT-001-review.md",
            REJECT_REVIEW_FM.format(initiative_id="INIT-001"),
        )

        stdout, _, rc = _run_submit(art_dir)
        assert rc == 0
        assert "SKIP" in stdout
        assert "rejected" in stdout

    def test_infeasible_initiative_submitted_with_fail_label(self, art_dir):
        """Initiative with feasibility=infeasible → submitted with feasibility-fail label."""
        _write(f"{art_dir}/initiatives/INIT-001.md", TASK_FM.format(initiative_id="INIT-001"))
        review = _default_review("INIT-001").replace(
            "feasibility: feasible", "feasibility: infeasible"
        )
        _write(f"{art_dir}/initiative-reviews/INIT-001-review.md", review)

        stdout, _, rc = _run_submit(art_dir)
        assert rc == 0
        assert "Would create" in stdout
        assert "initiative-feasibility-fail" in stdout

    def test_already_submitted_skipped(self, art_dir):
        """Initiative with status=Submitted → excluded from plan."""
        _write(
            f"{art_dir}/initiatives/RHAISTRAT-1234.md",
            TASK_FM.format(initiative_id="RHAISTRAT-1234").replace(
                "status: Ready", "status: Submitted"
            ),
        )

        stdout, stderr, rc = _run_submit(art_dir)
        assert rc == 0 or "No submittable" in stderr


class TestAlignmentLabels:
    """E2E dry-run: each alignment verdict → matching label in output."""

    @pytest.mark.parametrize(
        "alignment,expected_label",
        [
            ("strong", "initiative-alignment-strong"),
            ("partial", "initiative-alignment-partial"),
            ("weak", "initiative-alignment-weak"),
        ],
    )
    def test_alignment_label_applied(self, art_dir, alignment, expected_label):
        _write(f"{art_dir}/initiatives/INIT-001.md", TASK_FM.format(initiative_id="INIT-001"))
        _write(
            f"{art_dir}/initiative-reviews/INIT-001-review.md",
            _default_review("INIT-001", alignment=alignment),
        )

        stdout, _, rc = _run_submit(art_dir)
        assert rc == 0
        assert expected_label in stdout


class TestFeasibilityLabels:
    """E2E dry-run: each feasibility verdict → matching label in output."""

    @pytest.mark.parametrize(
        "verdict,expected_label",
        [
            ("feasible", "initiative-feasibility-pass"),
            ("infeasible", "initiative-feasibility-fail"),
            ("indeterminate", "initiative-feasibility-unknown"),
        ],
    )
    def test_feasibility_label_on_create(self, art_dir, verdict, expected_label):
        _write(f"{art_dir}/initiatives/INIT-001.md", TASK_FM.format(initiative_id="INIT-001"))
        review = _default_review("INIT-001").replace(
            "feasibility: feasible", f"feasibility: {verdict}"
        )
        _write(f"{art_dir}/initiative-reviews/INIT-001-review.md", review)

        stdout, _, rc = _run_submit(art_dir)
        assert rc == 0
        assert expected_label in stdout


class TestRubricPassLabel:
    """Initiatives get initiative-autofix-rubric-pass, not the RFE variant."""

    def test_rubric_pass_label_applied(self, art_dir):
        _write(f"{art_dir}/initiatives/INIT-001.md", TASK_FM.format(initiative_id="INIT-001"))
        _write(
            f"{art_dir}/initiative-reviews/INIT-001-review.md",
            _default_review("INIT-001"),
        )

        stdout, _, rc = _run_submit(art_dir)
        assert rc == 0
        assert "initiative-autofix-rubric-pass" in stdout
        assert "rfe-creator-autofix-rubric-pass" not in stdout


class TestAutoRevisedLabel:
    def test_auto_revised_label_applied(self, art_dir):
        """auto_revised=true → initiative-auto-revised label."""
        _write(f"{art_dir}/initiatives/INIT-001.md", TASK_FM.format(initiative_id="INIT-001"))
        _write(
            f"{art_dir}/initiative-reviews/INIT-001-review.md",
            _default_review("INIT-001", auto_revised="true"),
        )

        stdout, _, rc = _run_submit(art_dir)
        assert rc == 0
        assert "initiative-auto-revised" in stdout

    def test_no_label_when_not_revised(self, art_dir):
        """auto_revised=false → no auto-revised label."""
        _write(f"{art_dir}/initiatives/INIT-001.md", TASK_FM.format(initiative_id="INIT-001"))
        _write(
            f"{art_dir}/initiative-reviews/INIT-001-review.md",
            _default_review("INIT-001", auto_revised="false"),
        )

        stdout, _, rc = _run_submit(art_dir)
        assert rc == 0
        assert "initiative-auto-revised" not in stdout


class TestLabelOnlyApproval:
    """The Initiative family declares no ``identity.jira.state_map.approved`` (AISDLC-206): a
    passing Initiative is recorded as labels, never transitioned. ``--auto-approve``
    is refused with the parser error before any scan or Jira call. The shared approve gate
    (failing, indeterminate, needs-attention) is covered on the RFE type in
    tests/test_submit.py::TestApprovedTransition."""

    def _seed_passing(self, art_dir):
        _write(f"{art_dir}/initiative-originals/RHAISTRAT-1234.md", "Original.\n")
        _write(
            f"{art_dir}/initiatives/RHAISTRAT-1234.md",
            "---\ninitiative_id: RHAISTRAT-1234\ntitle: Test Initiative\n"
            "priority: Major\nstatus: Ready\n---\nRevised.",
        )
        _write(
            f"{art_dir}/initiative-reviews/RHAISTRAT-1234-review.md",
            _default_review("RHAISTRAT-1234", auto_revised="true"),
        )
        _write(f"{art_dir}/initiatives/INIT-001.md", TASK_FM.format(initiative_id="INIT-001"))
        _write(f"{art_dir}/initiative-reviews/INIT-001-review.md", _default_review("INIT-001"))

    def test_auto_approve_refused_by_the_parser(self, art_dir):
        """--auto-approve → usage error naming the type and the field, no plan printed."""
        self._seed_passing(art_dir)

        stdout, stderr, rc = _run_submit(art_dir, ["--auto-approve"])
        assert rc == 2, stderr
        assert (
            "--auto-approve: type 'initiative-rhaistrat' declares no "
            "identity.jira.state_map.approved"
        ) in stderr
        assert "Would create" not in stdout
        assert "Would update" not in stdout

    def test_passing_review_is_labelled_not_transitioned(self, art_dir):
        """A passing existing and new Initiative get the rubric-pass label and no transition."""
        self._seed_passing(art_dir)

        stdout, stderr, rc = _run_submit(art_dir)
        assert rc == 0, stderr
        assert "INIT-001: Would create" in stdout
        assert "RHAISTRAT-1234: Would update" in stdout
        assert stdout.count("initiative-autofix-rubric-pass") == 2  # the existing and the new item
        assert "Would transition" not in stdout

    def test_split_recommendation_no_rubric_pass(self, art_dir):
        """Passing, feasible review recommending a split → labels only.

        Same rule as RFEs (#251): an item not split in this run gets no rubric-pass label.
        """
        _write(f"{art_dir}/initiatives/INIT-001.md", TASK_FM.format(initiative_id="INIT-001"))
        _write(
            f"{art_dir}/initiative-reviews/INIT-001-review.md",
            _default_review("INIT-001").replace("recommendation: submit", "recommendation: split"),
        )

        stdout, stderr, rc = _run_submit(art_dir)
        assert rc == 0, stderr
        assert "Would create" in stdout
        assert "Would transition" not in stdout
        assert "initiative-autofix-rubric-pass" not in stdout

    def test_reclassify_recommendation_not_approved(self, art_dir):
        """An Initiative whose review says reclassify (it reads as an RFE) is created with the
        needs-attention, feasibility and alignment labels and the comment, no rubric-pass
        label, no transition — and the plan names the hold."""
        _write(f"{art_dir}/initiatives/INIT-001.md", TASK_FM.format(initiative_id="INIT-001"))
        review = (
            _default_review("INIT-001")
            .replace("recommendation: submit", "recommendation: reclassify")
            .replace(
                "needs_attention: false",
                "needs_attention: true\nneeds_attention_source: classification\n"
                "needs_attention_reason: 'likely an RFE: one feature for one team; "
                "consider /rfe-create --type rfe'",
            )
        )
        _write(f"{art_dir}/initiative-reviews/INIT-001-review.md", review)
        note = (
            "reclassify recommended: left to a human (needs-attention label and comment, "
            "no rubric-pass label, not auto-approved)"
        )

        stdout, stderr, rc = _run_submit(art_dir)
        assert rc == 0, stderr
        assert "Would create" in stdout
        assert "initiative-needs-attention" in stdout
        assert "initiative-feasibility-pass" in stdout
        assert "initiative-alignment-strong" in stdout
        assert "initiative-autofix-rubric-pass" not in stdout
        assert "Would transition" not in stdout
        assert "Would post needs-attention comment" in stdout
        assert note in stdout


class TestGenerateReportFlag:
    def test_generate_report_without_timestamp_fails(self):
        """--generate-report without --report-timestamp → error exit."""
        env = _clean_env(**NO_CREDS)
        result = subprocess.run(
            [sys.executable, SCRIPT, "--type", "initiative", "--dry-run", "--generate-report"],
            capture_output=True,
            text=True,
            env=env,
        )
        assert result.returncode != 0
        assert "--report-timestamp is required" in result.stderr

    def test_generate_report_with_timestamp_accepted(self, art_dir):
        """--generate-report with --report-timestamp → no validation error."""
        _write(f"{art_dir}/initiatives/INIT-001.md", TASK_FM.format(initiative_id="INIT-001"))
        _write(
            f"{art_dir}/initiative-reviews/INIT-001-review.md",
            _default_review("INIT-001"),
        )

        env = _clean_env(**FAKE_CREDS)
        result = subprocess.run(
            [
                sys.executable,
                SCRIPT,
                "--type",
                "initiative",
                "--dry-run",
                "--generate-report",
                "--report-timestamp",
                "20260404-170041",
                "--artifacts-dir",
                art_dir,
            ],
            capture_output=True,
            text=True,
            env=env,
        )
        assert result.returncode == 0
        assert "--report-timestamp is required" not in result.stderr


class TestSnapshotDryRun:
    def test_dry_run_does_not_create_snapshot(self, art_dir):
        """Dry-run does not create snapshot files."""
        _write(f"{art_dir}/initiatives/INIT-001.md", TASK_FM.format(initiative_id="INIT-001"))
        _write(
            f"{art_dir}/initiative-reviews/INIT-001-review.md",
            _default_review("INIT-001"),
        )

        stdout, _, rc = _run_submit(art_dir)
        assert rc == 0
        snap_dir = os.path.join(art_dir, "auto-fix-runs")
        assert not os.path.exists(snap_dir)


class TestContentDiffGuard:
    def test_existing_initiative_no_changes_label_only(self, art_dir):
        """Existing Initiative with identical content and passing review → Label only."""
        body = "## Problem\n\nSame content.\n"
        _write(f"{art_dir}/initiative-originals/RHAISTRAT-1234.md", body)
        _write(
            f"{art_dir}/initiatives/RHAISTRAT-1234.md",
            f"---\ninitiative_id: RHAISTRAT-1234\ntitle: Test Initiative\n"
            f"priority: Major\nstatus: Ready\n---\n{body}",
        )
        _write(
            f"{art_dir}/initiative-reviews/RHAISTRAT-1234-review.md",
            _default_review("RHAISTRAT-1234", auto_revised="false"),
        )

        stdout, _, rc = _run_submit(art_dir)
        assert rc == 0
        assert "Label only" in stdout
        assert "initiative-autofix-rubric-pass" in stdout

    def test_existing_initiative_with_changes_submitted(self, art_dir):
        """Existing Initiative with different content → update."""
        _write(
            f"{art_dir}/initiative-originals/RHAISTRAT-1234.md",
            "## Problem\n\nOriginal content.\n",
        )
        _write(
            f"{art_dir}/initiatives/RHAISTRAT-1234.md",
            "---\ninitiative_id: RHAISTRAT-1234\ntitle: Test Initiative\n"
            "priority: Major\nstatus: Ready\n---\n"
            "## Problem\n\nRevised content with improvements.\n",
        )
        _write(
            f"{art_dir}/initiative-reviews/RHAISTRAT-1234-review.md",
            _default_review("RHAISTRAT-1234", auto_revised="true"),
        )

        stdout, _, rc = _run_submit(art_dir)
        assert rc == 0
        assert "Would update" in stdout
        assert "no changes" not in stdout


class TestNeedsAttention:
    def test_needs_attention_comment_printed(self, art_dir):
        """needs_attention=true → Would post needs-attention comment."""
        _write(f"{art_dir}/initiatives/INIT-001.md", TASK_FM.format(initiative_id="INIT-001"))
        review = _default_review("INIT-001").replace(
            "needs_attention: false",
            "needs_attention: true\nneeds_attention_reason: Manual review required",
        )
        _write(f"{art_dir}/initiative-reviews/INIT-001-review.md", review)

        stdout, _, rc = _run_submit(art_dir)
        assert rc == 0
        assert "Would post needs-attention comment" in stdout


class TestTypeConfigProjection:
    """The initiative entry of submit.TYPE_CONFIGS, projected from types/initiative/type.yaml,
    must equal the literal table submit.py carried before it read the registry — key for key,
    in key order (the rfe twin and the shared invariants live in tests/test_submit.py)."""

    INITIATIVE = {
        "project": "RHAISTRAT",
        "issue_type": "Initiative",
        "type_label": "Initiative",
        "id_field": "initiative_id",
        "local_prefix": "INIT-",
        "jira_prefix": "RHAISTRAT-",
        "tasks_dir": "initiatives",
        "reviews_dir": "initiative-reviews",
        "originals_dir": "initiative-originals",
        "task_schema": f"{MEMBER}-task",
        "review_schema": f"{MEMBER}-review",
        "snapshot_prefix": "initiative-snapshot-",
        "split_type_arg": MEMBER,  # the registered name (split_submit --type)
        "label_prefix": "initiative",
        "rubric_pass_label": "initiative-autofix-rubric-pass",
        "feasibility_labels": {
            "feasible": "initiative-feasibility-pass",
            "infeasible": "initiative-feasibility-fail",
            "indeterminate": "initiative-feasibility-unknown",
        },
        "alignment_labels": {
            "strong": "initiative-alignment-strong",
            "partial": "initiative-alignment-partial",
            "weak": "initiative-alignment-weak",
        },
        "removed_context_preamble": (
            "*[Initiative Creator]* The following technical implementation "
            "details were removed from the Initiative description during review. "
            "This content may be useful as strategy context and is "
            "preserved here for reference:"
        ),
        "comment_prefix": "[Initiative Creator]",
        "has_index": False,
    }

    def test_initiative_projection_is_the_literal_table(self):
        import submit as submit_mod

        cfg = submit_mod.TYPE_CONFIGS[MEMBER]
        assert cfg == self.INITIATIVE
        assert list(cfg) == list(self.INITIATIVE)
        assert list(cfg["feasibility_labels"]) == list(self.INITIATIVE["feasibility_labels"])
        assert list(cfg["alignment_labels"]) == list(self.INITIATIVE["alignment_labels"])
        assert {k: type(v) for k, v in cfg.items()} == {
            k: type(v) for k, v in self.INITIATIVE.items()
        }

    def test_projected_maps_do_not_alias_descriptor_data(self):
        import submit as submit_mod

        desc = submit_mod._TYPES.get(MEMBER)
        cfg = submit_mod.TYPE_CONFIGS[MEMBER]
        assert cfg["alignment_labels"] == desc.get("conventions.labels.alignment")
        assert cfg["alignment_labels"] is not desc.get("conventions.labels.alignment")
        assert cfg["feasibility_labels"] is not desc.get("conventions.labels.feasibility")


class TestLocalSplitRootUnderAnOutcome:
    """Since Initiatives live in RHAISTRAT (2026-10-28) an Outcome key is in the type's own
    family. A local draft split before submit under an Outcome leaves an archived local root
    whose parent_key names a key with no task here: a hierarchy link, not the Jira root of a
    split tree, so its children stay in Phase 2 and are created, in a mixed batch too."""

    def test_children_are_created(self, art_dir):
        _write(
            f"{art_dir}/initiatives/INIT-001.md",
            TASK_FM.format(initiative_id="INIT-001").replace(
                "status: Ready", "status: Archived\nparent_key: RHAISTRAT-50"
            ),
        )
        for child in ("INIT-002", "INIT-003"):
            _write(
                f"{art_dir}/initiatives/{child}.md",
                TASK_FM.format(initiative_id=child).replace(
                    "status: Ready", "status: Ready\nparent_key: INIT-001"
                ),
            )
            _write(f"{art_dir}/initiative-reviews/{child}-review.md", _default_review(child))
        _write(f"{art_dir}/initiatives/INIT-004.md", TASK_FM.format(initiative_id="INIT-004"))
        _write(f"{art_dir}/initiative-reviews/INIT-004-review.md", _default_review("INIT-004"))

        stdout, stderr, rc = _run_submit(art_dir)
        assert rc == 0, stderr
        for item in ("INIT-002", "INIT-003", "INIT-004"):
            assert item in stdout, item
        assert stdout.count("Would create") == 3


class TestTornJiraSplitRoot:
    """A Jira split root whose task file is present but unreadable (torn mid-write) is not an
    Outcome: the ancestor walk fails closed as before the move, its descendants stay out of
    Phase 2 (Phase 1 cannot see the root either), and the reason is said once on stderr."""

    def test_descendants_stay_out_of_phase_2(self, art_dir):
        _write(f"{art_dir}/initiatives/RHAISTRAT-100.md", "---\ninitiative_id: RHAIS")
        _write(
            f"{art_dir}/initiatives/INIT-001.md",
            TASK_FM.format(initiative_id="INIT-001").replace(
                "status: Ready", "status: Archived\nparent_key: RHAISTRAT-100"
            ),
        )
        _write(
            f"{art_dir}/initiatives/INIT-002.md",
            TASK_FM.format(initiative_id="INIT-002").replace(
                "status: Ready", "status: Ready\nparent_key: INIT-001"
            ),
        )
        _write(f"{art_dir}/initiative-reviews/INIT-002-review.md", _default_review("INIT-002"))
        _write(f"{art_dir}/initiatives/INIT-004.md", TASK_FM.format(initiative_id="INIT-004"))
        _write(f"{art_dir}/initiative-reviews/INIT-004-review.md", _default_review("INIT-004"))

        stdout, stderr, rc = _run_submit(art_dir)
        assert rc == 0, stderr
        assert stdout.count("Would create") == 1 and "INIT-004" in stdout
        assert "RHAISTRAT-100: task file present but unreadable" in stderr
        assert stderr.count("task file present but unreadable") == 1
