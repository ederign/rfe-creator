#!/usr/bin/env python3
"""Flag implementation mechanics in an RFE's acceptance criteria, success criteria and In Scope.

Usage:
    python3 .claude/skills/rfe-create/scripts/how_check.py --item <task file>
    python3 .claude/skills/rfe-create/scripts/how_check.py --self-check

Reviewers score "Open to HOW" down when the criteria an engineer must satisfy name the
mechanism instead of the outcome: UI widgets (a dropdown, a button, a highlighted cell),
Kubernetes internals (a "<Kind> CR", envFrom, webhooks), wire details (SSE, session_id, CSV/JSON
payloads, headers), build or release mechanics (a CI job that fails the build, a pinned
version, libraries baked into an image) and code identifiers (`snake_case`, ENV_VARS,
file paths, --flags).

It scans ONLY the sections whose heading contains "Acceptance Criteria", "Success
Criteria" or "In Scope" (Open Questions, Problem Statement and Out of Scope are not
scanned: a requester's suggestion belongs in Open Questions). Each finding is a prompt for
judgement, not a verdict:
  - the term names the product, project, API or standard the RFE integrates with or
    provides (MLflow, the OpenAI Responses API, KServe, OpenTelemetry): it is the WHAT -
    keep it;
  - otherwise rewrite the line as the observable outcome for a named persona and move the
    mechanism, once, to Open Questions as "Requester's suggestion for engineering to
    confirm: ...".

Exit 0: no findings. Exit 1: findings listed. Exit 2: bad arguments.
"""

import argparse
import re
import sys

SECTION_RE = re.compile(r"acceptance criteria|success criteria|in scope", re.IGNORECASE)

# (label, compiled regex). Case-insensitive except where a capitalised Kind matters.
_I = re.IGNORECASE
TERMS = [
    (
        "UI widget",
        re.compile(
            r"\b(?:drop-?downs?|buttons?|check-?box(?:es)?|radio buttons?|"
            r"toggles?|modals?|wizards?|two-column|side-by-side columns|"
            r"menu items?|clicks?|highlighted|tick(?:s|ing)? two)\b",
            _I,
        ),
    ),
    (
        "Kubernetes internals",
        re.compile(
            r"\b(?:envFrom|secretRef|configMapRef|sidecars?|"
            r"webhooks?|StatefulSets?|pod specs?|label selectors?|"
            r"finalizers?)\b",
            _I,
        ),
    ),
    ("Kubernetes internals", re.compile(r"\b[A-Z][A-Za-z]+ CRs?\b")),
    (
        "wire / protocol detail",
        re.compile(
            r"\b(?:SSE|server-sent events?|websockets?|gRPC|"
            r"session_id|headers?|payloads?|CSV|JSON)\b",
            _I,
        ),
    ),
    (
        "build / release mechanic",
        re.compile(
            r"\b(?:CI jobs?|CI gates?|release gates?|"
            r"fails? the build|build fails?|blocks? the release|"
            r"pin(?:s|ned|ning)?|baked? into|"
            r"bundled? (?:in|into) the [a-z ]*image|"
            r"package indexes?)\b",
            _I,
        ),
    ),
    ("code identifier", re.compile(r"`[^`\n]{2,}`")),
    ("code identifier", re.compile(r"\b[a-z]+(?:_[a-z0-9]+)+\b")),
    ("environment variable", re.compile(r"\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\b")),
    ("file path", re.compile(r"(?<![\w:])/(?:[\w.-]+/)+[\w.-]*")),
    ("CLI flag", re.compile(r"(?<![\w-])--[a-z][\w-]+")),
]


def strip_frontmatter(text):
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end != -1:
            return text[end + 4 :]
    return text


def scanned_lines(body):
    """Yield (section_title, line) for lines inside scanned sections."""
    current = None
    level = 0
    for line in body.splitlines():
        m = re.match(r"^(#+)\s+(.*)$", line)
        if m:
            lvl, title = len(m.group(1)), m.group(2).strip()
            if SECTION_RE.search(title):
                current, level = title, lvl
            elif current is not None and lvl <= level:
                current = None
            continue
        if current is not None and line.strip():
            yield current, line.strip()


def check(item_text):
    findings = []
    for section, line in scanned_lines(strip_frontmatter(item_text)):
        hits = [(label, m.group(0)) for label, rx in TERMS for m in rx.finditer(line)]
        seen = set()
        for label, term in hits:
            key = (label, term.lower())
            if key in seen:
                continue
            seen.add(key)
            findings.append((section, label, term, line[:170]))
    return findings


def self_check():
    bad = (
        "---\nid: X\n---\n## Acceptance Criteria\n"
        "- [ ] The UI shows a dropdown listing secrets in two browser tabs.\n"
        "- [ ] Responses stream over SSE and resume by `session_id`.\n"
        "- [ ] A CI job fails the build when the kfp pin drifts.\n"
        "- [ ] The Notebook CR gets envFrom entries; MY_TOKEN is set.\n"
        "## Open Questions\n- Requester's suggestion: a dropdown and SSE.\n"
    )
    labels = {f[1] for f in check(bad)}
    for want in (
        "UI widget",
        "wire / protocol detail",
        "build / release mechanic",
        "Kubernetes internals",
        "code identifier",
        "environment variable",
    ):
        assert want in labels, (want, labels)
    assert all(f[0] == "Acceptance Criteria" for f in check(bad)), check(bad)
    good = (
        "---\nid: X\n---\n## Acceptance Criteria\n"
        "- [ ] A data scientist can see every MLflow run linked to its registered model.\n"
        "- [ ] An operator can tell from standard monitoring whether the service is healthy.\n"
        "## Scope\n### In Scope\n- Tracing for the OpenAI Responses API.\n"
        "### Out of Scope\n- A dropdown redesign.\n"
        "## Open Questions\n- Requester's suggestion for engineering to confirm: SSE.\n"
    )
    assert check(good) == [], check(good)
    print("self-check ok")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--item")
    ap.add_argument("--self-check", action="store_true")
    a = ap.parse_args(argv)
    if a.self_check:
        return self_check()
    if not a.item:
        print("ERROR: pass --item <task file>")
        return 2
    try:
        text = open(a.item, encoding="utf-8").read()
    except OSError as e:
        print(f"ERROR: {e}")
        return 2
    findings = check(text)
    if not findings:
        print("HOW CHECK: clean")
        return 0
    print(
        f"HOW CHECK: {len(findings)} possible mechanism term(s) in criteria/In Scope. For each: "
        "keep it if it names the product, project, API or standard the RFE integrates with or "
        "provides; otherwise restate the line as the observable outcome for a named persona and "
        "move the mechanism once to Open Questions as \"Requester's suggestion for engineering "
        'to confirm: ...". Never drop a requirement the input states - only its mechanism.'
    )
    for section, label, term, line in findings:
        print(f"HOW [{section}] {label}: '{term}' in: {line}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
