#!/usr/bin/env python3
"""Tests for scripts/architecture_release.py and scripts/fetch-architecture-context.sh.

The fetch script used to take ``sorted(names)[-1]`` over the ``rhoai-*`` names, a string
sort that puts ``rhoai-3.10`` below ``rhoai-3.7``. It now follows an upstream pointer
(``early-access`` by default), falls back to the newest release compared numerically and
honours an explicit version override (issue #336). The shell tests run the real script
against a fake ``curl`` and ``git`` on PATH, so they never touch the network.
"""

import json
import os
import stat
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

import architecture_release  # noqa: E402
from architecture_release import (  # noqa: E402
    latest_release,
    select_version,
    symlink_target,
)

REPO_ROOT = os.path.join(os.path.dirname(__file__), "..")
SCRIPT = os.path.join(REPO_ROOT, "scripts", "fetch-architecture-context.sh")


def _dirs(*names):
    return [{"name": n, "type": "dir"} for n in names]


def _links(*names):
    return [{"name": n, "type": "symlink"} for n in names]


# A trimmed copy of the upstream listing: legacy 2.x names, EA and GA directories, the
# pointer symlinks and the non-release directories.
LISTING = (
    _links("current-ga", "early-access", "future-ga", "latest-released", "newest")
    + _dirs("odh", "rhoai-2.6", "rhoai-2.25", "rhoai-3.6-ea.2", "rhoai-3.6", "rhoai-3.7-ea.1")
    + _dirs("rhoai.next")
)


class TestLatestRelease:
    def test_two_digit_minor_beats_one_digit(self):
        assert latest_release(["rhoai-2.5", "rhoai-3.9", "rhoai-3.10"]) == "rhoai-3.10"

    def test_suffix_convention_matches_strat_creator(self):
        # The suffix ranks above its bare release, as the string sort did and as
        # strat-creator's selector does: the stations agree on "latest".
        names = ["rhoai-2.5", "rhoai-3.9", "rhoai-3.10", "rhoai-3.10-ea.1"]
        assert latest_release(names) == "rhoai-3.10-ea.1"

    def test_pre_release_of_a_newer_minor_wins(self):
        assert latest_release(["rhoai-3.9", "rhoai-3.10-ea.1"]) == "rhoai-3.10-ea.1"

    def test_ea_numbers_compare_numerically(self):
        assert latest_release(["rhoai-3.4-ea.2", "rhoai-3.4-ea.10"]) == "rhoai-3.4-ea.10"

    def test_legacy_2x_names(self):
        assert latest_release(["rhoai-2.6", "rhoai-2.25", "rhoai-2.9"]) == "rhoai-2.25"

    def test_non_release_names_ignored(self):
        names = ["odh", "rhoai.next", "rhoai-3.6", "early-access", None]
        assert latest_release(names) == "rhoai-3.6"

    def test_no_release_is_an_error(self):
        with pytest.raises(ValueError):
            latest_release(["odh", "rhoai.next"])


class TestSymlinkTarget:
    def test_symlink(self):
        entry = {"name": "early-access", "type": "symlink", "target": "rhoai-3.7-ea.1"}
        assert symlink_target(entry) == "rhoai-3.7-ea.1"

    @pytest.mark.parametrize(
        "entry",
        [
            {"name": "rhoai-3.6", "type": "dir"},
            {"message": "Not Found", "status": "404"},
            [{"name": "x", "type": "file"}],
            None,
        ],
    )
    def test_anything_else_is_empty(self, entry):
        assert symlink_target(entry) == ""


class TestSelectVersion:
    def test_pointer_wins_over_numeric(self):
        got = select_version(LISTING, pointer="current-ga", pointer_target="rhoai-3.6")
        assert got == ("rhoai-3.6", "pointer:current-ga")

    def test_override_wins_over_pointer_and_listing(self):
        got = select_version(
            LISTING, override="rhoai-2.25", pointer="early-access", pointer_target="rhoai-3.6"
        )
        assert got == ("rhoai-2.25", "override")

    def test_unknown_override_fails(self):
        with pytest.raises(ValueError, match="rhoai-9.99"):
            select_version(LISTING, override="rhoai-9.99")

    def test_override_cannot_name_a_symlink(self):
        with pytest.raises(ValueError):
            select_version(LISTING, override="early-access")

    def test_no_pointer_uses_numeric_latest(self):
        assert select_version(LISTING) == ("rhoai-3.7-ea.1", "latest")

    def test_absent_pointer_falls_back_with_warning(self, capsys):
        assert select_version(LISTING, pointer="early-access") == ("rhoai-3.7-ea.1", "latest")
        assert "early-access" in capsys.readouterr().err

    def test_pointer_to_unlisted_target_falls_back(self, capsys):
        got = select_version(LISTING, pointer="early-access", pointer_target="../etc")
        assert got == ("rhoai-3.7-ea.1", "latest")
        assert "../etc" in capsys.readouterr().err

    def test_symlinks_never_count_as_releases(self):
        listing = _dirs("rhoai-3.6") + _links("rhoai-3.10")
        assert select_version(listing) == ("rhoai-3.6", "latest")

    def test_non_list_response_is_an_error(self):
        with pytest.raises(ValueError):
            select_version({"message": "API rate limit exceeded"})


class TestCli:
    def _run(self, args, stdin):
        return subprocess.run(
            [sys.executable, architecture_release.__file__, *args],
            input=stdin,
            capture_output=True,
            text=True,
        )

    def test_select_prints_version_and_source(self):
        result = self._run(["select", "--override", "rhoai-3.6"], json.dumps(LISTING))
        assert result.returncode == 0
        assert result.stdout == "rhoai-3.6 override\n"

    def test_select_unreadable_listing_exits_nonzero(self):
        result = self._run(["select"], "")
        assert result.returncode != 0
        assert result.stdout == ""

    def test_target_tolerates_an_empty_response(self):
        result = self._run(["target"], "")
        assert result.returncode == 0
        assert result.stdout == "\n"


# ─── The shell script against a fake curl and git ────────────────────────────

FAKE_CURL = """#!/bin/bash
# Serve $FAKE_API_DIR/<last path segment>.json for the contents API; exit 22 (curl -f) if absent.
for url; do :; done
name="${url##*/}"
file="$FAKE_API_DIR/$name.json"
if [ -f "$file" ]; then cat "$file"; else exit 22; fi
"""

FAKE_GIT = """#!/bin/bash
echo "$*" >> "$FAKE_GIT_LOG"
if [ "$1" = "clone" ]; then for d; do :; done; mkdir -p "$d"; fi
exit 0
"""


@pytest.fixture
def fake_env(tmp_path):
    """A working dir, a fake curl/git on PATH and the upstream listing served."""
    bin_dir = tmp_path / "bin"
    api_dir = tmp_path / "api"
    work = tmp_path / "work"
    for d in (bin_dir, api_dir, work):
        d.mkdir()
    for name, body in (("curl", FAKE_CURL), ("git", FAKE_GIT)):
        path = bin_dir / name
        path.write_text(body)
        path.chmod(path.stat().st_mode | stat.S_IXUSR)
    (api_dir / "architecture.json").write_text(json.dumps(LISTING))
    (api_dir / "early-access.json").write_text(
        json.dumps({"name": "early-access", "type": "symlink", "target": "rhoai-3.6-ea.2"})
    )
    env = {
        k: v
        for k, v in os.environ.items()
        if k
        not in (
            "RFE_SKIP_BOOTSTRAP",
            "RFE_CREATOR_ARCHITECTURE_VERSION",
            "RFE_CREATOR_ARCHITECTURE_POINTER",
        )
    }
    env["PATH"] = f"{bin_dir}{os.pathsep}{env.get('PATH', '')}"
    env["FAKE_API_DIR"] = str(api_dir)
    env["FAKE_GIT_LOG"] = str(tmp_path / "git.log")

    class Env:
        def run(self, **extra):
            return subprocess.run(
                ["bash", os.path.abspath(SCRIPT)],
                cwd=work,
                env={**env, **extra},
                capture_output=True,
                text=True,
            )

        def git_calls(self):
            log = tmp_path / "git.log"
            return log.read_text().splitlines() if log.exists() else []

        def latest_version(self):
            return (work / ".context" / "architecture-context" / "LATEST_VERSION").read_text()

    e = Env()
    e.api_dir = api_dir
    return e


class TestFetchScript:
    def test_default_follows_the_early_access_pointer(self, fake_env):
        result = fake_env.run()
        assert result.returncode == 0, result.stderr
        assert fake_env.latest_version() == "rhoai-3.6-ea.2\n"
        assert "source pointer:early-access" in result.stdout
        assert "architecture/rhoai-3.6-ea.2" in fake_env.git_calls()[-1]

    def test_override_wins(self, fake_env):
        result = fake_env.run(RFE_CREATOR_ARCHITECTURE_VERSION="rhoai-2.25")
        assert result.returncode == 0, result.stderr
        assert fake_env.latest_version() == "rhoai-2.25\n"
        assert result.stdout.rstrip().endswith("(version rhoai-2.25, source override)")

    def test_unknown_override_fails_before_cloning(self, fake_env):
        result = fake_env.run(RFE_CREATOR_ARCHITECTURE_VERSION="rhoai-9.99")
        assert result.returncode == 1
        assert "rhoai-9.99" in result.stderr
        assert fake_env.git_calls() == []

    def test_missing_pointer_falls_back_to_numeric_latest(self, fake_env):
        (fake_env.api_dir / "early-access.json").unlink()
        result = fake_env.run()
        assert result.returncode == 0, result.stderr
        assert fake_env.latest_version() == "rhoai-3.7-ea.1\n"
        assert "source latest" in result.stdout

    def test_empty_pointer_uses_numeric_latest(self, fake_env):
        result = fake_env.run(RFE_CREATOR_ARCHITECTURE_POINTER="")
        assert result.returncode == 0, result.stderr
        assert fake_env.latest_version() == "rhoai-3.7-ea.1\n"
        assert "WARN" not in result.stderr

    def test_configured_pointer(self, fake_env):
        (fake_env.api_dir / "current-ga.json").write_text(
            json.dumps({"name": "current-ga", "type": "symlink", "target": "rhoai-3.6"})
        )
        result = fake_env.run(RFE_CREATOR_ARCHITECTURE_POINTER="current-ga")
        assert result.returncode == 0, result.stderr
        assert fake_env.latest_version() == "rhoai-3.6\n"

    def test_invalid_pointer_name_rejected(self, fake_env):
        result = fake_env.run(RFE_CREATOR_ARCHITECTURE_POINTER="../x")
        assert result.returncode == 1
        assert fake_env.git_calls() == []

    def test_listing_failure_exits_before_cloning(self, fake_env):
        (fake_env.api_dir / "architecture.json").unlink()
        result = fake_env.run()
        assert result.returncode == 1
        assert "Could not detect architecture version" in result.stdout
        assert fake_env.git_calls() == []

    def test_skip_bootstrap_unchanged(self, fake_env):
        result = fake_env.run(RFE_SKIP_BOOTSTRAP="1", RFE_CREATOR_ARCHITECTURE_VERSION="nope")
        assert result.returncode == 0
        assert "RFE_SKIP_BOOTSTRAP set" in result.stdout
        assert fake_env.git_calls() == []
