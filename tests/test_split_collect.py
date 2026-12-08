"""Tests for scripts/split_collect.py: the first review's split verdict is recorded
(before_recommendation) before the step rewrites a no-split or childless split to revise,
so the eval's first_review_expectation can grade it in batch mode as in case mode (#314)."""

import os
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

import split_collect  # noqa: E402
from artifact_utils import read_frontmatter  # noqa: E402

TYPES = [
    ("rfe", "RHAIRFE-10", "rfe_id", "artifacts/rfe-reviews", "rfe-review"),
    ("initiative", "INIT-10", "initiative_id", "artifacts/initiative-reviews", None),
]
RFE_SCORES = "what: 2\n  why: 2\n  open_to_how: 2\n  not_a_task: 2\n  right_sized: 0"
INIT_SCORES = "what: 2\n  why: 2\n  scope: 2\n  open_to_how: 2\n  right_sized: 0"


def _review(id_field, item_id, typ, recommendation="split", extra=""):
    scores = RFE_SCORES if typ == "rfe" else INIT_SCORES
    return f"""---
{id_field}: {item_id}
score: 8
pass: false
recommendation: {recommendation}
feasibility: feasible
needs_attention: false
scores:
  {scores}
auto_revised: false
{extra}---
# Review
"""


@pytest.fixture
def workdir(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    os.makedirs("tmp")
    for *_, reviews_dir, _ in TYPES:
        os.makedirs(reviews_dir)
    return tmp_path


def _setup(typ, item_id, id_field, reviews_dir, review, status):
    with open(f"{reviews_dir}/{item_id}-review.md", "w") as f:
        f.write(review)
    if status is not None:
        with open(f"{reviews_dir}/{item_id}-split-status.yaml", "w") as f:
            f.write(f"action: {status}\n")
    with open("tmp/pipeline-split-ids.txt", "w") as f:
        f.write(item_id + "\n")


def _main(monkeypatch, typ):
    monkeypatch.setattr(sys, "argv", ["split_collect.py", "--type", typ])
    split_collect.main()


@pytest.mark.parametrize("typ,item_id,id_field,reviews_dir,_", TYPES)
@pytest.mark.parametrize("status", ["no-split", None])
def test_rewrite_to_revise_keeps_the_first_review_split(
    workdir, monkeypatch, typ, item_id, id_field, reviews_dir, _, status
):
    _setup(typ, item_id, id_field, reviews_dir, _review(id_field, item_id, typ), status)
    _main(monkeypatch, typ)
    data, _body = read_frontmatter(f"{reviews_dir}/{item_id}-review.md")
    assert data["recommendation"] == "revise"
    assert data["before_recommendation"] == "split"


@pytest.mark.parametrize("typ,item_id,id_field,reviews_dir,_", TYPES)
def test_split_without_children_keeps_the_first_review_split(
    workdir, monkeypatch, typ, item_id, id_field, reviews_dir, _
):
    _setup(typ, item_id, id_field, reviews_dir, _review(id_field, item_id, typ), "split")

    def fake_run(cmd, **kw):  # collect_children.py finds no children (R8a)
        return subprocess.CompletedProcess(cmd, 0, stdout=f"{item_id}:\n", stderr="")

    monkeypatch.setattr(split_collect.subprocess, "run", fake_run)
    _main(monkeypatch, typ)
    data, _body = read_frontmatter(f"{reviews_dir}/{item_id}-review.md")
    assert data["recommendation"] == "revise"
    assert data["before_recommendation"] == "split"


def test_a_recorded_verdict_is_never_overwritten(workdir, monkeypatch):
    typ, item_id, id_field, reviews_dir, _ = TYPES[0]
    review = _review(id_field, item_id, typ, extra="before_recommendation: revise\n")
    _setup(typ, item_id, id_field, reviews_dir, review, "no-split")
    _main(monkeypatch, typ)
    data, _body = read_frontmatter(f"{reviews_dir}/{item_id}-review.md")
    assert data["before_recommendation"] == "revise"


def test_a_split_after_a_revision_is_not_the_first_review(workdir, monkeypatch):
    typ, item_id, id_field, reviews_dir, _ = TYPES[0]
    review = _review(id_field, item_id, typ).replace("auto_revised: false", "auto_revised: true")
    _setup(typ, item_id, id_field, reviews_dir, review, "no-split")
    _main(monkeypatch, typ)
    data, _body = read_frontmatter(f"{reviews_dir}/{item_id}-review.md")
    assert data["recommendation"] == "revise"
    assert "before_recommendation" not in data


def test_a_parent_that_is_no_longer_split_records_nothing(workdir, monkeypatch):
    # a correction re-split lists children whose own review may say something else
    typ, item_id, id_field, reviews_dir, _ = TYPES[0]
    _setup(typ, item_id, id_field, reviews_dir, _review(id_field, item_id, typ, "submit"), None)
    _main(monkeypatch, typ)
    data, _body = read_frontmatter(f"{reviews_dir}/{item_id}-review.md")
    assert "before_recommendation" not in data
