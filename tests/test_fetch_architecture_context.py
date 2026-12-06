#!/usr/bin/env python3
"""Tests for scripts/fetch-architecture-context.sh.

The checkout is kept in a cache outside the working directory and only its selected
sparse paths are copied into .context/architecture-context, without Git metadata:
fullsend >= 0.58.0 rejects a target checkout containing a nested .git directory before
upload (issue #334).
"""

import os
import stat
import subprocess

import pytest

REPO_ROOT = os.path.join(os.path.dirname(__file__), "..")
SCRIPT = os.path.join(REPO_ROOT, "scripts", "fetch-architecture-context.sh")
LATEST = "rhoai-3.4"


def _write(path, content):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(content)


@pytest.fixture
def cache(tmp_path):
    """A cached architecture-context tree with two versions and one overlay."""
    root = tmp_path / "cache"
    source = root / "architecture-context"
    _write(str(source / "architecture" / LATEST / "PLATFORM.md"), "# platform\n")
    _write(str(source / "architecture" / "rhoai-3.3" / "PLATFORM.md"), "# old\n")
    _write(str(source / "overlays" / "active.yaml"), "status: active\n")
    return root


@pytest.fixture
def wd(tmp_path):
    where = tmp_path / "wd"
    where.mkdir()
    return where


@pytest.fixture
def curl_shim(tmp_path):
    """A curl that serves the GitHub contents listing without the network."""
    fakebin = tmp_path / "fakebin"
    fakebin.mkdir()
    curl = fakebin / "curl"
    listing = '[{"name":"rhoai-3.3"},{"name":"%s"}]' % LATEST
    curl.write_text("#!/bin/sh\nprintf '%s' '" + listing + "'\n")
    curl.chmod(curl.stat().st_mode | stat.S_IEXEC)
    return fakebin


def _run(wd, cache_root, fakebin=None, **extra):
    env = {k: v for k, v in os.environ.items() if k != "RFE_SKIP_BOOTSTRAP"}
    env["RFEC_CONTEXT_CACHE"] = str(cache_root)
    if fakebin is not None:
        env["PATH"] = f"{fakebin}{os.pathsep}{env['PATH']}"
    env.update(extra)
    return subprocess.run(["bash", SCRIPT], capture_output=True, text=True, env=env, cwd=str(wd))


def test_copies_sparse_paths_without_git_metadata(wd, cache, curl_shim):
    result = _run(wd, cache, curl_shim)
    assert result.returncode == 0, result.stderr
    ctx = wd / ".context" / "architecture-context"
    assert (ctx / "architecture" / LATEST / "PLATFORM.md").is_file()
    assert (ctx / "overlays" / "active.yaml").is_file()
    assert (ctx / "LATEST_VERSION").read_text().strip() == LATEST
    # Only the detected version is vendored, and no nested checkout is left behind.
    assert not (ctx / "architecture" / "rhoai-3.3").exists()
    assert not (ctx / ".git").exists()
    assert list(ctx.rglob(".git")) == []


def test_replaces_a_stale_vendored_copy(wd, cache, curl_shim):
    stale = wd / ".context" / "architecture-context"
    _write(str(stale / "architecture" / "rhoai-3.3" / "old.md"), "old\n")
    os.makedirs(stale / ".git")

    result = _run(wd, cache, curl_shim)

    assert result.returncode == 0, result.stderr
    assert not (stale / ".git").exists()
    assert not (stale / "architecture" / "rhoai-3.3").exists()
    assert (stale / "architecture" / LATEST / "PLATFORM.md").is_file()


def test_a_source_without_the_detected_version_fails(wd, tmp_path, curl_shim):
    cache = tmp_path / "cache"
    _write(str(cache / "architecture-context" / "architecture" / "rhoai-3.3" / "P.md"), "x\n")

    result = _run(wd, cache, curl_shim)

    assert result.returncode == 1
    assert f"Architecture {LATEST} not found" in result.stderr
    assert (
        not (wd / ".context" / "architecture-context").exists()
        or not (wd / ".context" / "architecture-context" / "LATEST_VERSION").exists()
    )


def test_skip_bootstrap_short_circuits(wd, tmp_path):
    cache = tmp_path / "cache"
    result = _run(wd, cache, RFE_SKIP_BOOTSTRAP="1")
    assert result.returncode == 0, result.stderr
    assert "skipping dependency bootstrapping" in result.stdout
    assert not (wd / ".context").exists()
