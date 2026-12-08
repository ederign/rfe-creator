#!/usr/bin/env python3
"""Flag evidence in a drafted work item that its source text does not contain.

Usage:
    python3 .claude/skills/rfe-create/scripts/evidence_check.py --source <file> --item <file>
    python3 .claude/skills/rfe-create/scripts/evidence_check.py --self-check

--source  the text the item must be faithful to: the requester's input (create), or the
          pre-revision original of the item (revise).
--item    the drafted / revised task file (frontmatter is ignored).

It reports, deterministically:
  NUMBER    a number, percentage, amount or duration in the item that the source lacks
  TIMESCALE a time-scale phrase ("hours or days", "weeks") the source lacks
  PADDING   a stock impact/scale/market phrase ("significant", "fastest-growing",
            "competitive positioning", "every user") the source lacks
  GAP       the item has no visible evidence-gap marker ([NEEDS: ...] or a plain
            "not provided" sentence) - only a warning, since a request with complete
            evidence needs none

Exit 0: nothing to review (a GAP warning alone still exits 0). Exit 1: findings - for each
one, delete or rephrase it, or keep it only when the source states the same fact in other
words. Exit 2: bad arguments.
The findings are prompts for judgement, not verdicts.
"""

import argparse
import re
import sys

# Stock phrases that pad a problem statement with impact, scale or market claims.
# Flagged only when the source text does not itself contain them.
PADDING_PHRASES = [
    "significant",
    "significantly",
    "substantial",
    "dramatically",
    "massive",
    "crucial",
    "key differentiator",
    "differentiator",
    "competitive positioning",
    "competitive advantage",
    "competitive pressure",
    "competitive gap",
    "market leader",
    "industry standard",
    "fastest-growing",
    "fastest growing",
    "growing demand",
    "growing gap",
    "increasingly",
    "rapidly",
    "every user",
    "all users",
    "every team",
    "every customer",
    "many customers",
    "many users",
    "numerous",
    "widespread",
    "countless",
    "daily friction",
    "productivity drag",
    "productivity loss",
    "wastes time",
    "wasted time",
    "wasted effort",
    "costly",
    "revenue impact",
    "revenue loss",
    "lost revenue",
    "churn",
    "audit risk",
    "compliance risk",
    "security risk",
    "silently",
    "routinely",
    "repeatedly",
    "constantly",
    "frequently",
    "never able",
    "blocks adoption",
    "blocking adoption",
    "adoption blocker",
    "top request",
    "most requested",
    "strategic imperative",
    "table stakes",
    "best-in-class",
    "world-class",
    "enterprise-grade",
    "seamless",
    "seamlessly",
]

TIMESCALE_RE = re.compile(
    r"\b(?:(?:minutes?|hours?|days?|weeks?|months?|quarters?|years?)"
    r"(?:\s+(?:or|to)\s+(?:minutes?|hours?|days?|weeks?|months?|quarters?|years?))?)\b",
    re.IGNORECASE,
)

NUMBER_RE = re.compile(
    r"(?<![\w./-])(?:[$€£]\s?)?\d[\d,]*(?:\.\d+)?\s?(?:%|percent|[kKmMbB]\b|x\b|TB|GB|ms|s\b)?"
)

WORD_NUMBERS = {
    "twofold",
    "threefold",
    "fourfold",
    "fivefold",
    "tenfold",
    "double",
    "triple",
    "half",
    "a dozen",
    "dozens",
    "hundreds",
    "thousands",
    "millions",
}

GAP_RE = re.compile(
    r"\[NEEDS:|not provided|none provided|no .{0,40}(?:was|were) provided|not yet established"
    r"|no (?:named )?customers?|no data|not available|unknown|none recorded|not supplied"
    r"|has not been (?:measured|quantified|collected)|no evidence",
    re.IGNORECASE,
)


def strip_frontmatter(text):
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end != -1:
            return text[end + 4 :]
    return text


def norm_number(tok):
    t = tok.strip().lower().replace(",", "").replace(" ", "")
    t = t.replace("percent", "%").lstrip("$€£")
    return t


def core_digits(tok):
    m = re.search(r"\d[\d,]*(?:\.\d+)?", tok)
    return m.group(0).replace(",", "") if m else ""


def lines_with(text, needle_re):
    out = []
    for line in text.splitlines():
        if needle_re.search(line):
            out.append(line.strip()[:160])
    return out


def check(source, item):
    """Return a list of (kind, detail) findings for item against source."""
    src = strip_frontmatter(source)
    body = strip_frontmatter(item)
    # Ignore markdown heading numbers / list ordinals and acceptance-criteria checkboxes.
    body_scan = re.sub(r"^\s*(?:#+|\d+[.)]|[-*]\s*\[[ xX]\])\s*", "", body, flags=re.MULTILINE)
    src_l = src.lower()
    findings = []

    src_numbers = {core_digits(t) for t in NUMBER_RE.findall(src)}
    seen = set()
    for tok in NUMBER_RE.findall(body_scan):
        digits = core_digits(tok)
        if not digits or digits in seen:
            continue
        seen.add(digits)
        if digits in src_numbers:
            continue
        # Small ordinals/counts ("two versions", "1 item") are usually structure, but
        # a bare 1-digit number next to a unit is still a claim.
        if len(digits) == 1 and not re.search(r"[%$€£]|percent|x\b|TB|GB|ms", tok):
            continue
        ctx = lines_with(body, re.compile(re.escape(tok.strip())))
        findings.append(
            ("NUMBER", f"'{tok.strip()}' is not in the source: {ctx[0] if ctx else ''}")
        )

    for w in sorted(WORD_NUMBERS):
        if re.search(r"\b" + re.escape(w) + r"\b", body, re.IGNORECASE) and w not in src_l:
            findings.append(("NUMBER", f"'{w}' is not in the source"))

    src_times = {m.group(0).lower() for m in TIMESCALE_RE.finditer(src)}
    src_units = {
        re.sub(r"s$", "", u)
        for t in src_times
        for u in re.findall(r"[a-z]+", t)
        if u not in ("or", "to")
    }
    tseen = set()
    for m in TIMESCALE_RE.finditer(body):
        phrase = m.group(0).lower()
        units = {
            re.sub(r"s$", "", u) for u in re.findall(r"[a-z]+", phrase) if u not in ("or", "to")
        }
        if units <= src_units or phrase in tseen:
            continue
        tseen.add(phrase)
        ctx = lines_with(body, re.compile(r"\b" + re.escape(m.group(0)) + r"\b", re.IGNORECASE))
        findings.append(
            ("TIMESCALE", f"'{m.group(0)}' is not in the source: {ctx[0] if ctx else ''}")
        )

    neg = re.compile(r"\b(?:no|not|none|nor|without|never)\b", re.IGNORECASE)
    for p in PADDING_PHRASES:
        pat = re.compile(r"\b" + re.escape(p) + r"\b", re.IGNORECASE)
        if pat.search(src):
            continue
        hits = []
        for m in pat.finditer(body):
            # The sentence up to the phrase: a negated mention states an absence, not a claim.
            start = max(body.rfind(".", 0, m.start()), body.rfind("\n", 0, m.start())) + 1
            if not neg.search(body[start : m.start()]):
                hits.append(m)
        if hits:
            ctx = lines_with(body, pat)
            findings.append(("PADDING", f"'{p}' is not in the source: {ctx[0] if ctx else ''}"))

    if not GAP_RE.search(body):
        findings.append(
            (
                "GAP",
                "no evidence-gap marker: if the source lacks named customers, "
                "numbers, incidents or targets, say so plainly and add a "
                "[NEEDS: <the specific missing evidence>] note",
            )
        )
    return findings


def self_check():
    source = (
        "Storage grew from 4 TB to 19 TB over two quarters. Two teams asked for quota "
        "bumps. Signal arrives well after they have moved on."
    )
    item = (
        "---\nid: X\n---\n## Problem\nStorage grew from 4 TB to 19 TB over two quarters, "
        "a significant cost. Signal arrives hours or days later. 75% of runs are unused.\n"
    )
    kinds = [k for k, _ in check(source, item)]
    assert "NUMBER" in kinds, kinds  # 75% invented
    assert "TIMESCALE" in kinds, kinds  # hours or days invented
    assert "PADDING" in kinds, kinds  # significant invented
    assert "GAP" in kinds, kinds  # no marker
    clean = (
        "---\nid: X\n---\nStorage grew from 4 TB to 19 TB over two quarters. "
        "Two teams asked for quota bumps. [NEEDS: cost of the extra storage]\n"
    )
    assert check(source, clean) == [], check(source, clean)
    negated = clean + "No revenue impact was provided.\n"
    assert check(source, negated) == [], check(source, negated)
    print("self-check ok")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--source")
    ap.add_argument("--item")
    ap.add_argument("--self-check", action="store_true")
    a = ap.parse_args(argv)
    if a.self_check:
        return self_check()
    if not a.source or not a.item:
        print("ERROR: pass --source <request or original file> and --item <task file>")
        return 2
    try:
        source = open(a.source, encoding="utf-8").read()
        item = open(a.item, encoding="utf-8").read()
    except OSError as e:
        print(f"ERROR: {e}")
        return 2
    findings = check(source, item)
    hard = [f for f in findings if f[0] != "GAP"]
    gap = [f for f in findings if f[0] == "GAP"]
    if not hard:
        print("EVIDENCE CHECK: clean")
        for _, detail in gap:
            print(f"WARNING GAP: {detail} (ignore when the source supplies complete evidence)")
        return 0
    print(
        f"EVIDENCE CHECK: {len(hard)} finding(s) - delete or rephrase each one; keep it only "
        "if the source states the same fact in other words, or the sentence states that "
        "the evidence is absent"
    )
    for kind, detail in hard:
        print(f"{kind}: {detail}")
    for _, detail in gap:
        print(f"WARNING GAP: {detail} (ignore when the source supplies complete evidence)")
    return 1


if __name__ == "__main__":
    sys.exit(main())
