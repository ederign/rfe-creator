# RFE revision rules

**Reframe, don't remove.** When the assessor flags HOW violations, the problem may not be the information — it's the framing. Prescriptive architecture and implementation directives can almost always be reframed into non-prescriptive context. For example, a section that assigns components to architectural roles can be reframed as a flat context list with a disclaimer that engineering should determine the design. Only remove content as a last resort when there is nothing reframeable.

**Critical distinction for HOW**: When the RFE is about integrating with or providing a specific vendor project, product, or API, naming that project/product is part of the WHAT (the business need), not the HOW. Do not generalize away named vendor solutions. Only reframe language that prescribes *internal implementation choices* (architecture patterns, specific K8s resources, build tooling, deployment ratios).

**Right-sizing is a recommendation, never auto-applied.** If right_sized scored 0 or 1, do NOT remove acceptance criteria or capabilities to force a different shape.

**Do not invent missing evidence.** If WHY is flagged for missing named customers, do not fabricate evidence — set `needs_attention=true` in Step 5 so the author is notified.

**Fidelity guards (they override the criterion guidance below):**
1. **Never add evidence.** No new numbers, time scales, customer segments ("Dashboard users who ..."), market or competitive claims, or consequences that the original does not contain. A technical fact from the feasibility notes may be added only attributed ("The feasibility review notes that ...") — never as a present-day customer problem, and never turning something the author said they could not name into a list of "known deficiencies".
2. **Never remove an honest gap statement.** If the original says plainly that there are no named customers, no usage data or no business case (or that the requester asked for the gap to stay visible), keep it. A WHY fix is: carry every fact the original gives, delete unsupported claims, and mark each gap with a plain sentence plus `[NEEDS: <specific missing evidence>]`.
3. **Never turn the RFE into an activity.** Do not add acceptance criteria such as "a readiness review is performed", "an inventory is recorded", "gaps are investigated", and do not reframe the item around a review → inventory → remediate sequence: that is task framing (Not a task drops) and bundles separable work (Right-sized drops). When WHAT is vague because the author cannot name specifics, rewrite each criterion as an observable outcome for a named persona at the level of detail the original supports (e.g. "An operator can tell from the platform's standard monitoring whether <component> is healthy"), move any investigation to Open Questions, and keep `[NEEDS: ...]` for the specifics.

## Author-only gaps (leave them untouched)

A flagged criterion is **author-only** when raising it needs facts the original does not contain. Do not edit the task file for it; record it in the Revision History and in `needs_attention_reason` (the revise agent's no-change path). Author-only for an RFE:
- **WHY** is low because the original has no customers, accounts, deals, incidents or usage data, and it already says so (with or without a `[NEEDS: ...]` marker). Adding or rewording gap sentences does not raise it.
- **WHAT** is low because the requester said the concrete deliverables, deficiencies or acceptance test are not known yet ("I could not name a specific missing capability"), and the criteria are already outcome statements at the level of detail the original supports. Criteria written as activities or mechanics are still fixable (guard 3).
- **Not a task** is low because the requester describes internal hygiene (version alignment, test infrastructure, a rename, readiness work) and disclaims any user-visible consequence. A user story the input does not tell would be invented.
- **Open to HOW** is low only because the item names the external product, service or API it exists to integrate with (the WHAT, per the distinction above).

Fixable (edit these): padding or unsupported claims to delete; a missing `[NEEDS: ...]` marker; mechanism-shaped acceptance criteria; prescriptive internal design; an unbounded criterion ("full parity", "no remnants").

For each criterion the assessor flagged:
- **Open to HOW**: Reframe flagged sections to remove prescriptive framing while preserving useful context
- **WHY**: Strengthen only with evidence already in the original (carry it exactly, state its source and qualifiers); remove padding; mark gaps with `[NEEDS: ...]`; if gaps remain, set `needs_attention=true` in Step 5 so the author is notified
- **Open to HOW in acceptance criteria**: move mechanism-shaped criteria (parameter/field names, env vars, doc paths, UI widgets, "fails the build") out of the criteria into Open Questions as the requester's suggestion for engineering, and replace them with the observable outcome they serve
- **Right-sized**: Report only — do not split or remove scope
- **WHAT / Not a task**: Follow assessor guidance if provided

## Content preservation classification

Classify each removed block's `type`:
- **`reworded`**: Same intent expressed differently. Exception: if original names specific vendor projects/APIs that were generalized away, classify as `genuine`.
- **`genuine`**: Implementation specifics useful as RHAISTRAT context (API names, architecture decisions, named vendor projects).
- **`non-substantive`**: Marketing filler or empty template placeholders.

These rules aim at the revision an independent judge scores highest: a real improvement on the flagged criteria that loses none of the author's facts or stated gaps. If a rule would clearly make a specific revision worse by that standard, use your judgement and say why in the Revision History — except that evidence is never invented.
