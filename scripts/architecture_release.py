#!/usr/bin/env python3
"""Choose the opendatahub-io/architecture-context version a review reads.

``scripts/fetch-architecture-context.sh`` fetches the GitHub contents listing of
``architecture/`` and asks this helper which directory to check out. The rule, first
match wins:

1. ``override``: an explicit version (``RFE_CREATOR_ARCHITECTURE_VERSION``). It must
   name a directory in the listing; anything else is an error, so a typo fails before
   anything is cloned.
2. ``pointer:<name>``: a symlink upstream publishes under ``architecture/``
   (``early-access`` by default, ``RFE_CREATOR_ARCHITECTURE_POINTER``), resolved to its
   target. A pointer that is absent, unreadable or aims at something that is not a
   listed directory falls through to rule 3 with a warning on stderr.
3. ``latest``: the newest numbered ``rhoai-*`` directory, comparing every number as a
   number (``rhoai-3.10`` above ``rhoai-3.9``). The selector is a copy of
   strat-creator's ``scripts/architecture_release.py`` so the stations agree on what
   "latest" means; the stations share vocabulary, not code.

Usage:
    curl -sL .../contents/architecture/early-access | python3 scripts/architecture_release.py target
    curl -sL .../contents/architecture | python3 scripts/architecture_release.py select \\
        [--override VERSION] [--pointer NAME] [--pointer-target TARGET]

``target`` prints the symlink target of one contents-API entry (nothing for anything
else). ``select`` prints ``<version> <source>``, source being ``override``,
``pointer:<name>`` or ``latest``. Exit 1 on an unusable listing or an unknown override.
"""

import argparse
import json
import re
import sys

RELEASE = re.compile(r"rhoai-[0-9]+(?:\.[0-9]+)*(?:-[A-Za-z0-9._-]+)?")


def latest_release(names):
    candidates = [name for name in names if isinstance(name, str) and RELEASE.fullmatch(name)]
    if not candidates:
        raise ValueError("no numbered RHOAI release directories found")

    def key(name):
        # Keep the existing suffix convention; compare every number as a number.
        return tuple(
            (1, int(part)) if part.isdigit() else (0, part)
            for part in re.split(r"([0-9]+)", name)
            if part
        )

    return max(candidates, key=key)


def directory_names(entries):
    """The directory names of a GitHub contents listing (symlinks excluded)."""
    if not isinstance(entries, list):
        raise ValueError("expected a GitHub directory listing")
    return [
        entry.get("name")
        for entry in entries
        if isinstance(entry, dict)
        and entry.get("type") == "dir"
        and isinstance(entry.get("name"), str)
    ]


def symlink_target(entry):
    """The target of a contents-API symlink entry, or '' for anything else."""
    if isinstance(entry, dict) and entry.get("type") == "symlink":
        target = entry.get("target")
        if isinstance(target, str):
            return target.strip()
    return ""


def select_version(entries, override="", pointer="", pointer_target=""):
    """Return ``(version, source)`` for a contents listing of ``architecture/``."""
    names = directory_names(entries)
    if override:
        if override not in names:
            raise ValueError(
                f"RFE_CREATOR_ARCHITECTURE_VERSION={override!r} is not a directory under "
                "architecture/ in opendatahub-io/architecture-context"
            )
        return override, "override"
    if pointer:
        if pointer_target in names:
            return pointer_target, f"pointer:{pointer}"
        if pointer_target:
            reason = f"points at {pointer_target!r}, which is not a listed directory"
        else:
            reason = "is absent or not a symlink"
        print(
            f"WARN: architecture pointer {pointer!r} {reason}; "
            "falling back to the newest numbered release",
            file=sys.stderr,
        )
    return latest_release(names), "latest"


def _load_stdin():
    try:
        return json.load(sys.stdin)
    except json.JSONDecodeError as error:
        raise ValueError(f"unreadable GitHub response: {error}") from error


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("target", help="print the symlink target of one contents-API entry")
    select = sub.add_parser("select", help="print '<version> <source>' for a listing")
    select.add_argument("--override", default="")
    select.add_argument("--pointer", default="")
    select.add_argument("--pointer-target", default="")
    args = parser.parse_args(argv)

    if args.command == "target":
        try:
            entry = json.load(sys.stdin)
        except json.JSONDecodeError:
            entry = None
        print(symlink_target(entry))
        return 0

    version, source = select_version(
        _load_stdin(), args.override, args.pointer, args.pointer_target
    )
    print(f"{version} {source}")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except ValueError as error:
        raise SystemExit(f"Architecture release selection failed: {error}")
