#!/usr/bin/env python3
"""Tests for scripts/generate_run_report.py — run report generation."""

import json
import os
import re
import subprocess
import sys

import pytest
import yaml

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

import artifact_utils
import generate_run_report
import type_registry
from generate_run_report import TYPE_CONFIG, _parse_run_id, build_report

# The registered Initiative type: the sole member of the `initiative` family (AISDLC-851).
MEMBER = "initiative-rhaistrat"

# A descriptor that ships outside types/ (never enumerated by default): the third type the
# registry-derived config must project without a code change.
FIXTURE_TYPES = os.path.join(os.path.dirname(__file__), "fixtures", "types")

TASK_TEMPLATE = """\
---
rfe_id: {rfe_id}
title: Test RFE
priority: Major
status: Ready
{extra}
---

## Problem Statement
Test content.
"""

REVIEW_TEMPLATE = """\
---
rfe_id: {rfe_id}
score: {score}
pass: {pass_val}
recommendation: {recommendation}
feasibility: feasible
auto_revised: false
needs_attention: false
scores:
  what: 2
  why: 2
  open_to_how: 2
  not_a_task: 2
  right_sized: {right_sized}
---

## Feedback
Looks good.
"""


REVIEW_REFUSED_TEMPLATE = """\
---
rfe_id: {rfe_id}
score: 6
pass: false
recommendation: split
feasibility: feasible
auto_revised: false
needs_attention: true
needs_attention_reason: {reason}
error: '{error}'
scores:
  what: 2
  why: 1
  open_to_how: 2
  not_a_task: 1
  right_sized: 0
---

## Feedback
Too big.
"""


def _write(path, content):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(content)


@pytest.fixture
def art_dir(tmp_path, monkeypatch):
    """Create artifacts dir and patch the module to use it."""
    for d in ["rfe-tasks", "rfe-reviews"]:
        os.makedirs(tmp_path / "artifacts" / d)
    import generate_run_report

    monkeypatch.setattr(generate_run_report, "DEFAULT_ARTIFACTS_DIR", str(tmp_path / "artifacts"))
    return str(tmp_path / "artifacts")


class TestSplitChildrenIncluded:
    def test_children_get_own_entries(self, art_dir):
        """Split children should appear as their own per_rfe entries."""
        # Parent task — was split
        _write(
            f"{art_dir}/rfe-tasks/RHAIRFE-1234.md",
            TASK_TEMPLATE.format(rfe_id="RHAIRFE-1234", extra=""),
        )
        _write(
            f"{art_dir}/rfe-reviews/RHAIRFE-1234-review.md",
            REVIEW_TEMPLATE.format(
                rfe_id="RHAIRFE-1234",
                score=6,
                pass_val="false",
                recommendation="split",
                right_sized=0,
            ),
        )
        # Child tasks with parent_key
        _write(
            f"{art_dir}/rfe-tasks/RFE-001.md",
            TASK_TEMPLATE.format(rfe_id="RFE-001", extra="parent_key: RHAIRFE-1234"),
        )
        _write(
            f"{art_dir}/rfe-reviews/RFE-001-review.md",
            REVIEW_TEMPLATE.format(
                rfe_id="RFE-001", score=9, pass_val="true", recommendation="submit", right_sized=2
            ),
        )
        _write(
            f"{art_dir}/rfe-tasks/RFE-002.md",
            TASK_TEMPLATE.format(rfe_id="RFE-002", extra="parent_key: RHAIRFE-1234"),
        )
        _write(
            f"{art_dir}/rfe-reviews/RFE-002-review.md",
            REVIEW_TEMPLATE.format(
                rfe_id="RFE-002", score=8, pass_val="true", recommendation="submit", right_sized=1
            ),
        )

        # Only pass parent ID — children should be auto-discovered
        report = build_report(["RHAIRFE-1234"], "2026-04-01T22:50:53Z", 5, [], [])

        ids_in_report = [e["id"] for e in report["per_rfe"]]
        assert "RHAIRFE-1234" in ids_in_report
        assert "RFE-001" in ids_in_report
        assert "RFE-002" in ids_in_report
        assert len(report["per_rfe"]) == 3

    def test_children_not_duplicated_if_already_passed(self, art_dir):
        """If caller already includes child IDs, don't duplicate them."""
        _write(
            f"{art_dir}/rfe-tasks/RHAIRFE-1234.md",
            TASK_TEMPLATE.format(rfe_id="RHAIRFE-1234", extra=""),
        )
        _write(
            f"{art_dir}/rfe-reviews/RHAIRFE-1234-review.md",
            REVIEW_TEMPLATE.format(
                rfe_id="RHAIRFE-1234",
                score=6,
                pass_val="false",
                recommendation="split",
                right_sized=0,
            ),
        )
        _write(
            f"{art_dir}/rfe-tasks/RFE-001.md",
            TASK_TEMPLATE.format(rfe_id="RFE-001", extra="parent_key: RHAIRFE-1234"),
        )
        _write(
            f"{art_dir}/rfe-reviews/RFE-001-review.md",
            REVIEW_TEMPLATE.format(
                rfe_id="RFE-001", score=9, pass_val="true", recommendation="submit", right_sized=2
            ),
        )

        report = build_report(["RHAIRFE-1234", "RFE-001"], "2026-04-01T22:50:53Z", 5, [], [])

        ids_in_report = [e["id"] for e in report["per_rfe"]]
        assert ids_in_report.count("RFE-001") == 1
        assert len(report["per_rfe"]) == 2

    def test_input_count_reflects_original_ids(self, art_dir):
        """input_count should only count caller-supplied IDs, not children."""
        _write(
            f"{art_dir}/rfe-tasks/RHAIRFE-1234.md",
            TASK_TEMPLATE.format(rfe_id="RHAIRFE-1234", extra=""),
        )
        _write(
            f"{art_dir}/rfe-reviews/RHAIRFE-1234-review.md",
            REVIEW_TEMPLATE.format(
                rfe_id="RHAIRFE-1234",
                score=6,
                pass_val="false",
                recommendation="split",
                right_sized=0,
            ),
        )
        _write(
            f"{art_dir}/rfe-tasks/RFE-001.md",
            TASK_TEMPLATE.format(rfe_id="RFE-001", extra="parent_key: RHAIRFE-1234"),
        )
        _write(
            f"{art_dir}/rfe-reviews/RFE-001-review.md",
            REVIEW_TEMPLATE.format(
                rfe_id="RFE-001", score=9, pass_val="true", recommendation="submit", right_sized=2
            ),
        )

        report = build_report(["RHAIRFE-1234"], "2026-04-01T22:50:53Z", 5, [], [])

        assert report["input_count"] == 1
        assert len(report["per_rfe"]) == 2

    def test_task_without_review_becomes_error_entry(self, art_dir):
        """A task file with no review must surface as an error entry, not
        vanish: the CLI's default population scans the reviews directory, so
        RHAIRFE-3201 — whose review was cleared for a reassess cycle that
        never ran — was absent from all 77 entries of its run while being
        marked processed (RHAIFIRST-582)."""
        _write(
            f"{art_dir}/rfe-tasks/RHAIRFE-100.md",
            TASK_TEMPLATE.format(rfe_id="RHAIRFE-100", extra=""),
        )
        _write(
            f"{art_dir}/rfe-reviews/RHAIRFE-100-review.md",
            REVIEW_TEMPLATE.format(
                rfe_id="RHAIRFE-100",
                score=9,
                pass_val="true",
                recommendation="submit",
                right_sized=2,
            ),
        )
        # Task present, review absent — the 3201 shape.
        _write(
            f"{art_dir}/rfe-tasks/RHAIRFE-101.md",
            TASK_TEMPLATE.format(rfe_id="RHAIRFE-101", extra=""),
        )

        report = build_report(["RHAIRFE-100"], "20260825-151200", artifacts_dir=art_dir)

        by_id = {e["id"]: e for e in report["per_rfe"]}
        assert "RHAIRFE-101" in by_id, "task without review vanished from the report"
        entry = by_id["RHAIRFE-101"]
        assert entry["error"] == "review file not found"
        assert entry["tracker_ref"] == "RHAIRFE-101"
        assert report["results"]["errors"] == 1
        assert [e["id"] for e in report["errors"]] == ["RHAIRFE-101"]
        # input_count keeps meaning what was asked for, not what was found.
        assert report["input_count"] == 1

    def test_local_task_without_review_has_null_tracker_ref(self, art_dir):
        """The error entry keeps the tracker_ref contract: a local id that was
        never submitted has no remote reference."""
        _write(
            f"{art_dir}/rfe-tasks/RFE-002.md",
            TASK_TEMPLATE.format(rfe_id="RFE-002", extra=""),
        )

        report = build_report([], "20260825-151200", artifacts_dir=art_dir)

        by_id = {e["id"]: e for e in report["per_rfe"]}
        assert by_id["RFE-002"]["error"] == "review file not found"
        assert by_id["RFE-002"]["tracker_ref"] is None

    def test_torn_task_file_still_surfaces(self, art_dir):
        """A task file whose frontmatter was torn mid-write fails the scan —
        the id must be recovered from the filename instead of vanishing."""
        _write(
            f"{art_dir}/rfe-tasks/RHAIRFE-99.md",
            "---\nrfe_id: RHAIRFE-99\ntitle: Torn\n",  # no closing ---
        )

        report = build_report([], "20260825-151200", artifacts_dir=art_dir)

        by_id = {e["id"]: e for e in report["per_rfe"]}
        assert by_id["RHAIRFE-99"]["error"] == "review file not found"
        assert by_id["RHAIRFE-99"]["tracker_ref"] == "RHAIRFE-99"

    def test_task_with_review_is_not_duplicated(self, art_dir):
        """The task-population fold must not double-report ids the review
        scan already covers."""
        _write(
            f"{art_dir}/rfe-tasks/RHAIRFE-100.md",
            TASK_TEMPLATE.format(rfe_id="RHAIRFE-100", extra=""),
        )
        _write(
            f"{art_dir}/rfe-reviews/RHAIRFE-100-review.md",
            REVIEW_TEMPLATE.format(
                rfe_id="RHAIRFE-100",
                score=9,
                pass_val="true",
                recommendation="submit",
                right_sized=2,
            ),
        )

        report = build_report(["RHAIRFE-100"], "20260825-151200", artifacts_dir=art_dir)

        assert [e["id"] for e in report["per_rfe"]] == ["RHAIRFE-100"]
        assert report["results"]["errors"] == 0

    def test_no_children_no_change(self, art_dir):
        """When no splits occurred, behavior is unchanged."""
        _write(
            f"{art_dir}/rfe-tasks/RHAIRFE-1234.md",
            TASK_TEMPLATE.format(rfe_id="RHAIRFE-1234", extra=""),
        )
        _write(
            f"{art_dir}/rfe-reviews/RHAIRFE-1234-review.md",
            REVIEW_TEMPLATE.format(
                rfe_id="RHAIRFE-1234",
                score=9,
                pass_val="true",
                recommendation="submit",
                right_sized=2,
            ),
        )

        report = build_report(["RHAIRFE-1234"], "2026-04-01T22:50:53Z", 5, [], [])

        assert len(report["per_rfe"]) == 1
        assert report["per_rfe"][0]["id"] == "RHAIRFE-1234"


REVISED_REVIEW_TEMPLATE = """\
---
rfe_id: {rfe_id}
score: {score}
pass: {pass_val}
recommendation: {recommendation}
feasibility: feasible
auto_revised: true
needs_attention: false
before_score: {before_score}
scores:
  what: 2
  why: 2
  open_to_how: 2
  not_a_task: 2
  right_sized: {right_sized}
before_scores:
  what: 1
  why: 1
  open_to_how: 2
  not_a_task: 2
  right_sized: {right_sized}
---

## Feedback
Revised.
"""


class TestScoreAveragePopulations:
    """before/after averages must cover the same items.

    An unrevised RFE has no before_score, so averaging only the items that
    carry one compares 16 items against 17 and reports a regression that
    never happened — what the 2026-08-10 run showed as "9.4 -> 9.2" when
    nothing had been revised at all.
    """

    def _review(self, art_dir, rfe_id, score, right_sized=2):
        _write(
            f"{art_dir}/rfe-tasks/{rfe_id}.md",
            TASK_TEMPLATE.format(rfe_id=rfe_id, extra=""),
        )
        _write(
            f"{art_dir}/rfe-reviews/{rfe_id}-review.md",
            REVIEW_TEMPLATE.format(
                rfe_id=rfe_id,
                score=score,
                pass_val="true",
                recommendation="submit",
                right_sized=right_sized,
            ),
        )

    def test_unrevised_low_scorer_does_not_fake_a_regression(self, art_dir):
        for i in range(1, 4):
            self._review(art_dir, f"RHAIRFE-{1000 + i}", 10)
        # The odd one out: never revised, so no before_score, and a low score.
        self._review(art_dir, "RHAIRFE-2000", 2)

        ids = [f"RHAIRFE-{1000 + i}" for i in range(1, 4)] + ["RHAIRFE-2000"]
        report = build_report(ids, "20260404-170041", 5, [], [], artifacts_dir=art_dir)

        assert report["before_scores_avg"]["total"] == report["after_scores_avg"]["total"]
        assert report["after_scores_avg"]["total"] == 8.0

    def test_unrevised_item_omits_before_score_in_its_entry(self, art_dir):
        self._review(art_dir, "RHAIRFE-2000", 7)
        report = build_report(["RHAIRFE-2000"], "20260404-170041", 5, [], [], artifacts_dir=art_dir)
        entry = report["per_rfe"][0]
        assert "before_score" not in entry
        assert entry["after_score"] == 7

    def test_revised_item_still_shows_improvement(self, art_dir):
        self._review(art_dir, "RHAIRFE-1001", 10)
        _write(
            f"{art_dir}/rfe-tasks/RHAIRFE-1002.md",
            TASK_TEMPLATE.format(rfe_id="RHAIRFE-1002", extra=""),
        )
        _write(
            f"{art_dir}/rfe-reviews/RHAIRFE-1002-review.md",
            REVISED_REVIEW_TEMPLATE.format(
                rfe_id="RHAIRFE-1002",
                score=10,
                pass_val="true",
                recommendation="submit",
                before_score=4,
                right_sized=2,
            ),
        )

        report = build_report(
            ["RHAIRFE-1001", "RHAIRFE-1002"], "20260404-170041", 5, [], [], artifacts_dir=art_dir
        )

        # (10 + 4) / 2 vs (10 + 10) / 2 — the unrevised item contributes 10 to
        # both sides, so only the real revision moves the average.
        assert report["before_scores_avg"]["total"] == 7.0
        assert report["after_scores_avg"]["total"] == 10.0
        # Per-criterion follows the same rule.
        assert report["before_scores_avg"]["what"] == 1.5
        assert report["after_scores_avg"]["what"] == 2.0

    def test_criterion_present_only_in_before_scores_counts_on_neither_side(self, art_dir):
        # CodeRabbit on #151: a before_scores criterion the current scores omit must not land
        # in before_totals alone — that is the population mismatch again, per criterion.
        self._review(art_dir, "RHAIRFE-1001", 10)
        _write(
            f"{art_dir}/rfe-tasks/RHAIRFE-1002.md",
            TASK_TEMPLATE.format(rfe_id="RHAIRFE-1002", extra=""),
        )
        _write(
            f"{art_dir}/rfe-reviews/RHAIRFE-1002-review.md",
            """---
rfe_id: RHAIRFE-1002
score: 8
pass: true
recommendation: submit
feasibility: feasible
auto_revised: true
needs_attention: false
before_score: 6
scores:
  what: 2
  why: 2
  open_to_how: 2
  not_a_task: 2
before_scores:
  what: 1
  why: 1
  open_to_how: 2
  not_a_task: 2
  right_sized: 0
---

## Feedback
Partial re-score.
""",
        )

        report = build_report(
            ["RHAIRFE-1001", "RHAIRFE-1002"], "20260404-170041", 5, [], [], artifacts_dir=art_dir
        )

        # right_sized: only RHAIRFE-1001 (2 on both sides) counts; 1002's lone before of 0
        # is left out instead of pulling the before average down on its own.
        assert report["before_scores_avg"]["right_sized"] == 2.0
        assert report["after_scores_avg"]["right_sized"] == 2.0
        # Criteria scored on both sides keep the real revision: what (1+2)/2 vs (2+2)/2.
        assert report["before_scores_avg"]["what"] == 1.5
        assert report["after_scores_avg"]["what"] == 2.0

    def test_criterion_averages_cover_the_same_items(self, art_dir):
        for i in range(1, 4):
            self._review(art_dir, f"RHAIRFE-{1000 + i}", 10)
        self._review(art_dir, "RHAIRFE-2000", 8, right_sized=0)

        ids = [f"RHAIRFE-{1000 + i}" for i in range(1, 4)] + ["RHAIRFE-2000"]
        report = build_report(ids, "20260404-170041", 5, [], [], artifacts_dir=art_dir)

        for field in ("what", "why", "open_to_how", "not_a_task", "right_sized"):
            assert report["before_scores_avg"][field] == report["after_scores_avg"][field], field
        assert report["after_scores_avg"]["right_sized"] == 1.5


class TestParseRunId:
    def test_yyyymmdd_hhmmss_format(self):
        """YYYYMMDD-HHMMSS passes through unchanged."""
        assert _parse_run_id("20260404-170041") == "20260404-170041"

    def test_iso_format(self):
        """ISO timestamp is converted to YYYYMMDD-HHMMSS."""
        assert _parse_run_id("2026-04-04T17:00:41Z") == "20260404-170041"

    def test_iso_format_with_offset(self):
        """ISO timestamp with UTC offset."""
        assert _parse_run_id("2026-04-04T17:00:41+00:00") == "20260404-170041"


class TestScanReviewFiles:
    def test_build_report_with_artifacts_dir(self, art_dir):
        """build_report accepts artifacts_dir parameter."""
        _write(
            f"{art_dir}/rfe-tasks/RHAIRFE-1234.md",
            TASK_TEMPLATE.format(rfe_id="RHAIRFE-1234", extra=""),
        )
        _write(
            f"{art_dir}/rfe-reviews/RHAIRFE-1234-review.md",
            REVIEW_TEMPLATE.format(
                rfe_id="RHAIRFE-1234",
                score=9,
                pass_val="true",
                recommendation="submit",
                right_sized=2,
            ),
        )

        report = build_report(["RHAIRFE-1234"], "20260404-170041", 5, [], [], artifacts_dir=art_dir)

        assert report["run_id"] == "20260404-170041"
        assert len(report["per_rfe"]) == 1

    def test_cli_scan_review_files(self, tmp_path):
        """When no IDs passed on CLI, scan review files."""
        art = str(tmp_path / "artifacts")
        for d in ["rfe-tasks", "rfe-reviews"]:
            os.makedirs(os.path.join(art, d))
        _write(
            f"{art}/rfe-tasks/RHAIRFE-100.md", TASK_TEMPLATE.format(rfe_id="RHAIRFE-100", extra="")
        )
        _write(
            f"{art}/rfe-reviews/RHAIRFE-100-review.md",
            REVIEW_TEMPLATE.format(
                rfe_id="RHAIRFE-100",
                score=8,
                pass_val="true",
                recommendation="submit",
                right_sized=2,
            ),
        )
        _write(
            f"{art}/rfe-tasks/RHAIRFE-200.md", TASK_TEMPLATE.format(rfe_id="RHAIRFE-200", extra="")
        )
        _write(
            f"{art}/rfe-reviews/RHAIRFE-200-review.md",
            REVIEW_TEMPLATE.format(
                rfe_id="RHAIRFE-200",
                score=7,
                pass_val="true",
                recommendation="submit",
                right_sized=1,
            ),
        )

        import subprocess

        result = subprocess.run(
            [
                sys.executable,
                os.path.join(os.path.dirname(__file__), "..", "scripts", "generate_run_report.py"),
                "--start-time",
                "20260404-170041",
                "--artifacts-dir",
                art,
            ],
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0
        # Should have found both review files
        import yaml

        out_path = result.stdout.strip()
        with open(out_path) as f:
            report = yaml.safe_load(f)
        ids = [e["id"] for e in report["per_rfe"]]
        assert "RHAIRFE-100" in ids
        assert "RHAIRFE-200" in ids


class TestNoReviewsToScan:
    """A run with nothing to review still reports; a missing dir is an error.

    REPORT is a script phase, so pipeline_state.cmd_run_phase propagates a
    nonzero exit — erroring on an empty batch would fail the run at its last step.
    """

    def _run(self, art):
        return subprocess.run(
            [
                sys.executable,
                os.path.join(os.path.dirname(__file__), "..", "scripts", "generate_run_report.py"),
                "--start-time",
                "20260404-170041",
                "--artifacts-dir",
                art,
            ],
            capture_output=True,
            text=True,
        )

    def test_empty_reviews_dir_writes_a_report(self, tmp_path):
        art = str(tmp_path / "artifacts")
        os.makedirs(os.path.join(art, "rfe-reviews"))

        result = self._run(art)

        assert result.returncode == 0
        with open(result.stdout.strip()) as f:
            report = yaml.safe_load(f)
        assert report["input_count"] == 0
        assert report["per_rfe"] == []
        assert report["results"]["passed"] == 0

    def test_missing_reviews_dir_is_an_error(self, tmp_path):
        art = str(tmp_path / "artifacts")
        os.makedirs(art)

        result = self._run(art)

        assert result.returncode == 2
        assert "no reviews directory" in result.stderr

    def test_the_error_names_the_path(self, tmp_path):
        art = str(tmp_path / "artifacts")
        os.makedirs(art)
        assert os.path.join(art, "rfe-reviews") in self._run(art).stderr


class TestGenerateReviewPdfArtifactsDir:
    def test_artifacts_dir_uses_correct_paths(self, tmp_path):
        """generate_review_pdf.py --artifacts-dir reads from the given dir."""
        art = str(tmp_path / "custom-artifacts")
        for d in ["rfe-tasks", "rfe-reviews", "rfe-originals"]:
            os.makedirs(os.path.join(art, d))
        _write(
            f"{art}/rfe-tasks/RHAIRFE-500.md", TASK_TEMPLATE.format(rfe_id="RHAIRFE-500", extra="")
        )
        _write(
            f"{art}/rfe-reviews/RHAIRFE-500-review.md",
            REVIEW_TEMPLATE.format(
                rfe_id="RHAIRFE-500",
                score=8,
                pass_val="true",
                recommendation="submit",
                right_sized=2,
            ),
        )

        out_file = str(tmp_path / "report.html")
        import subprocess

        result = subprocess.run(
            [
                sys.executable,
                os.path.join(os.path.dirname(__file__), "..", "scripts", "generate_review_pdf.py"),
                "--artifacts-dir",
                art,
                "--output",
                out_file,
            ],
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, result.stderr
        assert os.path.exists(out_file)
        with open(out_file) as f:
            html = f.read()
        assert "RHAIRFE-500" in html


class TestRefusedSplitIsBlockedNotSplit:
    """A split split_submit refused created nothing in Jira — it is blocked work.

    submit.py records the refusal in the review frontmatter; the report surfaces
    it rather than re-deriving the leaf-count rule that lives in split_submit.
    """

    def _refused(self, art_dir, rfe_id, error, reason="Automatic splitting produced too many"):
        _write(f"{art_dir}/rfe-tasks/{rfe_id}.md", TASK_TEMPLATE.format(rfe_id=rfe_id, extra=""))
        _write(
            f"{art_dir}/rfe-reviews/{rfe_id}-review.md",
            REVIEW_REFUSED_TEMPLATE.format(rfe_id=rfe_id, reason=reason, error=error),
        )

    def test_too_many_children_is_blocked(self, art_dir):
        self._refused(art_dir, "RHAIRFE-2429", "split_refused: too many leaf children")

        report = build_report(["RHAIRFE-2429"], "2026-08-15T03:09:45Z", 5, [], [])

        entry = report["per_rfe"][0]
        assert entry["blocked_reason"] == "Automatic splitting produced too many"
        assert report["results"]["blocked"] == 1
        assert report["results"]["split"] == 0

    def test_jira_conflict_is_also_blocked(self, art_dir):
        self._refused(
            art_dir,
            "RHAIRFE-2455",
            "split_refused: jira conflict",
            reason="Parent description was modified in Jira since fetch.",
        )

        report = build_report(["RHAIRFE-2455"], "2026-08-15T03:09:45Z", 5, [], [])

        assert report["per_rfe"][0]["blocked_reason"].startswith("Parent description")
        assert report["results"]["blocked"] == 1

    def test_recommendation_is_preserved(self, art_dir):
        """`recommendation` is what the review advised; blocked_reason is what happened."""
        self._refused(art_dir, "RHAIRFE-3121", "split_refused: too many leaf children")

        report = build_report(["RHAIRFE-3121"], "2026-08-15T03:09:45Z", 5, [], [])

        assert report["per_rfe"][0]["recommendation"] == "split"

    def test_successful_split_is_untouched(self, art_dir):
        """A split that went through still counts as split and carries no reason."""
        _write(
            f"{art_dir}/rfe-tasks/RHAIRFE-3079.md",
            TASK_TEMPLATE.format(rfe_id="RHAIRFE-3079", extra=""),
        )
        _write(
            f"{art_dir}/rfe-reviews/RHAIRFE-3079-review.md",
            REVIEW_TEMPLATE.format(
                rfe_id="RHAIRFE-3079",
                score=8,
                pass_val="false",
                recommendation="split",
                right_sized=1,
            ),
        )

        report = build_report(["RHAIRFE-3079"], "2026-08-06T15:21:14Z", 5, [], [])

        assert "blocked_reason" not in report["per_rfe"][0]
        assert report["results"]["split"] == 1
        assert report["results"]["blocked"] == 0

    def test_crashed_split_counts_failed_not_split(self, art_dir):
        """A split_submit crash leaves recommendation: split on the review —
        counting it as a successful split reported the crash as an outcome
        (RHAIFIRST-571)."""
        _write(
            f"{art_dir}/rfe-tasks/RHAIRFE-100.md",
            TASK_TEMPLATE.format(rfe_id="RHAIRFE-100", extra=""),
        )
        _write(
            f"{art_dir}/rfe-reviews/RHAIRFE-100-review.md",
            REVIEW_REFUSED_TEMPLATE.format(
                rfe_id="RHAIRFE-100",
                reason="Split submission failed partway (exit 4).",
                error="split_submit_failed: exit 4",
            ),
        )

        report = build_report(["RHAIRFE-100"], "20260831-120000", artifacts_dir=art_dir)

        assert report["results"]["failed"] == 1
        assert report["results"]["split"] == 0
        assert report["results"]["blocked"] == 0
        entry = report["per_rfe"][0]
        assert entry["failed_reason"].startswith("Split submission failed")
        assert "blocked_reason" not in entry
        # Not an error entry: the review is readable and the scores are real.
        assert report["errors"] == []

    def test_unrelated_review_error_is_not_blocked(self, art_dir):
        """Only the split_refused marker means blocked, not any error field."""
        _write(
            f"{art_dir}/rfe-tasks/RHAIRFE-9000.md",
            TASK_TEMPLATE.format(rfe_id="RHAIRFE-9000", extra=""),
        )
        _write(
            f"{art_dir}/rfe-reviews/RHAIRFE-9000-review.md",
            REVIEW_REFUSED_TEMPLATE.format(
                rfe_id="RHAIRFE-9000", reason="Scorer timed out", error="assess_failed: timeout"
            ),
        )

        report = build_report(["RHAIRFE-9000"], "2026-08-15T03:09:45Z", 5, [], [])

        assert "blocked_reason" not in report["per_rfe"][0]
        assert report["results"]["blocked"] == 0
        assert report["results"]["split"] == 1

    def test_held_split_is_blocked_under_its_marker(self, art_dir):
        """submit.py --hold-splits records only the error on the review (AISDLC-278): with
        no needs_attention_reason the marker itself is the blocked_reason, so the report
        reads ``blocked_reason: split_held: …`` and bootstrap leaves the parent unprocessed."""
        held = "split_held: 3 children proposed, submission withheld"
        _write(
            f"{art_dir}/rfe-tasks/RHAIRFE-2780.md",
            TASK_TEMPLATE.format(rfe_id="RHAIRFE-2780", extra=""),
        )
        _write(
            f"{art_dir}/rfe-reviews/RHAIRFE-2780-review.md",
            REVIEW_TEMPLATE.format(
                rfe_id="RHAIRFE-2780",
                score=6,
                pass_val="false",
                recommendation="split",
                right_sized=0,
            ).replace("needs_attention: false\n", f"needs_attention: false\nerror: '{held}'\n"),
        )

        report = build_report(["RHAIRFE-2780"], "20261005-120000", artifacts_dir=art_dir)

        entry = report["per_rfe"][0]
        assert held.startswith(generate_run_report.SPLIT_HELD_PREFIX)
        assert entry["blocked_reason"] == held
        assert entry["recommendation"] == "split"
        assert "failed_reason" not in entry
        assert report["results"] == {
            **report["results"],
            "blocked": 1,
            "split": 0,
            "failed": 0,
        }
        assert report["errors"] == []

    def test_needs_attention_is_surfaced_on_rfe_entries(self, art_dir):
        """The initiative report already carried this; the RFE side did not."""
        self._refused(art_dir, "RHAIRFE-2429", "split_refused: too many leaf children")

        report = build_report(["RHAIRFE-2429"], "2026-08-15T03:09:45Z", 5, [], [])

        assert report["per_rfe"][0]["needs_attention"] is True


class TestReclassifyIsHeldForAHuman:
    """A ``reclassify`` recommendation (the review's misfiled-item rule) is a disposition of its
    own: counted under ``results.reclassify``, neither passed nor blocked, and the entry carries
    no outcome key (error / failed_reason / blocked_reason) because submit.py's Label-only path
    marked the item processed — bootstrap_snapshot must read the entry the same way
    (RHAIFIRST-571). Submit-time markers still outrank the recommendation."""

    REASON = (
        "likely an Initiative: names three teams over four quarters; "
        "consider /rfe-create --type initiative"
    )

    @pytest.fixture(autouse=True)
    def _no_marker(self, monkeypatch, tmp_path):
        monkeypatch.setattr(generate_run_report, "SETUP_ERROR_FILE", str(tmp_path / "no-marker"))

    def _item(self, art_dir, rfe_id, pass_val="true", recommendation="reclassify", extra_fm=""):
        _write(f"{art_dir}/rfe-tasks/{rfe_id}.md", TASK_TEMPLATE.format(rfe_id=rfe_id, extra=""))
        attention = (
            "needs_attention: true\nneeds_attention_source: classification\n"
            f"needs_attention_reason: '{self.REASON}'\n"
            if recommendation == "reclassify"
            else "needs_attention: false\n"
        )
        _write(
            f"{art_dir}/rfe-reviews/{rfe_id}-review.md",
            f"---\nrfe_id: {rfe_id}\nscore: 8\npass: {pass_val}\n"
            f"recommendation: {recommendation}\nfeasibility: feasible\nauto_revised: false\n"
            f"{attention}{extra_fm}"
            "scores:\n  what: 2\n  why: 2\n  open_to_how: 2\n  not_a_task: 1\n  right_sized: 1\n"
            "---\n\nok.\n",
        )

    def _report(self, ids):
        return build_report(ids, "2026-11-17T09:00:00Z", 5, [], [])

    def test_a_passing_reclassify_is_counted_held_not_passed(self, art_dir):
        self._item(art_dir, "RHAIRFE-1", pass_val="true")
        report = self._report(["RHAIRFE-1"])
        assert report["results"] == {
            **report["results"],
            "reclassify": 1,
            "passed": 0,
            "failed": 0,
            "split": 0,
            "blocked": 0,
        }
        [entry] = report["per_rfe"]
        assert "blocked_reason" not in entry
        assert "failed_reason" not in entry
        assert "error" not in entry
        assert report["errors"] == []

    def test_a_failing_reclassify_is_counted_held_not_failed(self, art_dir):
        self._item(art_dir, "RHAIRFE-1", pass_val="false")
        report = self._report(["RHAIRFE-1"])
        assert report["results"]["reclassify"] == 1
        assert report["results"]["failed"] == 0
        assert report["results"]["passed"] == 0

    def test_the_counts_keep_their_order_with_the_new_key_before_errors(self, art_dir):
        self._item(art_dir, "RHAIRFE-1")
        assert list(self._report(["RHAIRFE-1"])["results"])[:6] == [
            "passed",
            "failed",
            "split",
            "blocked",
            "reclassify",
            "errors",
        ]

    def test_the_entry_carries_the_verdict_and_the_filing_advice(self, art_dir):
        self._item(art_dir, "RHAIRFE-1")
        [entry] = self._report(["RHAIRFE-1"])["per_rfe"]
        assert entry["recommendation"] == "reclassify"
        assert entry["needs_attention"] is True
        assert entry["needs_attention_source"] == "classification"
        assert entry["needs_attention_reason"].startswith("likely an Initiative")
        assert entry["needs_attention_reason"].endswith("consider /rfe-create --type initiative")

    def test_a_submit_time_hold_still_outranks_the_recommendation(self, art_dir):
        """A reclassify review that also carries a revision_interrupted: record (body changed,
        auto_revised false) was held and left unprocessed by submit: blocked wins, and the
        reclassify advice stays legible in the entry's recommendation."""
        self._item(
            art_dir,
            "RHAIRFE-1",
            extra_fm="error: 'revision_interrupted: auto_revised never recorded'\n",
        )
        report = self._report(["RHAIRFE-1"])
        [entry] = report["per_rfe"]
        assert report["results"]["blocked"] == 1
        assert report["results"]["reclassify"] == 0
        assert entry["blocked_reason"]
        assert entry["recommendation"] == "reclassify"

    def test_a_setup_failure_still_outranks_the_recommendation(
        self, art_dir, tmp_path, monkeypatch
    ):
        marker = tmp_path / "setup-error.txt"
        marker.write_text("ERROR rfe: pipeline.rubric.ref: missing\n")
        monkeypatch.setattr(generate_run_report, "SETUP_ERROR_FILE", str(marker))
        self._item(art_dir, "RHAIRFE-1")
        report = self._report(["RHAIRFE-1"])
        [entry] = report["per_rfe"]
        assert entry["failed_reason"].startswith(generate_run_report.SETUP_FAILED_PREFIX)
        assert report["results"]["reclassify"] == 0
        assert report["results"]["failed"] == 1

    def test_no_new_entry_key_is_introduced(self, art_dir):
        """A reclassify entry has exactly a submit entry's keys plus the two attention keys the
        descriptor's extra_entry_fields already carry, in the same relative order."""
        self._item(art_dir, "RHAIRFE-1", recommendation="submit")
        self._item(art_dir, "RHAIRFE-2", recommendation="reclassify")
        by_id = {e["id"]: e for e in self._report(["RHAIRFE-1", "RHAIRFE-2"])["per_rfe"]}
        submit_keys = list(by_id["RHAIRFE-1"])
        held_keys = list(by_id["RHAIRFE-2"])
        assert [k for k in held_keys if k not in submit_keys] == [
            "needs_attention_source",
            "needs_attention_reason",
        ]
        assert [k for k in held_keys if k in submit_keys] == submit_keys


class TestEntryProvenanceFields:
    """tracker_ref, role and local_id — the three-mode classification per entry.

    | mode          | role         | tracker_ref  |
    |---------------|--------------|--------------|
    | intermediary  | intermediary | null         |
    | blocked leaf  | leaf         | null         |
    | submitted     | leaf         | the Jira key |
    """

    def _task(self, art_dir, rfe_id, status="Ready", parent=None, extra_fm=""):
        parent_line = f"parent_key: {parent}\n" if parent else ""
        _write(
            f"{art_dir}/rfe-tasks/{rfe_id}.md",
            f"---\nrfe_id: {rfe_id}\ntitle: T\npriority: Major\n"
            f"status: {status}\n{parent_line}{extra_fm}---\n\nBody.\n",
        )

    def _review(self, art_dir, rfe_id, extra_fm=""):
        _write(
            f"{art_dir}/rfe-reviews/{rfe_id}-review.md",
            f"---\nrfe_id: {rfe_id}\nscore: 9\npass: true\nrecommendation: submit\n"
            f"feasibility: feasible\nauto_revised: false\nneeds_attention: false\n{extra_fm}"
            "scores:\n  what: 2\n  why: 2\n  open_to_how: 2\n  not_a_task: 2\n  right_sized: 2\n"
            "---\n\nok.\n",
        )

    def test_submitted_entry_carries_tracker_ref_and_provenance(self, art_dir):
        """Post-rename: id is the Jira key, local_id preserves where it came from."""
        self._task(art_dir, "RHAIRFE-3082", status="Submitted", extra_fm="local_id: RFE-001\n")
        self._review(art_dir, "RHAIRFE-3082", extra_fm="local_id: RFE-001\n")

        report = build_report(["RHAIRFE-3082"], "2026-08-21T12:00:00Z")
        entry = report["per_rfe"][0]

        assert entry["tracker_ref"] == "RHAIRFE-3082"
        assert entry["role"] == "leaf"
        assert entry["local_id"] == "RFE-001"

    def test_unsubmitted_local_entry_is_a_leaf_without_a_ticket(self, art_dir):
        """Mode 1 shape: a Draft child whose split was refused."""
        self._task(art_dir, "RFE-001", status="Draft", parent="RHAIRFE-1000")
        self._review(art_dir, "RFE-001")
        self._task(art_dir, "RHAIRFE-1000", status="Archived")
        self._review(art_dir, "RHAIRFE-1000")

        report = build_report(["RHAIRFE-1000"], "2026-08-21T12:00:00Z")
        by_id = {e["id"]: e for e in report["per_rfe"]}

        assert by_id["RFE-001"]["tracker_ref"] is None
        assert by_id["RFE-001"]["role"] == "leaf"
        assert "local_id" not in by_id["RFE-001"]

    def test_archived_local_node_is_an_intermediary(self, art_dir):
        """Mode 2: re-split stepping stone — never was and never will be a ticket."""
        self._task(art_dir, "RHAIRFE-1000", status="Archived")
        self._review(art_dir, "RHAIRFE-1000")
        self._task(art_dir, "RFE-004", status="Archived", parent="RHAIRFE-1000")
        self._review(art_dir, "RFE-004")
        self._task(art_dir, "RFE-007", status="Ready", parent="RFE-004")
        self._review(art_dir, "RFE-007")

        report = build_report(["RHAIRFE-1000"], "2026-08-21T12:00:00Z")
        by_id = {e["id"]: e for e in report["per_rfe"]}

        assert by_id["RFE-004"]["role"] == "intermediary"
        assert by_id["RFE-004"]["tracker_ref"] is None

    def test_archived_jira_parent_is_not_an_intermediary(self, art_dir):
        """The real split parent is also Archived — but it IS a ticket.

        Classifying on Archived alone would mislabel exactly the row consumers
        care about most; the rule requires a local id as well.
        """
        self._task(art_dir, "RHAIRFE-1000", status="Archived")
        self._review(art_dir, "RHAIRFE-1000")

        report = build_report(["RHAIRFE-1000"], "2026-08-21T12:00:00Z")
        entry = report["per_rfe"][0]

        assert entry["role"] == "leaf"
        assert entry["tracker_ref"] == "RHAIRFE-1000"

    def test_empty_frontmatter_review_is_an_error_entry(self, art_dir):
        """read_frontmatter normalizes empty/non-mapping frontmatter to {} —
        without a guard that review becomes a normal entry with score 0,
        silently dragging the averages. Seen in the published corpus
        (20260727-031043/RHAIRFE-2911-review.md)."""
        self._task(art_dir, "RHAIRFE-2911", status="Ready")
        _write(f"{art_dir}/rfe-reviews/RHAIRFE-2911-review.md", "---\n---\n\n## Feedback\n")

        report = build_report(["RHAIRFE-2911"], "2026-08-21T12:00:00Z")
        entry = report["per_rfe"][0]

        assert "error" in entry
        assert entry["tracker_ref"] == "RHAIRFE-2911"
        assert report["results"]["errors"] == 1
        assert report["after_scores_avg"]["total"] == 0.0  # nothing scored, not a 0-score entry

    def test_review_without_a_score_is_an_error_entry(self, art_dir):
        """Non-empty but score-less frontmatter must not feed a phantom 0 into
        the averages. Full schema validation is deliberately NOT used here —
        the aggregator tolerates field drift across review vintages; only the
        values it consumes are checked."""
        self._task(art_dir, "RHAIRFE-77", status="Ready")
        _write(
            f"{art_dir}/rfe-reviews/RHAIRFE-77-review.md",
            "---\nrfe_id: RHAIRFE-77\nrecommendation: submit\n---\n\nok.\n",
        )

        report = build_report(["RHAIRFE-77"], "2026-08-21T12:00:00Z")
        entry = report["per_rfe"][0]

        assert "error" in entry and "no usable score" in entry["error"]
        assert entry["tracker_ref"] == "RHAIRFE-77"
        assert report["after_scores_avg"]["total"] == 0.0
        assert report["results"]["errors"] == 1

    def test_malformed_nested_score_is_an_error_entry_not_a_crash(self, art_dir):
        """One corrupt review must become an error entry — not abort the whole
        report via sum() raising TypeError in avg()."""
        self._task(art_dir, "RHAIRFE-80", status="Ready")
        _write(
            f"{art_dir}/rfe-reviews/RHAIRFE-80-review.md",
            "---\nrfe_id: RHAIRFE-80\nscore: 8\npass: true\nrecommendation: submit\n"
            "feasibility: feasible\nauto_revised: false\nneeds_attention: false\n"
            "scores:\n  what: bad\n  why: 2\n---\n\nok.\n",
        )
        # A healthy sibling proves the report itself survives.
        self._task(art_dir, "RHAIRFE-81", status="Ready")
        self._review(art_dir, "RHAIRFE-81")

        report = build_report(["RHAIRFE-80", "RHAIRFE-81"], "2026-08-24T12:00:00Z")
        by_id = {e["id"]: e for e in report["per_rfe"]}

        assert "unusable scores members" in by_id["RHAIRFE-80"]["error"]
        assert by_id["RHAIRFE-81"]["after_score"] == 9
        assert report["after_scores_avg"]["total"] == 9.0

    def test_malformed_before_score_is_an_error_entry(self, art_dir):
        self._task(art_dir, "RHAIRFE-82", status="Ready")
        _write(
            f"{art_dir}/rfe-reviews/RHAIRFE-82-review.md",
            "---\nrfe_id: RHAIRFE-82\nscore: 8\npass: true\nrecommendation: submit\n"
            "feasibility: feasible\nauto_revised: false\nneeds_attention: false\n"
            "before_score: seven\n---\n\nok.\n",
        )

        report = build_report(["RHAIRFE-82"], "2026-08-24T12:00:00Z")

        assert "unusable before_score" in report["per_rfe"][0]["error"]
        assert report["results"]["errors"] == 1

    def test_non_dict_scores_do_not_crash_or_pollute(self, art_dir):
        self._task(art_dir, "RHAIRFE-78", status="Ready")
        _write(
            f"{art_dir}/rfe-reviews/RHAIRFE-78-review.md",
            "---\nrfe_id: RHAIRFE-78\nscore: 9\npass: true\nrecommendation: submit\n"
            "feasibility: feasible\nauto_revised: false\nneeds_attention: false\n"
            "scores: what happened here\n---\n\nok.\n",
        )

        report = build_report(["RHAIRFE-78"], "2026-08-21T12:00:00Z")

        assert report["per_rfe"][0]["after_score"] == 9
        assert report["after_scores_avg"]["what"] == 0.0

    def test_missing_task_file_omits_role(self, art_dir):
        """Absent means not determined — never guessed."""
        self._review(art_dir, "RHAIRFE-1234")

        report = build_report(["RHAIRFE-1234"], "2026-08-21T12:00:00Z")
        entry = report["per_rfe"][0]

        assert "role" not in entry
        assert entry["tracker_ref"] == "RHAIRFE-1234"


class TestReportRootMetadata:
    """Root fields that let a consumer know what it is reading."""

    def _one_rfe(self, art_dir):
        _write(
            f"{art_dir}/rfe-tasks/RHAIRFE-1234.md",
            TASK_TEMPLATE.format(rfe_id="RHAIRFE-1234", extra=""),
        )
        _write(
            f"{art_dir}/rfe-reviews/RHAIRFE-1234-review.md",
            REVIEW_TEMPLATE.format(
                rfe_id="RHAIRFE-1234",
                score=9,
                pass_val="true",
                recommendation="submit",
                right_sized=2,
            ),
        )

    def test_schema_version_and_type_are_emitted(self, art_dir):
        self._one_rfe(art_dir)

        report = build_report(["RHAIRFE-1234"], "2026-08-18T09:00:00Z")

        assert report["report_schema_version"] == 1
        assert report["type"] == "rfe"

    def test_stage_defaults_to_pre_submit(self, art_dir):
        """A caller that forgets must understate authority, never overstate it."""
        self._one_rfe(art_dir)

        report = build_report(["RHAIRFE-1234"], "2026-08-18T09:00:00Z")

        assert report["report_stage"] == "pre_submit"

    def test_stage_is_final_when_asked(self, art_dir):
        self._one_rfe(art_dir)

        report = build_report(["RHAIRFE-1234"], "2026-08-18T09:00:00Z", report_stage="final")

        assert report["report_stage"] == "final"

    def test_type_follows_entry_type(self, tmp_path, monkeypatch):
        for d in ["initiatives", "initiative-reviews"]:
            os.makedirs(tmp_path / "artifacts" / d)
        art = str(tmp_path / "artifacts")

        report = build_report([], "2026-08-18T09:00:00Z", artifacts_dir=art, entry_type=MEMBER)

        assert report["type"] == MEMBER

    def test_build_report_rejects_an_unknown_stage(self, art_dir):
        """argparse only guards the CLI; a programmatic caller must fail at write time too."""
        self._one_rfe(art_dir)

        with pytest.raises(ValueError, match="unsupported report stage"):
            build_report(["RHAIRFE-1234"], "2026-08-18T09:00:00Z", report_stage="submitted")

    def test_cli_rejects_an_unknown_stage(self, tmp_path):
        os.makedirs(tmp_path / "artifacts" / "rfe-reviews")
        result = subprocess.run(
            [
                sys.executable,
                os.path.join(os.path.dirname(__file__), "..", "scripts", "generate_run_report.py"),
                "--start-time",
                "20260818-090000",
                "--artifacts-dir",
                str(tmp_path / "artifacts"),
                "--report-stage",
                "definitely-not-a-stage",
            ],
            capture_output=True,
            text=True,
        )
        assert result.returncode != 0
        assert "invalid choice" in result.stderr

    def test_cli_writes_the_stage_it_was_given(self, tmp_path):
        art = str(tmp_path / "artifacts")
        os.makedirs(f"{art}/rfe-tasks")
        os.makedirs(f"{art}/rfe-reviews")
        _write(
            f"{art}/rfe-tasks/RHAIRFE-1234.md",
            TASK_TEMPLATE.format(rfe_id="RHAIRFE-1234", extra=""),
        )
        _write(
            f"{art}/rfe-reviews/RHAIRFE-1234-review.md",
            REVIEW_TEMPLATE.format(
                rfe_id="RHAIRFE-1234",
                score=9,
                pass_val="true",
                recommendation="submit",
                right_sized=2,
            ),
        )
        result = subprocess.run(
            [
                sys.executable,
                os.path.join(os.path.dirname(__file__), "..", "scripts", "generate_run_report.py"),
                "--start-time",
                "20260818-090000",
                "--artifacts-dir",
                art,
                "--report-stage",
                "final",
            ],
            capture_output=True,
            text=True,
        )
        assert result.returncode == 0, result.stderr
        with open(result.stdout.strip()) as f:
            written = yaml.safe_load(f)
        assert written["report_stage"] == "final"
        assert written["report_schema_version"] == 1
        assert written["type"] == "rfe"


class TestTypeConfigIsRegistryDerived:
    """TYPE_CONFIG is a projection of types/<name>/type.yaml, not a hand-kept dict."""

    def test_keys_are_the_registry_types_in_choices_order(self):
        registry = type_registry.load(extra_roots=[], env={})
        assert list(TYPE_CONFIG) == registry.choices()

    def test_shipped_entries_are_the_descriptor_projection(self):
        registry = type_registry.load(extra_roots=[], env={})
        for name, cfg in TYPE_CONFIG.items():
            desc = registry.get(name)
            assert cfg["score_fields"] == desc.score_fields
            assert cfg["reviews_dir"] == desc.dirs("bare")["reviews"]
            assert cfg["tasks_dir"] == desc.dirs("bare")["tasks"]
            assert cfg["item_key"] == desc.get("reporting.item_key")
            assert cfg["output_prefix"] == desc.get("snapshot.report_prefix")
            assert cfg["extra_entry_fields"] == desc.get("reporting.run_report.extra_entry_fields")
            assert cfg["id_field"] == desc.id_field
            assert cfg["child_parent_prefixes"] == (desc.local_prefix, *desc.key_prefixes)
            assert cfg["tracker_prefix"] == desc.write_prefix
            assert cfg["key_prefixes"] == tuple(desc.key_prefixes)
            assert cfg["local_prefix"] == desc.local_prefix
            # The generic scan bound to the descriptor, not a per-type function.
            assert cfg["scan_tasks"].func is artifact_utils.scan_tasks
            assert cfg["scan_tasks"].keywords["desc"].name == name

    def test_scan_tasks_is_the_generic_over_the_type_tree(self, tmp_path):
        """config["scan_tasks"](artifacts_dir) returns exactly what the per-type wrappers
        return — the contract split_children_map, build_report and batch_summary rely on."""
        art = str(tmp_path / "artifacts")
        _write(f"{art}/rfe-tasks/RHAIRFE-1.md", TASK_TEMPLATE.format(rfe_id="RHAIRFE-1", extra=""))
        _write(
            f"{art}/initiatives/INIT-1.md",
            "---\ninitiative_id: INIT-1\ntitle: T\npriority: Major\nstatus: Draft\n---\n\nbody\n",
        )
        rfe_rows = TYPE_CONFIG["rfe"]["scan_tasks"](art)
        init_rows = TYPE_CONFIG[MEMBER]["scan_tasks"](art)
        assert rfe_rows == artifact_utils.scan_task_files(art)
        assert init_rows == artifact_utils.scan_initiative_task_files(art)
        assert [d["rfe_id"] for _, d in rfe_rows] == ["RHAIRFE-1"]
        assert [d["initiative_id"] for _, d in init_rows] == ["INIT-1"]

    def test_a_drop_in_descriptor_projects_without_a_code_change(self):
        registry = type_registry.load(extra_roots=[FIXTURE_TYPES], env={})
        cfg = generate_run_report._type_config(registry.get("epic"))
        assert set(cfg) == set(TYPE_CONFIG["rfe"])  # same shape, so downstream code is untouched
        assert cfg["reviews_dir"] == "epic-reviews"
        assert cfg["tasks_dir"] == "epic-tasks"
        assert cfg["item_key"] == "results"
        assert cfg["output_prefix"] == ""  # no snapshot.report_prefix declared -> no prefix
        assert cfg["extra_entry_fields"] == []  # no reporting.run_report block
        assert cfg["id_field"] == "epic_id"
        # local prefix + tracker key prefixes; never conventions.parent_key_patterns
        assert cfg["child_parent_prefixes"] == ("RHAISTRAT-", "RHAI-")
        assert cfg["tracker_prefix"] == "RHAI-"
        assert cfg["key_prefixes"] == ("RHAI-",)
        assert cfg["local_prefix"] == "RHAISTRAT-"
        # The scan is the generic bound to this descriptor: a third type gets a scanner over
        # its own dirs.tasks without a code change.
        assert cfg["scan_tasks"].func is artifact_utils.scan_tasks
        assert cfg["scan_tasks"].keywords == {"desc": registry.get("epic")}

    def test_projection_does_not_alias_descriptor_data(self):
        registry = type_registry.load(extra_roots=[], env={})
        desc = registry.get("rfe")
        cfg = generate_run_report._type_config(desc)
        cfg["extra_entry_fields"].append("mutated")
        cfg["score_fields"].append("mutated")
        assert "mutated" not in desc.get("reporting.run_report.extra_entry_fields")
        assert "mutated" not in desc.score_fields


class TestTrackerRefFromFrontmatter:
    """PR-3c: tracker_ref and role are read from the task artifact when it carries
    tracker_ref; a pre-migration artifact (no field) keeps the id derivation, which now
    tests membership in the type's key_prefixes union rather than the write prefix alone."""

    def _task(self, art_dir, rfe_id, status="Ready", extra_fm=""):
        _write(
            f"{art_dir}/rfe-tasks/{rfe_id}.md",
            f"---\nrfe_id: {rfe_id}\ntitle: T\npriority: Major\nstatus: {status}\n"
            f"{extra_fm}---\n\nBody.\n",
        )

    def _review(self, art_dir, rfe_id):
        _write(
            f"{art_dir}/rfe-reviews/{rfe_id}-review.md",
            f"---\nrfe_id: {rfe_id}\nscore: 9\npass: true\nrecommendation: submit\n"
            "feasibility: feasible\nauto_revised: false\nneeds_attention: false\n"
            "scores:\n  what: 2\n  why: 2\n  open_to_how: 2\n  not_a_task: 2\n  right_sized: 2\n"
            "---\n\nok.\n",
        )

    def test_stamped_artifact_supplies_tracker_ref(self, art_dir):
        self._task(
            art_dir,
            "RHAIRFE-3082",
            status="Submitted",
            extra_fm="local_id: RFE-001\ntype: rfe\ntracker_ref: RHAIRFE-3082\n",
        )
        self._review(art_dir, "RHAIRFE-3082")
        entry = build_report(["RHAIRFE-3082"], "2026-09-15T12:00:00Z")["per_rfe"][0]
        assert entry["tracker_ref"] == "RHAIRFE-3082"
        assert entry["role"] == "leaf"

    def test_frontmatter_wins_over_the_id_prefix(self, art_dir):
        """A local-id artifact that carries tracker_ref is a ticket: the field is read, never
        re-derived from the id — and an Archived ticket is a leaf, not an intermediary."""
        self._task(
            art_dir, "RFE-009", status="Archived", extra_fm="type: rfe\ntracker_ref: RHAIRFE-77\n"
        )
        self._review(art_dir, "RFE-009")
        entry = build_report(["RFE-009"], "2026-09-15T12:00:00Z")["per_rfe"][0]
        assert entry["tracker_ref"] == "RHAIRFE-77"
        assert entry["role"] == "leaf"

    def test_stamped_but_unsubmitted_artifact_is_local(self, art_dir):
        """`type:` without tracker_ref: no ticket — null tracker_ref, and Archived means a
        re-split stepping stone exactly as for a legacy local id."""
        self._task(art_dir, "RFE-004", status="Archived", extra_fm="type: rfe\n")
        self._review(art_dir, "RFE-004")
        self._task(art_dir, "RFE-005", status="Draft", extra_fm="type: rfe\n")
        self._review(art_dir, "RFE-005")
        by_id = {
            e["id"]: e
            for e in build_report(["RFE-004", "RFE-005"], "2026-09-15T12:00:00Z")["per_rfe"]
        }
        assert (by_id["RFE-004"]["tracker_ref"], by_id["RFE-004"]["role"]) == (None, "intermediary")
        assert (by_id["RFE-005"]["tracker_ref"], by_id["RFE-005"]["role"]) == (None, "leaf")

    def test_legacy_artifacts_keep_the_derivation(self, art_dir):
        self._task(art_dir, "RHAIRFE-1000", status="Archived")
        self._review(art_dir, "RHAIRFE-1000")
        self._task(art_dir, "RFE-001", status="Archived", extra_fm="parent_key: RHAIRFE-1000\n")
        self._review(art_dir, "RFE-001")
        by_id = {
            e["id"]: e for e in build_report(["RHAIRFE-1000"], "2026-09-15T12:00:00Z")["per_rfe"]
        }
        assert (by_id["RHAIRFE-1000"]["tracker_ref"], by_id["RHAIRFE-1000"]["role"]) == (
            "RHAIRFE-1000",
            "leaf",
        )
        assert (by_id["RFE-001"]["tracker_ref"], by_id["RFE-001"]["role"]) == (None, "intermediary")

    def test_error_entries_keep_the_derivation(self, art_dir):
        """No review file: the row is an error entry and its tracker_ref is the id-derived
        value even when the task carries the field (the contract for error rows: derivable
        from the id alone)."""
        self._task(art_dir, "RFE-010", extra_fm="type: rfe\ntracker_ref: RHAIRFE-88\n")
        self._task(art_dir, "RHAIRFE-11", extra_fm="type: rfe\ntracker_ref: RHAIRFE-11\n")
        by_id = {
            e["id"]: e
            for e in build_report(["RFE-010", "RHAIRFE-11"], "2026-09-15T12:00:00Z")["per_rfe"]
        }
        assert by_id["RFE-010"]["error"] == "review file not found"
        assert by_id["RFE-010"]["tracker_ref"] is None
        assert by_id["RHAIRFE-11"]["tracker_ref"] == "RHAIRFE-11"

    def test_entry_key_order_is_unchanged(self, art_dir):
        """Only the value source changes: a stamped artifact's entry has exactly the keys, in
        exactly the order, of the same artifact before the stamp."""
        self._task(art_dir, "RHAIRFE-3082", status="Submitted", extra_fm="local_id: RFE-001\n")
        self._review(art_dir, "RHAIRFE-3082")
        legacy = build_report(["RHAIRFE-3082"], "2026-09-15T12:00:00Z")["per_rfe"][0]
        self._task(
            art_dir,
            "RHAIRFE-3082",
            status="Submitted",
            extra_fm="local_id: RFE-001\ntype: rfe\ntracker_ref: RHAIRFE-3082\n",
        )
        stamped = build_report(["RHAIRFE-3082"], "2026-09-15T12:00:00Z")["per_rfe"][0]
        assert list(stamped) == list(legacy)
        assert list(stamped)[:3] == ["id", "tracker_ref", "role"]
        assert stamped == legacy


def _union_config():
    """A TYPE_CONFIG entry for an rfe descriptor whose tracker declares a read prefix too."""
    import copy

    registry = type_registry.load(extra_roots=[], env={})
    data = copy.deepcopy(registry.get("rfe").data)
    data["identity"]["jira"]["key_prefixes"] = ["RHAIRFE-", "RHAIOLD-"]
    return generate_run_report._type_config(type_registry.Descriptor("rfe", data))


class TestKeyPrefixUnionFallback:
    """The pre-migration derivation tests the key_prefixes union: a read prefix counts."""

    def _review(self, art_dir, rfe_id):
        _write(
            f"{art_dir}/rfe-reviews/{rfe_id}-review.md",
            f"---\nrfe_id: {rfe_id}\nscore: 9\npass: true\nrecommendation: submit\n"
            "feasibility: feasible\nauto_revised: false\nneeds_attention: false\n"
            "scores:\n  what: 2\n  why: 2\n  open_to_how: 2\n  not_a_task: 2\n  right_sized: 2\n"
            "---\n\nok.\n",
        )

    def test_config_carries_the_union(self):
        assert TYPE_CONFIG["rfe"]["key_prefixes"] == ("RHAIRFE-",)
        assert TYPE_CONFIG[MEMBER]["key_prefixes"] == ("RHAISTRAT-",)
        assert _union_config()["key_prefixes"] == ("RHAIRFE-", "RHAIOLD-")
        assert _union_config()["tracker_prefix"] == "RHAIRFE-"

    def test_is_tracker_key_is_union_membership(self):
        cfg = _union_config()
        assert generate_run_report._is_tracker_key("RHAIRFE-1", cfg)
        assert generate_run_report._is_tracker_key("RHAIOLD-7", cfg)
        assert not generate_run_report._is_tracker_key("RFE-001", cfg)
        assert not generate_run_report._is_tracker_key("RHAIOLD-7", TYPE_CONFIG["rfe"])

    def test_read_prefix_id_gets_a_tracker_ref(self, art_dir, monkeypatch):
        self._review(art_dir, "RHAIOLD-7")
        monkeypatch.setitem(TYPE_CONFIG, "rfe", _union_config())
        entry = build_report(["RHAIOLD-7"], "2026-09-15T12:00:00Z")["per_rfe"][0]
        assert entry["tracker_ref"] == "RHAIOLD-7"
        assert "error" not in entry

    def test_write_prefix_only_config_would_not(self, art_dir):
        self._review(art_dir, "RHAIOLD-7")
        entry = build_report(["RHAIOLD-7"], "2026-09-15T12:00:00Z")["per_rfe"][0]
        assert entry["tracker_ref"] is None

    def test_torn_read_prefix_task_still_surfaces(self, art_dir, monkeypatch):
        _write(f"{art_dir}/rfe-tasks/RHAIOLD-9.md", "---\nrfe_id: RHAIOLD-9\ntitle: torn")
        monkeypatch.setitem(TYPE_CONFIG, "rfe", _union_config())
        assert generate_run_report._ids_from_filenames(art_dir, TYPE_CONFIG["rfe"]) == ["RHAIOLD-9"]
        by_id = {e["id"]: e for e in build_report([], "2026-09-15T12:00:00Z")["per_rfe"]}
        assert by_id["RHAIOLD-9"]["tracker_ref"] == "RHAIOLD-9"
        assert by_id["RHAIOLD-9"]["error"] == "review file not found"


class TestSetupFailedOutcome:
    """AISDLC-194: a SETUP fail-fast leaves every active id undisposed. The report says so
    as ``failed_reason`` (never ``error``), which bootstrap_snapshot does not count as
    processed, and names the run-level diagnosis in ``setup_error``."""

    STUB = (
        "---\nrfe_id: {rfe_id}\nerror: 'setup_failed: ERROR rfe: pipeline.rubric.ref: missing'\n"
        "score: 0\npass: false\nrecommendation: revise\nfeasibility: feasible\n"
        "auto_revised: false\nneeds_attention: true\n"
        "needs_attention_reason: 'Agent failed: setup_failed: ERROR rfe: "
        "pipeline.rubric.ref: missing'\n"
        "scores:\n  what: 0\n  why: 0\n  open_to_how: 0\n  not_a_task: 0\n  right_sized: 0\n"
        "type: rfe\n---\nStub.\n"
    )

    @pytest.fixture(autouse=True)
    def _no_marker(self, monkeypatch, tmp_path):
        monkeypatch.setattr(generate_run_report, "SETUP_ERROR_FILE", str(tmp_path / "no-marker"))

    def _task(self, art_dir, rfe_id):
        _write(f"{art_dir}/rfe-tasks/{rfe_id}.md", TASK_TEMPLATE.format(rfe_id=rfe_id, extra=""))

    def test_a_setup_failed_stub_is_a_failed_reason_not_an_error(self, art_dir):
        self._task(art_dir, "RHAIRFE-1")
        _write(f"{art_dir}/rfe-reviews/RHAIRFE-1-review.md", self.STUB.format(rfe_id="RHAIRFE-1"))
        report = build_report(["RHAIRFE-1"], "2026-08-18T09:00:00Z")
        [entry] = report["per_rfe"]
        assert entry["failed_reason"] == "setup_failed: ERROR rfe: pipeline.rubric.ref: missing"
        assert "error" not in entry
        assert report["errors"] == []
        assert report["results"]["failed"] == 1
        assert report["results"]["passed"] == 0
        assert "setup_error" not in report

    def test_the_marker_file_overrides_whatever_review_an_id_carries(
        self, art_dir, tmp_path, monkeypatch
    ):
        """An id whose stub could not be written may still carry a review from an earlier
        run (restored for the resume check); the run-level diagnosis wins in the report."""
        marker = tmp_path / "setup-error.txt"
        marker.write_text("ERROR rfe: pipeline.rubric.ref: missing\n")
        monkeypatch.setattr(generate_run_report, "SETUP_ERROR_FILE", str(marker))
        self._task(art_dir, "RHAIRFE-1")
        _write(
            f"{art_dir}/rfe-reviews/RHAIRFE-1-review.md",
            REVIEW_TEMPLATE.format(
                rfe_id="RHAIRFE-1", score=9, pass_val="true", recommendation="submit", right_sized=2
            ),
        )
        self._task(art_dir, "RHAIRFE-2")  # no review at all
        report = build_report(["RHAIRFE-1", "RHAIRFE-2"], "2026-08-18T09:00:00Z")
        by_id = {e["id"]: e for e in report["per_rfe"]}
        reason = "setup_failed: ERROR rfe: pipeline.rubric.ref: missing"
        assert by_id["RHAIRFE-1"]["failed_reason"] == reason
        assert by_id["RHAIRFE-1"]["after_score"] == 9  # the stale review stays legible
        assert by_id["RHAIRFE-2"] == {
            "id": "RHAIRFE-2",
            "tracker_ref": "RHAIRFE-2",
            "failed_reason": reason,
        }
        assert report["errors"] == []
        assert report["results"]["failed"] == 2 and report["results"]["errors"] == 0
        assert report["setup_error"] == reason
        assert list(report)[-1] == "setup_error"  # additive, after the body

    def test_later_batch_ids_are_reported_under_the_marker(self, art_dir, tmp_path, monkeypatch):
        """SETUP fails in batch 1: the ids of later batches have no task or review yet, but
        they failed for the same reason and must not vanish from the report."""
        marker = tmp_path / "setup-error.txt"
        marker.write_text("ERROR rfe: broken\n")
        process_ids = tmp_path / "process-ids.txt"
        process_ids.write_text("RHAIRFE-1\nRHAIRFE-7\n\nRHAIRFE-8\n")
        monkeypatch.setattr(generate_run_report, "SETUP_ERROR_FILE", str(marker))
        monkeypatch.setattr(generate_run_report, "PROCESS_IDS_FILE", str(process_ids))
        self._task(art_dir, "RHAIRFE-1")
        _write(f"{art_dir}/rfe-reviews/RHAIRFE-1-review.md", self.STUB.format(rfe_id="RHAIRFE-1"))
        report = build_report(["RHAIRFE-1"], "2026-08-18T09:00:00Z")
        assert [e["id"] for e in report["per_rfe"]] == ["RHAIRFE-1", "RHAIRFE-7", "RHAIRFE-8"]
        assert all(e["failed_reason"].startswith("setup_failed:") for e in report["per_rfe"])
        assert report["input_count"] == 1  # the run's own count is unchanged
        assert report["results"]["failed"] == 3

    def test_later_batch_ids_with_their_own_setup_stubs_are_still_listed_once(
        self, art_dir, tmp_path, monkeypatch
    ):
        """_fail_setup now stubs the later batches' ids too: each is still reported once."""
        marker = tmp_path / "setup-error.txt"
        marker.write_text("ERROR rfe: broken\n")
        process_ids = tmp_path / "process-ids.txt"
        process_ids.write_text("RHAIRFE-1\nRHAIRFE-7\n\nRHAIRFE-8\n")
        monkeypatch.setattr(generate_run_report, "SETUP_ERROR_FILE", str(marker))
        monkeypatch.setattr(generate_run_report, "PROCESS_IDS_FILE", str(process_ids))
        self._task(art_dir, "RHAIRFE-1")
        for rid in ("RHAIRFE-1", "RHAIRFE-7", "RHAIRFE-8"):
            _write(f"{art_dir}/rfe-reviews/{rid}-review.md", self.STUB.format(rfe_id=rid))
        report = build_report(["RHAIRFE-1"], "2026-08-18T09:00:00Z")
        assert [e["id"] for e in report["per_rfe"]] == ["RHAIRFE-1", "RHAIRFE-7", "RHAIRFE-8"]
        assert all(e["failed_reason"].startswith("setup_failed:") for e in report["per_rfe"])
        assert report["results"]["failed"] == 3

    def test_an_empty_marker_is_still_a_failure(self, art_dir, tmp_path, monkeypatch):
        """The marker is written whole or not at all; an empty one is a truncated write or a
        crash, and reading it as "no failure" would let submit publish (fullsend on #257)."""
        marker = tmp_path / "setup-error.txt"
        marker.write_text("\n")
        monkeypatch.setattr(generate_run_report, "SETUP_ERROR_FILE", str(marker))
        self._task(art_dir, "RHAIRFE-1")
        report = build_report(["RHAIRFE-1"], "2026-08-18T09:00:00Z")
        assert report["per_rfe"][0]["failed_reason"].startswith("setup_failed: marker ")
        assert "is empty" in report["setup_error"]

    def test_an_unreadable_marker_is_still_a_failure(self, art_dir, tmp_path, monkeypatch):
        marker = tmp_path / "setup-error.txt"
        marker.mkdir()  # exists, cannot be read as a file
        monkeypatch.setattr(generate_run_report, "SETUP_ERROR_FILE", str(marker))
        self._task(art_dir, "RHAIRFE-1")
        report = build_report(["RHAIRFE-1"], "2026-08-18T09:00:00Z")
        assert report["per_rfe"][0]["failed_reason"].startswith("setup_failed: marker ")
        assert "unreadable" in report["setup_error"]

    @pytest.mark.parametrize(
        "error",
        [
            f"{generate_run_report.SPLIT_REFUSED_PREFIX} too many leaf children",
            f"{generate_run_report.REVISION_INTERRUPTED_PREFIX} second pass",
            f"{generate_run_report.SPLIT_HELD_PREFIX} 3 children proposed, submission withheld",
            f"{generate_run_report.SPLIT_FAILED_PREFIX} exit 4",
            f"{generate_run_report.SPLIT_NOT_ATTEMPTED_PREFIX} wave stalled in SPLIT",
        ],
    )
    def test_the_marker_outranks_an_older_error_the_review_carries(
        self, art_dir, tmp_path, monkeypatch, error
    ):
        """A restored review from an earlier run may carry that run's split or hold marker;
        under this run's SETUP failure the id is setup-failed, neither blocked nor failed for
        the old reason (fullsend on #257). Its scores stay legible."""
        marker = tmp_path / "setup-error.txt"
        marker.write_text("ERROR rfe: pipeline.rubric.ref: missing\n")
        monkeypatch.setattr(generate_run_report, "SETUP_ERROR_FILE", str(marker))
        self._task(art_dir, "RHAIRFE-1")
        _write(
            f"{art_dir}/rfe-reviews/RHAIRFE-1-review.md",
            "---\nrfe_id: RHAIRFE-1\nscore: 6\npass: false\nrecommendation: split\n"
            "feasibility: feasible\nauto_revised: false\nneeds_attention: true\n"
            f'needs_attention_reason: "Agent failed: {error}"\nerror: "{error}"\n'
            "scores:\n  what: 2\n  why: 2\n  open_to_how: 1\n  not_a_task: 1\n  right_sized: 0\n"
            "type: rfe\n---\n\nToo big.\n",
        )
        report = build_report(["RHAIRFE-1"], "2026-08-18T09:00:00Z")
        [entry] = report["per_rfe"]
        assert entry["failed_reason"] == "setup_failed: ERROR rfe: pipeline.rubric.ref: missing"
        assert "blocked_reason" not in entry
        assert entry["after_score"] == 6
        results = report["results"]
        assert (results["failed"], results["blocked"], results["split"]) == (1, 0, 0)


class TestBindingHeader:
    """PR-3c (design §3.2.1 rule e, D11): the report carries the resolved type's EFFECTIVE
    tracker binding — ``{tracker, project, issue_type, source}`` — as an additive ``binding``
    key right after the self-describing header; everything else keeps its key order."""

    HEADER = ["report_schema_version", "type", "report_stage", "binding", "provenance"]
    BODY = ["run_id", "started", "completed", "input_count", "results"]
    BODY += ["before_scores_avg", "after_scores_avg"]

    @pytest.fixture
    def no_override(self, monkeypatch):
        for var in list(os.environ):
            if var.startswith(type_registry.BINDING_ENV_PREFIX):
                monkeypatch.delenv(var)
        for var in ("JIRA_PROJECT", "JIRA_ISSUE_TYPE"):
            monkeypatch.delenv(var, raising=False)

    def _one_rfe(self, art_dir):
        _write(
            f"{art_dir}/rfe-tasks/RHAIRFE-1234.md",
            TASK_TEMPLATE.format(rfe_id="RHAIRFE-1234", extra=""),
        )
        _write(
            f"{art_dir}/rfe-reviews/RHAIRFE-1234-review.md",
            REVIEW_TEMPLATE.format(
                rfe_id="RHAIRFE-1234",
                score=9,
                pass_val="true",
                recommendation="submit",
                right_sized=2,
            ),
        )

    def _initiative_dir(self, tmp_path):
        for d in ["initiatives", "initiative-reviews"]:
            os.makedirs(tmp_path / "artifacts" / d)
        return str(tmp_path / "artifacts")

    def test_descriptor_binding_by_default(self, no_override, art_dir, tmp_path):
        self._one_rfe(art_dir)
        report = build_report(["RHAIRFE-1234"], "2026-08-18T09:00:00Z")
        assert report["binding"] == {
            "tracker": "jira",
            "project": "RHAIRFE",
            "issue_type": "Feature Request",
            "source": "descriptor",
        }
        initiative = build_report(
            [],
            "2026-08-18T09:00:00Z",
            artifacts_dir=self._initiative_dir(tmp_path),
            entry_type=MEMBER,
        )
        assert initiative["binding"] == {
            "tracker": "jira",
            "project": "RHAISTRAT",
            "issue_type": "Initiative",
            "source": "descriptor",
        }

    def test_key_order_is_the_old_order_plus_the_additive_headers(
        self, no_override, art_dir, tmp_path
    ):
        self._one_rfe(art_dir)
        report = build_report(["RHAIRFE-1234"], "2026-08-18T09:00:00Z")
        assert list(report) == self.HEADER + self.BODY + ["per_rfe", "errors", "batch_size"]
        assert list(report["binding"]) == list(generate_run_report.BINDING_HEADER_KEYS)
        initiative = build_report(
            [],
            "2026-08-18T09:00:00Z",
            artifacts_dir=self._initiative_dir(tmp_path),
            entry_type=MEMBER,
        )
        assert list(initiative) == self.HEADER + self.BODY + ["per_initiative", "errors"]
        assert generate_run_report.REPORT_SCHEMA_VERSION == 1  # additive: no version bump

    def test_env_override_is_recorded_for_the_resolved_type_only(
        self, no_override, monkeypatch, art_dir, tmp_path
    ):
        monkeypatch.setenv(type_registry.binding_env_var("rfe", "PROJECT"), "KONFLUX")
        self._one_rfe(art_dir)
        report = build_report(["RHAIRFE-1234"], "2026-08-18T09:00:00Z")
        assert report["binding"] == {
            "tracker": "jira",
            "project": "KONFLUX",
            "issue_type": "Feature Request",
            "source": "env",
        }
        # The entry itself is unchanged: the id grammar and tracker_ref derivation are not
        # what the header describes.
        assert report["per_rfe"][0]["tracker_ref"] == "RHAIRFE-1234"
        initiative = build_report(
            [],
            "2026-08-18T09:00:00Z",
            artifacts_dir=self._initiative_dir(tmp_path),
            entry_type=MEMBER,
        )
        assert initiative["binding"]["project"] == "RHAISTRAT"
        assert initiative["binding"]["source"] == "descriptor"

    def test_shorthand_is_recorded_as_its_own_source(self, no_override, monkeypatch, art_dir):
        monkeypatch.setenv("JIRA_PROJECT", "KONFLUX")
        monkeypatch.setenv("JIRA_ISSUE_TYPE", "Story")
        self._one_rfe(art_dir)
        report = build_report(["RHAIRFE-1234"], "2026-08-18T09:00:00Z")
        assert report["binding"] == {
            "tracker": "jira",
            "project": "KONFLUX",
            "issue_type": "Story",
            "source": "shorthand",
        }

    def test_binding_header_helper_reads_the_given_env(self, no_override):
        env = {type_registry.binding_env_var(MEMBER, "PROJECT"): "PLAT"}
        assert generate_run_report._binding_header(MEMBER, env) == {
            "tracker": "jira",
            "project": "PLAT",
            "issue_type": "Initiative",
            "source": "env",
        }
        assert generate_run_report._binding_header("rfe", env)["source"] == "descriptor"

    def test_cli_writes_the_binding_header(self, tmp_path):
        art = str(tmp_path / "artifacts")
        os.makedirs(f"{art}/rfe-tasks")
        os.makedirs(f"{art}/rfe-reviews")
        self._one_rfe(art)
        env = {k: v for k, v in os.environ.items() if not k.startswith("RFE_CREATOR_BINDING_")}
        env.pop("JIRA_PROJECT", None)
        env.pop("JIRA_ISSUE_TYPE", None)
        cmd = [
            sys.executable,
            os.path.join(os.path.dirname(__file__), "..", "scripts", "generate_run_report.py"),
            "--start-time",
            "20260818-090000",
            "--artifacts-dir",
            art,
        ]
        result = subprocess.run(cmd, capture_output=True, text=True, env=env)
        assert result.returncode == 0, result.stderr
        assert result.stderr == ""  # no resolve line: the report is not an entry script (D3)
        with open(result.stdout.strip()) as f:
            text = f.read()
        # The YAML block as written, right after the header: binding, then the provenance
        # header (AISDLC-193; its commit is the test tree's own), then the body.
        # The CLI looks for the rubric checkout beside the artifacts directory, so the expected
        # value is computed from the same workspace root.
        prov = generate_run_report._provenance_header("rfe", workspace_root=os.path.dirname(art))
        commit = prov["pipeline_commit"] or "null"
        rubric = prov["rubric"]
        assert text.startswith(
            "report_schema_version: 1\ntype: rfe\nreport_stage: pre_submit\nbinding:\n"
            "  tracker: jira\n  project: RHAIRFE\n  issue_type: Feature Request\n"
            "  source: descriptor\nprovenance:\n"
            f"  pipeline_version: {prov['pipeline_version']}\n  pipeline_commit: {commit}\n"
            f"  rubric:\n    repo: {rubric['repo']}\n    ref: {rubric['ref']}\n"
            f"    path: {rubric['path']}\n    source: {rubric['source']}\n"
            f"    commit: {rubric['commit'] or 'null'}\nrun_id: 20260818-090000\n"
        )
        env[type_registry.binding_env_var("rfe", "PROJECT")] = "KONFLUX"
        result = subprocess.run(cmd, capture_output=True, text=True, env=env)
        assert result.returncode == 0, result.stderr
        with open(result.stdout.strip()) as f:
            written = yaml.safe_load(f)
        assert written["binding"] == {
            "tracker": "jira",
            "project": "KONFLUX",
            "issue_type": "Feature Request",
            "source": "env",
        }

    def test_cli_without_ids_or_reviews_dir_reports_the_setup_failure(self, tmp_path):
        """A run whose every stub write failed has no reviews (nor tasks) directory: under the
        SETUP marker the CLI still writes the report, listing every id of the run; without the
        marker the missing reviews directory stays an error."""
        work = tmp_path / "work"
        art = work / "artifacts"
        os.makedirs(art)
        os.makedirs(work / "tmp")
        process_ids = work / "tmp" / "pipeline-process-ids.txt"
        process_ids.write_text("RHAIRFE-7\nRHAIRFE-8\n")
        env = {k: v for k, v in os.environ.items() if not k.startswith("RFE_CREATOR_BINDING_")}
        env.pop("JIRA_PROJECT", None)
        env.pop("JIRA_ISSUE_TYPE", None)
        script = os.path.abspath(
            os.path.join(os.path.dirname(__file__), "..", "scripts", "generate_run_report.py")
        )
        cmd = [
            sys.executable,
            script,
            "--start-time",
            "20260818-090000",
            "--artifacts-dir",
            str(art),
        ]

        result = subprocess.run(cmd, capture_output=True, text=True, env=env, cwd=work)
        assert result.returncode == 2
        assert "no reviews directory" in result.stderr
        assert not os.path.exists(art / "auto-fix-runs")

        (work / "tmp" / "pipeline-setup-error.txt").write_text("ERROR rfe: broken\n")
        result = subprocess.run(cmd, capture_output=True, text=True, env=env, cwd=work)
        assert result.returncode == 0, result.stderr
        with open(work / result.stdout.strip()) as f:
            written = yaml.safe_load(f)
        assert [e["id"] for e in written["per_rfe"]] == ["RHAIRFE-7", "RHAIRFE-8"]
        assert all(e["failed_reason"].startswith("setup_failed:") for e in written["per_rfe"])
        assert written["results"]["failed"] == 2
        assert written["setup_error"].startswith("setup_failed:")

    def test_a_malformed_override_fails_the_report_loudly(
        self, no_override, monkeypatch, art_dir, capsys
    ):
        self._one_rfe(art_dir)
        monkeypatch.setenv(type_registry.binding_env_var("rfe", "PROJECT"), "bad-key")
        with pytest.raises(type_registry.RegistryError):
            build_report(["RHAIRFE-1234"], "2026-08-18T09:00:00Z")
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "generate_run_report.py",
                "--start-time",
                "20260818-090000",
                "--artifacts-dir",
                art_dir,
            ],
        )
        with pytest.raises(SystemExit) as excinfo:
            generate_run_report.main()
        assert excinfo.value.code == 1
        assert capsys.readouterr().err == (
            "Error: RFE_CREATOR_BINDING_RFE_PROJECT='bad-key': expected an upper-case tracker "
            "project key\n"
        )
        assert not os.path.exists(f"{art_dir}/auto-fix-runs")


class TestProvenanceHeader:
    """AISDLC-193: the report says what judged the run — the plugin version, the checkout's
    commit and the descriptor's rubric pin — as an additive ``provenance`` key right after
    ``binding``. No schema version bump; readers that predate it ignore it."""

    def _one_rfe(self, art_dir):
        _write(
            f"{art_dir}/rfe-tasks/RHAIRFE-1234.md",
            TASK_TEMPLATE.format(rfe_id="RHAIRFE-1234", extra=""),
        )
        _write(
            f"{art_dir}/rfe-reviews/RHAIRFE-1234-review.md",
            REVIEW_TEMPLATE.format(
                rfe_id="RHAIRFE-1234",
                score=9,
                pass_val="true",
                recommendation="submit",
                right_sized=2,
            ),
        )

    @pytest.fixture(autouse=True)
    def _no_rubric_override_and_no_checkout(self, monkeypatch, tmp_path):
        """The bootstrap's overrides and a vendored checkout belong to the tests that set
        them up; a developer's shell or .context/ must not leak into the others."""
        monkeypatch.delenv(generate_run_report.RUBRIC_REPO_ENV, raising=False)
        monkeypatch.delenv(generate_run_report.RUBRIC_REF_ENV, raising=False)
        monkeypatch.setattr(
            generate_run_report, "ASSESS_CONTEXT_DIR", str(tmp_path / "no-such-checkout")
        )

    @staticmethod
    def _git_repo(path):
        """A git repository with one commit at ``path``; returns its HEAD."""
        env = {
            **os.environ,
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@example.com",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.com",
        }
        os.makedirs(path, exist_ok=True)
        for args in (["init", "-q"], ["commit", "-q", "--allow-empty", "-m", "one"]):
            subprocess.run(["git", "-C", str(path), *args], check=True, env=env)
        return subprocess.run(
            ["git", "-C", str(path), "rev-parse", "HEAD"], capture_output=True, text=True
        ).stdout.strip()

    def test_rubric_is_the_descriptor_pin_for_each_type(self, art_dir, tmp_path):
        self._one_rfe(art_dir)
        report = build_report(["RHAIRFE-1234"], "2026-08-18T09:00:00Z")
        rfe = generate_run_report._TYPES.get("rfe")
        assert report["provenance"]["rubric"] == {
            "repo": rfe.get("pipeline.rubric.repo"),
            "ref": rfe.get("pipeline.rubric.ref"),
            "path": rfe.get("pipeline.rubric.path"),
            "source": "descriptor",
            "commit": None,  # no vendored checkout in this test tree
        }
        assert re.fullmatch(r"[0-9a-f]{40}", report["provenance"]["rubric"]["ref"])
        for d in ["initiatives", "initiative-reviews"]:
            os.makedirs(tmp_path / "artifacts" / d)
        initiative = build_report(
            [],
            "2026-08-18T09:00:00Z",
            artifacts_dir=str(tmp_path / "artifacts"),
            entry_type=MEMBER,
        )
        ini = generate_run_report._TYPES.get(MEMBER)
        assert initiative["provenance"]["rubric"]["path"] == ini.get("pipeline.rubric.path")
        assert list(initiative["provenance"]) == ["pipeline_version", "pipeline_commit", "rubric"]
        assert list(initiative["provenance"]["rubric"]) == list(
            generate_run_report.PROVENANCE_RUBRIC_KEYS
        )

    def test_pipeline_version_is_the_manifest_version(self, art_dir):
        self._one_rfe(art_dir)
        manifest = json.loads(
            (type_registry.PLUGIN_ROOT / ".claude-plugin" / "plugin.json").read_text()
        )
        report = build_report(["RHAIRFE-1234"], "2026-08-18T09:00:00Z")
        assert report["provenance"]["pipeline_version"] == manifest["version"]

    def test_pipeline_commit_is_the_checkout_head(self, art_dir):
        """The test tree is a git checkout (a worktree counts): the report names its HEAD."""
        self._one_rfe(art_dir)
        head = subprocess.run(
            ["git", "-C", str(type_registry.PLUGIN_ROOT), "rev-parse", "--verify", "HEAD"],
            capture_output=True,
            text=True,
        )
        report = build_report(["RHAIRFE-1234"], "2026-08-18T09:00:00Z")
        if head.returncode == 0:
            assert report["provenance"]["pipeline_commit"] == head.stdout.strip()
        else:  # a tree that is not a checkout reports None, never a guess
            assert report["provenance"]["pipeline_commit"] is None

    def test_outside_a_checkout_the_commit_is_none_and_the_report_still_writes(
        self, art_dir, monkeypatch
    ):
        self._one_rfe(art_dir)

        def no_git(*args, **kwargs):
            raise FileNotFoundError("git")

        monkeypatch.setattr(generate_run_report.subprocess, "run", no_git)
        report = build_report(["RHAIRFE-1234"], "2026-08-18T09:00:00Z")
        assert report["provenance"]["pipeline_commit"] is None
        assert report["provenance"]["pipeline_version"] is not None

    def test_an_unreadable_manifest_yields_none_not_a_crash(self, art_dir, monkeypatch):
        self._one_rfe(art_dir)
        monkeypatch.setattr(type_registry, "PLUGIN_ROOT", type_registry.PLUGIN_ROOT / "nope")
        report = build_report(["RHAIRFE-1234"], "2026-08-18T09:00:00Z")
        assert report["provenance"]["pipeline_version"] is None
        assert report["provenance"]["pipeline_commit"] is None
        assert report["provenance"]["rubric"]["ref"]  # the descriptor pin needs no tree

    def test_bootstrap_overrides_are_recorded_as_the_effective_rubric(self, art_dir, monkeypatch):
        """ASSESS_RFE_REPO / ASSESS_RFE_REF send the bootstrap elsewhere for an ad-hoc run;
        the report must say so instead of repeating the descriptor pin (Qodo on #256)."""
        self._one_rfe(art_dir)
        monkeypatch.setenv(generate_run_report.RUBRIC_REPO_ENV, "acme/assess-fork")
        monkeypatch.setenv(generate_run_report.RUBRIC_REF_ENV, "experiment-branch")
        rubric = build_report(["RHAIRFE-1234"], "2026-08-18T09:00:00Z")["provenance"]["rubric"]
        assert rubric["repo"] == "https://github.com/acme/assess-fork"  # bootstrap's slug rule
        assert rubric["ref"] == "experiment-branch"
        assert rubric["source"] == "env"
        assert rubric["path"] == generate_run_report._TYPES.get("rfe").get("pipeline.rubric.path")

    def test_one_override_alone_still_marks_the_source_as_env(self, art_dir, monkeypatch):
        self._one_rfe(art_dir)
        monkeypatch.setenv(generate_run_report.RUBRIC_REF_ENV, "abc123")
        rubric = build_report(["RHAIRFE-1234"], "2026-08-18T09:00:00Z")["provenance"]["rubric"]
        assert rubric["source"] == "env"
        assert rubric["ref"] == "abc123"
        assert rubric["repo"] == generate_run_report._TYPES.get("rfe").get("pipeline.rubric.repo")

    def test_rubric_commit_is_the_vendored_checkouts_head(self, art_dir, tmp_path, monkeypatch):
        self._one_rfe(art_dir)
        checkout = tmp_path / ".context" / "assess-rfe"
        head = self._git_repo(checkout)
        monkeypatch.setattr(generate_run_report, "ASSESS_CONTEXT_DIR", str(checkout))
        rubric = build_report(["RHAIRFE-1234"], "2026-08-18T09:00:00Z")["provenance"]["rubric"]
        assert rubric["commit"] == head

    def test_a_materialized_tree_reports_the_recorded_commit(self, art_dir, tmp_path, monkeypatch):
        """#334: .context/assess-rfe is plain files, so bootstrap records the commit it
        copied; the report must name the revision the scorer read, not null."""
        self._one_rfe(art_dir)
        tree = tmp_path / ".context" / "assess-rfe"
        tree.mkdir(parents=True)
        head = "a" * 40
        (tree.parent / "assess-rfe.commit").write_text(head + "\n")
        monkeypatch.setattr(generate_run_report, "ASSESS_CONTEXT_DIR", str(tree))
        rubric = build_report(["RHAIRFE-1234"], "2026-08-18T09:00:00Z")["provenance"]["rubric"]
        assert rubric["commit"] == head

    def test_a_readable_checkout_head_wins_over_a_stale_marker(
        self, art_dir, tmp_path, monkeypatch
    ):
        """The committed revision is what the scorer read; a leftover marker must not
        override a checkout that still answers for itself."""
        self._one_rfe(art_dir)
        tree = tmp_path / ".context" / "assess-rfe"
        head = self._git_repo(tree)
        (tree.parent / "assess-rfe.commit").write_text("a" * 40 + "\n")
        monkeypatch.setattr(generate_run_report, "ASSESS_CONTEXT_DIR", str(tree))
        rubric = build_report(["RHAIRFE-1234"], "2026-08-18T09:00:00Z")["provenance"]["rubric"]
        assert rubric["commit"] == head

    def test_the_marker_name_follows_the_tree_name(self, art_dir, tmp_path, monkeypatch):
        """bootstrap.sh names the marker "$CONTEXT_DIR.commit"; the report derives it the
        same way rather than assuming the tree is called assess-rfe."""
        self._one_rfe(art_dir)
        tree = tmp_path / ".context" / "other-rubric"
        tree.mkdir(parents=True)
        (tree.parent / "assess-rfe.commit").write_text("a" * 40 + "\n")
        (tree.parent / "other-rubric.commit").write_text("b" * 40 + "\n")
        monkeypatch.setattr(generate_run_report, "ASSESS_CONTEXT_DIR", str(tree))
        rubric = build_report(["RHAIRFE-1234"], "2026-08-18T09:00:00Z")["provenance"]["rubric"]
        assert rubric["commit"] == "b" * 40

    def test_a_malformed_commit_marker_is_ignored(self, art_dir, tmp_path, monkeypatch):
        self._one_rfe(art_dir)
        tree = tmp_path / ".context" / "assess-rfe"
        tree.mkdir(parents=True)
        (tree.parent / "assess-rfe.commit").write_text("not-a-sha\n")
        monkeypatch.setattr(generate_run_report, "ASSESS_CONTEXT_DIR", str(tree))
        assert (
            build_report(["RHAIRFE-1234"], "2026-08-18T09:00:00Z")["provenance"]["rubric"]["commit"]
            is None
        )

    def test_a_rubric_directory_inside_another_repo_is_not_given_that_repos_commit(
        self, art_dir, tmp_path, monkeypatch
    ):
        outer = tmp_path / "outer"
        self._git_repo(outer)
        nested = outer / ".context" / "assess-rfe"
        os.makedirs(nested)  # files copied in, no checkout of its own
        self._one_rfe(art_dir)
        monkeypatch.setattr(generate_run_report, "ASSESS_CONTEXT_DIR", str(nested))
        assert (
            build_report(["RHAIRFE-1234"], "2026-08-18T09:00:00Z")["provenance"]["rubric"]["commit"]
            is None
        )

    def test_a_checkout_path_with_spaces_still_yields_its_head(
        self, art_dir, tmp_path, monkeypatch
    ):
        """git prints the top level and the SHA on two lines; a path with spaces must not be
        split into more tokens (fullsend review on #256)."""
        self._one_rfe(art_dir)
        checkout = tmp_path / "with space" / ".context" / "assess-rfe"
        head = self._git_repo(checkout)
        monkeypatch.setattr(generate_run_report, "ASSESS_CONTEXT_DIR", str(checkout))
        rubric = build_report(["RHAIRFE-1234"], "2026-08-18T09:00:00Z")["provenance"]["rubric"]
        assert rubric["commit"] == head

    def test_a_credential_in_the_repo_override_is_not_recorded(self, art_dir, monkeypatch):
        self._one_rfe(art_dir)
        monkeypatch.setenv(
            generate_run_report.RUBRIC_REPO_ENV,
            "https://user:s3cr3t-token@git.example.com/x/assess.git",
        )
        report = build_report(["RHAIRFE-1234"], "2026-08-18T09:00:00Z")
        assert report["provenance"]["rubric"]["repo"] == "https://git.example.com/x/assess.git"
        assert "s3cr3t" not in yaml.safe_dump(report)

    def test_query_and_fragment_credentials_are_not_recorded(self, art_dir, monkeypatch):
        """A token can ride a URL's query or fragment as well as its userinfo (fullsend review
        on #256); neither identifies a repository, so both are dropped, in the whole report."""
        self._one_rfe(art_dir)
        monkeypatch.setenv(
            generate_run_report.RUBRIC_REPO_ENV,
            "https://u:p4ss@git.example.com/x/assess.git?access_token=qu3ry-s3cr3t#fr4g-s3cr3t",
        )
        report = build_report(["RHAIRFE-1234"], "2026-08-18T09:00:00Z")
        assert report["provenance"]["rubric"]["repo"] == "https://git.example.com/x/assess.git"
        dumped = yaml.safe_dump(report)
        for secret in ("p4ss", "qu3ry-s3cr3t", "fr4g-s3cr3t"):
            assert secret not in dumped

    def test_an_scp_style_token_is_not_recorded_in_the_whole_report(self, art_dir, monkeypatch):
        self._one_rfe(art_dir)
        monkeypatch.setenv(
            generate_run_report.RUBRIC_REPO_ENV, "scp-s3cr3t@git.example.com:x/assess.git"
        )
        report = build_report(["RHAIRFE-1234"], "2026-08-18T09:00:00Z")
        assert report["provenance"]["rubric"]["repo"] == "git.example.com:x/assess.git"
        assert "scp-s3cr3t" not in yaml.safe_dump(report)

    def test_a_url_the_parser_rejects_is_recorded_as_none_not_raised(self, art_dir, monkeypatch):
        """urlsplit raises on an unmatched IPv6 bracket; that must cost the identity, not the
        report, and the raw (possibly credential-bearing) value must not be written instead."""
        assert generate_run_report._repo_url("https://u:t@[2001:db8::1/r.git") is None
        self._one_rfe(art_dir)
        monkeypatch.setenv(
            generate_run_report.RUBRIC_REPO_ENV, "https://u:s3cr3t@[2001:db8::1/r.git"
        )
        report = build_report(["RHAIRFE-1234"], "2026-08-18T09:00:00Z")
        assert report["provenance"]["rubric"]["repo"] is None
        assert "s3cr3t" not in yaml.safe_dump(report)

    @pytest.mark.parametrize(
        "override",
        [
            "https://user:CRED-1234?x@git.example.com/x/assess.git",
            "https://user:CRED-1234#x@git.example.com/x/assess.git",
            "https::https://user:CRED-1234?x@git.example.com/x/assess.git",
            "https::https://user:CRED-1234#x@git.example.com/x/assess.git",
        ],
    )
    def test_an_unescaped_delimiter_in_the_userinfo_does_not_record_the_credential(
        self, art_dir, monkeypatch, override
    ):
        """An unescaped ``?`` or ``#`` in the userinfo ends the authority early: the netloc is
        the userinfo itself, so the credential would be recorded as the host (fullsend review
        on #256). Such a URL cannot be normalized safely, so no identity is recorded."""
        self._one_rfe(art_dir)
        monkeypatch.setenv(generate_run_report.RUBRIC_REPO_ENV, override)
        report = build_report(["RHAIRFE-1234"], "2026-08-18T09:00:00Z")
        assert report["provenance"]["rubric"]["repo"] is None
        assert "CRED-1234" not in yaml.safe_dump(report)

    def test_a_numeric_port_and_a_bracketed_ipv6_literal_with_a_port_are_unchanged(self):
        f = generate_run_report._repo_url
        assert f("https://h.example:8443/r.git") == "https://h.example:8443/r.git"
        assert f("https://[2001:db8::1]:8443/r.git") == "https://[2001:db8::1]:8443/r.git"

    def test_the_remote_helper_spelling_is_reduced_to_a_credential_free_url(
        self, art_dir, monkeypatch
    ):
        """git accepts ``<transport>::<url>``; urlsplit puts the inner URL, credential and all,
        in the path (fullsend review on #256). The identity is the inner URL, sanitized."""
        f = generate_run_report._repo_url
        assert f("https::https://user:secret@host.example/x.git") == "https://host.example/x.git"
        self._one_rfe(art_dir)
        monkeypatch.setenv(
            generate_run_report.RUBRIC_REPO_ENV,
            "https::https://user:h3lp3r-s3cr3t@host.example/x.git",
        )
        report = build_report(["RHAIRFE-1234"], "2026-08-18T09:00:00Z")
        assert report["provenance"]["rubric"]["repo"] == "https://host.example/x.git"
        assert "h3lp3r-s3cr3t" not in yaml.safe_dump(report)

    def test_a_url_without_a_host_or_with_a_second_url_in_its_path_is_none(self):
        f = generate_run_report._repo_url
        assert f("https:///x.git") is None  # no host to cut a credential from
        assert f("https://host.example/https://user:secret@other/x.git") is None
        assert f("https://host.example/x@y.git") is None

    def test_ipv6_hosts_ports_and_malformed_ports_survive_the_stripping(self):
        f = generate_run_report._repo_url
        assert f("ssh://git@[2001:db8::1]/rubric.git") == "ssh://[2001:db8::1]/rubric.git"
        assert f("https://u:t@[2001:db8::1]:8443/r.git") == "https://[2001:db8::1]:8443/r.git"
        # A non-numeric port is what a colon-separated userinfo cut off by an unescaped
        # delimiter looks like, so it costs the identity rather than being kept.
        assert f("https://u:t@h.example:notaport/r.git") is None
        assert f("https://h.example:8443/r.git?x=1") == "https://h.example:8443/r.git"

    def test_scp_and_slug_spellings_are_kept_as_the_bootstrap_reads_them(self):
        # The scp spelling loses its user part: `git` carries no information and a token in
        # its place must not reach the report.
        assert (
            generate_run_report._repo_url("git@github.com:acme/assess.git")
            == "github.com:acme/assess.git"
        )
        assert (
            generate_run_report._repo_url("s3cr3t-token@git.example.com:acme/assess.git")
            == "git.example.com:acme/assess.git"
        )
        assert generate_run_report._repo_url("acme/assess") == "https://github.com/acme/assess"
        assert (
            generate_run_report._repo_url("https://h.example:8443/r.git")
            == "https://h.example:8443/r.git"
        )
        assert generate_run_report._repo_url(None) is None

    @pytest.mark.parametrize(
        ("override", "recorded", "secret"),
        [
            ("acme/assess?access_token=SECRET#PRIVATE", "https://github.com/acme/assess", "SECRET"),
            (
                "user:TOKEN@host.example:acme/assess.git",
                "host.example:acme/assess.git",
                "TOKEN",
            ),
            ("TOKEN@host.example:acme/assess.git", "host.example:acme/assess.git", "TOKEN"),
        ],
    )
    def test_slug_and_scp_credentials_are_not_recorded_in_the_whole_report(
        self, art_dir, monkeypatch, override, recorded, secret
    ):
        """A slug may carry a query or fragment, and an scp userinfo may hold a colon; neither
        may reach the report (fullsend review on #256)."""
        self._one_rfe(art_dir)
        monkeypatch.setenv(generate_run_report.RUBRIC_REPO_ENV, override)
        report = build_report(["RHAIRFE-1234"], "2026-08-18T09:00:00Z")
        assert report["provenance"]["rubric"]["repo"] == recorded
        dumped = yaml.safe_dump(report)
        assert secret not in dumped
        assert "PRIVATE" not in dumped

    @pytest.mark.parametrize(
        ("override", "recorded", "secret"),
        [
            (
                "user:TOKEN@host.example:acme/assess.git?access_token=SECRET#PRIVATE",
                "host.example:acme/assess.git",
                "SECRET",
            ),
            (
                "transport::host.example:acme/assess.git?access_token=SECRET",
                "host.example:acme/assess.git",
                "SECRET",
            ),
            (
                "transport::user:TOKEN@host.example:acme/assess.git#SECRET",
                "host.example:acme/assess.git",
                "SECRET",
            ),
            ("host.example:?access_token=SECRET", None, "SECRET"),
            ("host.example:#SECRET", None, "SECRET"),
        ],
    )
    def test_scp_query_fragment_and_transport_prefix_are_not_recorded(
        self, art_dir, monkeypatch, override, recorded, secret
    ):
        """git's ``<transport>::`` prefix also fronts an scp-like value, and an scp-like path
        may carry a query or fragment; neither may reach the report (fullsend review on #256)."""
        self._one_rfe(art_dir)
        monkeypatch.setenv(generate_run_report.RUBRIC_REPO_ENV, override)
        report = build_report(["RHAIRFE-1234"], "2026-08-18T09:00:00Z")
        assert report["provenance"]["rubric"]["repo"] == recorded
        dumped = yaml.safe_dump(report)
        assert secret not in dumped
        assert "TOKEN" not in dumped
        assert "PRIVATE" not in dumped

    @pytest.mark.parametrize(
        "ref", ["main", "release/1.2", "v1.0.0-rc.1", "0123456789abcdef0123456789abcdef01234567"]
    )
    def test_a_plausible_ref_override_is_recorded_as_given(self, art_dir, monkeypatch, ref):
        self._one_rfe(art_dir)
        monkeypatch.setenv(generate_run_report.RUBRIC_REF_ENV, ref)
        rubric = build_report(["RHAIRFE-1234"], "2026-08-18T09:00:00Z")["provenance"]["rubric"]
        assert rubric["ref"] == ref
        assert rubric["source"] == "env"

    @pytest.mark.parametrize("ref", ["ref?token=SECRET", "-leading-dash", "a b", "x#SECRET"])
    def test_an_implausible_ref_override_is_not_recorded_but_source_stays_env(
        self, art_dir, monkeypatch, ref
    ):
        self._one_rfe(art_dir)
        monkeypatch.setenv(generate_run_report.RUBRIC_REF_ENV, ref)
        report = build_report(["RHAIRFE-1234"], "2026-08-18T09:00:00Z")
        assert report["provenance"]["rubric"]["ref"] is None
        assert report["provenance"]["rubric"]["source"] == "env"
        assert "SECRET" not in yaml.safe_dump(report)

    def test_a_slug_without_a_credential_is_unchanged(self):
        f = generate_run_report._repo_url
        assert f("acme/assess") == "https://github.com/acme/assess"
        assert f("acme/assess.git") == "https://github.com/acme/assess.git"

    def test_an_scp_form_with_an_at_sign_in_the_path_is_none(self):
        f = generate_run_report._repo_url
        assert f("git@host.example:acme/as@sess.git") is None
        assert f("host.example:acme/as@sess.git") is None
        assert f("host.example:") is None  # empty path
        assert f("@host.example") is None  # no path at all

    @pytest.mark.parametrize(
        ("override", "recorded"),
        [
            ("host.example:acme/assess.git?x=a::CRED-1234", "host.example:acme/assess.git"),
            ("host.example:acme/assess.git#x=a::CRED-1234", "host.example:acme/assess.git"),
            ("host.example:acme/assess.git?x=a@b:CRED-1234", None),
            ("host.example:acme/assess.git#x=a@b:CRED-1234", None),
            ("user@host.example:acme/assess.git?a=b@c:CRED-1234", None),
        ],
    )
    def test_an_scp_query_is_cut_before_the_userinfo_and_path_are_read(
        self, art_dir, monkeypatch, override, recorded
    ):
        """A query holding only a "::" must not be read as a transport prefix; one holding an
        "@" cannot be told from a userinfo holding the delimiter, so it records no identity
        (fullsend review on #256)."""
        self._one_rfe(art_dir)
        monkeypatch.setenv(generate_run_report.RUBRIC_REPO_ENV, override)
        report = build_report(["RHAIRFE-1234"], "2026-08-18T09:00:00Z")
        assert report["provenance"]["rubric"]["repo"] == recorded
        assert "CRED-1234" not in yaml.safe_dump(report)

    @pytest.mark.parametrize(
        "override",
        [
            "CRED-1234?x@host.example:acme/assess.git",
            "CRED-1234#x@host.example:acme/assess.git",
            "user:CRED-1234?x@host.example:acme/assess.git",
            "user:CRED-1234#x@host.example:acme/assess.git",
            "transport::CRED-1234?x@host.example:acme/assess.git",
            "transport::user:CRED-1234#x@host.example:acme/assess.git",
            "CRED-1234?x@acme/assess",
            "CRED-1234#x@acme/assess",
        ],
    )
    def test_a_delimiter_in_a_scheme_less_userinfo_does_not_record_the_credential(
        self, art_dir, monkeypatch, override
    ):
        """An unescaped ``?`` or ``#`` in a scheme-less userinfo must not leave its prefix
        to be recorded as a slug or an scp host (the URL branch refuses the same case)."""
        self._one_rfe(art_dir)
        monkeypatch.setenv(generate_run_report.RUBRIC_REPO_ENV, override)
        report = build_report(["RHAIRFE-1234"], "2026-08-18T09:00:00Z")
        assert report["provenance"]["rubric"]["repo"] is None
        assert "CRED-1234" not in yaml.safe_dump(report)

    def test_only_an_owner_repo_slug_becomes_a_github_url(self):
        f = generate_run_report._repo_url
        assert f("assess") is None  # one segment
        assert f("a/b/c") is None  # three segments
        assert f("acme//assess") is None
        assert f("acme/assess/") is None
        assert f("acme/as sess") is None
        assert f("acme/assess") == "https://github.com/acme/assess"
        assert f("acme/assess.git") == "https://github.com/acme/assess.git"
        assert f("acme/assess?x=1") == "https://github.com/acme/assess"
        assert f("acme/assess.git#frag") == "https://github.com/acme/assess.git"

    def test_the_transport_prefixed_url_form_is_still_credential_free(self, art_dir, monkeypatch):
        self._one_rfe(art_dir)
        monkeypatch.setenv(
            generate_run_report.RUBRIC_REPO_ENV,
            "https::https://user:CRED-1234@host.example/x.git",
        )
        report = build_report(["RHAIRFE-1234"], "2026-08-18T09:00:00Z")
        assert report["provenance"]["rubric"]["repo"] == "https://host.example/x.git"
        assert "CRED-1234" not in yaml.safe_dump(report)

    def test_a_double_colon_not_after_a_leading_transport_word_is_not_a_prefix(self):
        f = generate_run_report._repo_url
        # In the path of an scp-like value, and in front of a non-word start: kept as-is.
        assert f("host.example:acme/x::y") == "host.example:acme/x::y"
        assert f("1abc::x") == "1abc::x"
        # Only the leading transport word is stripped, once per recursion.
        assert f("ext::host.example:acme/x.git") == "host.example:acme/x.git"
        # Nothing usable left after the query or fragment is cut.
        assert f("?token=CRED-1234") is None
        assert f("#CRED-1234") is None

    def test_the_rubric_checkout_is_found_beside_the_artifacts_not_in_the_cwd(
        self, tmp_path, monkeypatch
    ):
        """The report is built for the workspace whose artifacts it reads: the checkout is
        looked up in the parent of the artifacts directory, not wherever the process runs."""
        monkeypatch.setattr(
            generate_run_report, "ASSESS_CONTEXT_DIR", ".context/assess-rfe"
        )  # the real default, relative
        first = tmp_path / "first"
        second = tmp_path / "second"
        first_head = self._git_repo(first / ".context" / "assess-rfe")
        # A different commit message makes the two heads differ.
        second_checkout = second / ".context" / "assess-rfe"
        self._git_repo(second_checkout)
        subprocess.run(
            ["git", "-C", str(second_checkout), "commit", "-q", "--allow-empty", "-m", "two"],
            check=True,
            env={
                **os.environ,
                "GIT_AUTHOR_NAME": "t",
                "GIT_AUTHOR_EMAIL": "t@example.com",
                "GIT_COMMITTER_NAME": "t",
                "GIT_COMMITTER_EMAIL": "t@example.com",
            },
        )
        second_head = subprocess.run(
            ["git", "-C", str(second_checkout), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        assert first_head != second_head
        art = second / "artifacts"
        self._one_rfe(str(art))
        monkeypatch.chdir(first)
        rubric = build_report(["RHAIRFE-1234"], "2026-08-18T09:00:00Z", artifacts_dir=str(art))[
            "provenance"
        ]["rubric"]
        assert rubric["commit"] == second_head

    def test_a_plugin_directory_inside_another_repo_reports_no_commit(
        self, art_dir, tmp_path, monkeypatch
    ):
        """A marketplace install is not a checkout; if it sits inside some other repository,
        git would answer with that repository's HEAD. The report says null instead."""
        outer = tmp_path / "outer"
        self._git_repo(outer)
        nested = outer / "plugins" / "rfe-creator"
        os.makedirs(nested / ".claude-plugin")
        (nested / ".claude-plugin" / "plugin.json").write_text(json.dumps({"version": "9.9.9"}))
        self._one_rfe(art_dir)
        monkeypatch.setattr(type_registry, "PLUGIN_ROOT", nested)
        prov = build_report(["RHAIRFE-1234"], "2026-08-18T09:00:00Z")["provenance"]
        assert prov["pipeline_commit"] is None
        assert prov["pipeline_version"] == "9.9.9"


class TestHierarchyParentIsNotASplitParent:
    """Since Initiatives live in RHAISTRAT (2026-10-28) a fetched Initiative's Outcome parent is in
    the type's own key family, exactly like a split parent. split_children_map tells them apart by
    the workspace rule: a split parent has a task here (archived by the split, or torn mid-write),
    an Outcome never does."""

    TASK = (
        "---\ninitiative_id: {iid}\ntitle: Serve models\npriority: Major\nstatus: Submitted\n"
        "{extra}---\n\nBody.\n"
    )

    def _config(self):
        return generate_run_report.TYPE_CONFIG[MEMBER]

    def test_an_outcome_without_a_task_is_a_hierarchy_link(self, art_dir):
        _write(
            f"{art_dir}/initiatives/RHAISTRAT-8.md",
            self.TASK.format(iid="RHAISTRAT-8", extra="parent_key: RHAISTRAT-50\n"),
        )
        assert generate_run_report.split_children_map(art_dir, self._config()) == {}

    def test_a_parent_with_a_task_is_a_split_parent(self, art_dir):
        _write(
            f"{art_dir}/initiatives/RHAISTRAT-8.md",
            self.TASK.format(iid="RHAISTRAT-8", extra="parent_key: RHAISTRAT-50\n"),
        )
        _write(
            f"{art_dir}/initiatives/RHAISTRAT-50.md",
            self.TASK.format(iid="RHAISTRAT-50", extra="").replace("Submitted", "Archived"),
        )
        assert generate_run_report.split_children_map(art_dir, self._config()) == {
            "RHAISTRAT-50": ["RHAISTRAT-8"]
        }

    def test_a_torn_parent_task_still_counts(self, art_dir):
        _write(
            f"{art_dir}/initiatives/RHAISTRAT-8.md",
            self.TASK.format(iid="RHAISTRAT-8", extra="parent_key: RHAISTRAT-50\n"),
        )
        _write(f"{art_dir}/initiatives/RHAISTRAT-50.md", "---\ninitiative_id: RHAIS")
        assert generate_run_report.split_children_map(art_dir, self._config()) == {
            "RHAISTRAT-50": ["RHAISTRAT-8"]
        }


class TestNeedsAttentionNoteOnEntries:
    """AISDLC-191: the descriptor's extra_entry_fields carry needs_attention_source and
    needs_attention_reason, so a misfiled item's note reaches the run report; an entry whose
    review never set them gains no keys."""

    def _item(self, art_dir, rfe_id, extra_fm=""):
        _write(
            f"{art_dir}/rfe-tasks/{rfe_id}.md",
            f"---\nrfe_id: {rfe_id}\ntitle: T\npriority: Major\nstatus: Ready\n---\n\nBody.\n",
        )
        _write(
            f"{art_dir}/rfe-reviews/{rfe_id}-review.md",
            f"---\nrfe_id: {rfe_id}\nscore: 9\npass: true\nrecommendation: submit\n"
            f"feasibility: feasible\nauto_revised: false\n{extra_fm}"
            "scores:\n  what: 2\n  why: 2\n  open_to_how: 2\n  not_a_task: 2\n  right_sized: 2\n"
            "---\n\nok.\n",
        )

    def test_a_misfiled_item_carries_source_and_reason(self, art_dir):
        reason = (
            "likely an Initiative: a quarter-long objective across three teams; "
            "consider /rfe-create --type initiative"
        )
        self._item(
            art_dir,
            "RHAIRFE-9001",
            f"needs_attention: true\nneeds_attention_source: classification\n"
            f"needs_attention_reason: '{reason}'\n",
        )
        self._item(art_dir, "RHAIRFE-9002", "needs_attention: false\n")
        report = build_report(["RHAIRFE-9001", "RHAIRFE-9002"], "2026-11-02T13:00:00Z", 5, [], [])
        by_id = {e["id"]: e for e in report["per_rfe"]}
        flagged, clean = by_id["RHAIRFE-9001"], by_id["RHAIRFE-9002"]
        assert flagged["needs_attention"] is True
        assert flagged["needs_attention_source"] == "classification"
        assert flagged["needs_attention_reason"] == reason
        assert clean["needs_attention"] is False
        assert "needs_attention_source" not in clean and "needs_attention_reason" not in clean
