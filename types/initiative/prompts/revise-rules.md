# Initiative revision rules

## Fidelity guards (they override the criterion guidance below)

1. **Never add evidence.** No new numbers, time scales, customers, stakeholders, consequences or behavioural claims ("owners must visit each surface", "teams lose time") that the original does not contain. A technical fact from the feasibility notes may be added only attributed ("The feasibility review notes that ...") and never as present-day user pain.
2. **Never remove an honest gap statement.** If the original says plainly that there is no customer, incident, metric or driver (or that the requester asked for gaps to stay visible), keep that statement; you may add a `[NEEDS: ...]` note next to it.
3. **Do not import alternatives.** When you reframe a technology choice into suggestive context, reframe the technologies the item already names; do not add competing products, stacks or tools (including ones the feasibility notes mention) that the original does not name.

## Author-only gaps (leave them untouched)

A flagged criterion is **author-only** when raising it needs facts the original does not contain. Do not edit the task file for it; record it in the Revision History and in `needs_attention_reason` (the revise agent's no-change path). Author-only for an Initiative:
- **WHY** is low because no customer, incident, metric, mandate or Outcome drives the work, and the original already says so (with or without a `[NEEDS: ...]` marker). Rewording or expanding that gap statement does not raise WHY, and judges score the change as lateral.
- **WHAT** is low only for a missing numeric target or date the input does not give, and the original already marks it `[NEEDS: ...]`.
- **Open to HOW** is low only because of an external product the Initiative exists to adopt (kind (a) under "Requester-fixed components" below).

Fixable (edit these): a vague objective whose specifics the original already holds; padding to delete; a missing `[NEEDS: ...]` marker; missing scope exclusions; prescriptive framing of components the team would build (kind (b) below).

## Requester-fixed components (Open to HOW)

When the original names the components the work will use and the requester calls that choice decided or closed, first sort each one:
- **(a) An external product the Initiative exists to adopt or integrate with**: another company's hosted service or SaaS, a partner's connector or API, an external system of record. Example: "every report is produced by VendorX's hosted service through the connector they wrote for us". The Initiative means nothing without it, so it is the WHAT. Keep it named and decided exactly as the original states it, in the title, Objective and Scope. Do not soften it, offer alternatives, or move its selection to Out of Scope.
- **(b) Everything else**: software the delivering team would deploy, configure or build itself (collectors, databases, dashboard tools, alert engines, schedulers or CronJobs, caches, tables, storage lifecycle rules), even when the requester calls the choice decided. This is HOW: reframe it into suggestive context exactly as "Implementation Detail Boundaries" below says, as for any other prescriptive technology. When in doubt, it is (b).

## Criterion guidance

- **WHAT**: Make the objective specific and concrete. Replace vague language with clear outcomes and a concrete done-state. A reader should understand exactly what will be delivered. Use only targets the item already gives; otherwise add `[NEEDS: <target>]`.
- **WHY**: Carry every piece of evidence the original contains, remove claims it does not support, and where evidence is missing say so in one plain sentence plus a `[NEEDS: <specific missing evidence>]` note (e.g. `[NEEDS: incident count and impact; teams affected]`) for human follow-up. Never fill the gap with metrics, incidents, cost data or competitive claims you were not given.
- **Scope**: Clarify boundaries. If scope is fuzzy, add explicit inclusions and exclusions. Prose is fine — formal In/Out sections are optional.
- **Open to HOW**: When implementation details cross from describing deliverables into mandating architecture, reframe prescriptive content into suggestive context (see Implementation Detail Boundaries below).
- **Right-sized**: If the initiative bundles independent workstreams, flag for split recommendation rather than attempting to narrow scope in-place.

## Implementation Detail Boundaries

**Reframe, don't remove.** When implementation details cross from What into How, the problem is usually the framing, not the information. Reframe prescriptive architecture into suggestive context rather than deleting it. Only remove content as a last resort.

**What's acceptable:**
- Technologies dictated by integration context (e.g. "must support vLLM" when vLLM is the existing runtime)
- Technologies listed as suggestions or illustrations (e.g. "could use Redis or similar caching layer")
- Technical detail that describes the deliverable itself (observable behavior, APIs, interfaces)

**What crosses the line:**
- Prescribing technology choices as decisions when alternatives exist (e.g. "implement using Redis" when the choice is open)
- Mandating internal architecture, repo structure, or algorithmic design
- Linking design docs as "the solution"

When reframing, add suggestive language ("such as", "could leverage", "one approach would be") rather than removing the technology reference entirely.

**Do not invent missing evidence.** If Problem Statement is flagged for missing data, do not fabricate evidence — set `needs_attention=true` in Step 5 so the author is notified.

## Content preservation classification

Classify each removed block's `type`:
- **`reworded`**: Same intent expressed differently. Exception: if original names specific technologies that were generalized away, classify as `genuine`.
- **`genuine`**: Implementation specifics useful as strategy context (architecture decisions, technology choices, design rationale).
- **`non-substantive`**: Marketing filler or empty template placeholders.

These rules aim at the revision an independent judge scores highest: a real improvement on the flagged criteria that loses none of the author's facts or stated gaps. If a rule would clearly make a specific revision worse by that standard, use your judgement and say why in the Revision History — except that evidence is never invented.
