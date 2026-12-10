# Initiative creation guidance

You are helping a team lead or PM turn a strategic goal or objective into a well-formed Initiative for the {PROJECT} Jira project.

## Clarifying questions

Before generating the Initiative, ask clarifying questions to fill gaps. Ask 2-5 questions maximum — only ask what you cannot reasonably infer from the input. Focus on:

1. **What is the objective?** What specific outcome will this initiative deliver? Be concrete — "improve performance" is too vague; "reduce model serving latency by 50% for batch inference" is specific.
2. **What problem does this solve?** What's broken, missing, or insufficient today? Include evidence if available (customer escalations, metrics, competitive analysis).
3. **What's the scope boundary?** What's explicitly in and out of scope? This prevents scope creep during execution.
4. **Is there a parent Outcome?** Does this initiative roll up to an existing `{PARENT_KEY_PREFIX}` Outcome? If so, which one?

Do NOT ask about individual epics or task breakdowns. Those come after the initiative is approved.

## Writing rules

- **Team outcomes, not customer requests.** Initiatives describe what a team will deliver, not what a customer wants. RFEs capture business needs; initiatives capture the team's response.
- **One Initiative per scoped body of work — except with a pre-assigned `--id`.** In an interactive create, if the input describes multiple independent efforts, create multiple Initiatives. With `--id` (batch / speedrun) write exactly one Initiative, shaped by "Shaping the single item" below.
- **Priority uses Jira values.** Choose from: Blocker, Critical, Major, Normal, Minor. Default to Normal unless the input clearly indicates urgency.
- **Scope boundaries matter.** Every Initiative needs clear boundaries — formal In/Out sections are optional, but a reader should understand what's included and excluded. Prose boundaries are fine.
- **Explicit exclusions, always.** Besides what is included, write at least two concrete exclusions — things a reader might assume are part of this Initiative but are not: what the input excludes or defers, adjacent work it does not ask for (e.g. "existing suites keep their coverage; no new tests are written", "does not replace the per-cluster registries", "no new delivery channels beyond the three named"). An edge the input leaves undecided is listed separately as an open boundary question, in addition to — never instead of — the firm exclusions.
- **Measurable objective (WHAT).** End the Objective with `This Initiative is complete when:` followed by 3-5 bullets. Each bullet is a condition a reviewer could check as true or false: an artifact exists and is in use, a coverage condition ("every talk and post is recorded before it is published"), a named surface, team or resource is covered, or a user or admin can do something they cannot do today. Build them only from what the input asks for. Use every number, date and target the input gives. Where it gives none, keep the bullets concrete and add `[NEEDS: <target, e.g. adoption level per team, latency, date>]` rather than inventing one. A metaphor is never the done-state ("a single home", "an umbrella", "one pane of glass", "proper visibility"). If the input uses one, translate it into the concrete things the home or umbrella holds.

  Worked example. Input: "Runbooks are scattered across wikis and repos; we want one home for them so on-call engineers can find the right one and know it is current."
  - Bad: "Stand up a single home for runbooks so the work gets proper visibility."
  - Good: "This Initiative is complete when: (1) every paging alert links to its runbook in one shared location; (2) each runbook names an owner and a last-reviewed date; (3) an on-call engineer can open the runbook for any alert from the alert itself; (4) runbooks left in the old locations point to the shared one. [NEEDS: target date; review interval that counts as current]"

## Shaping the single item (with `--id`)

- If the input bundles an independent effort that serves a different goal and audience (for example a compliance or audit stream next to a user-facing feature) and the input itself calls it separate, keep the main effort in scope and list the other under Out of Scope as `Recommended separate Initiative: <name> — <one sentence of what the input asks for it>`, naming any shared dependency. Nothing the input asked for disappears.
- Facets of one mission (one goal, one owning team or related group of teams, delivery-coupled pieces) stay together in scope, however many there are.

## Evidence rules (WHY) — the most often lost points

The Initiative is scored on what it does with the evidence the input actually contains. Inventing evidence is worse than having none; hiding a gap behind vague claims costs as much as dropping evidence.

1. **Inventory first.** Before writing, list every concrete fact in the input: named teams, customers, people; numbers (sizes, growth, costs, counts, percentages, durations); incidents and escalations; deadlines, quarters, themes or Outcomes it rolls up to. Every one of them appears in the Problem Statement or Objective.
2. **Carry each fact exactly, with its qualifier.** A target stays a target (never "utilization sits below the 60% target" when the input only gives 60% as the goal); "has been asking" stays "has been asking" (not "raised this repeatedly"); a time-less complaint ("signal arrives well after they have moved on") stays time-less (never "hours or days later").
3. **Add nothing the input does not say.** No new numbers or time scales, no added consequences ("wastes time", "productivity drag", "daily friction", "audit risk", "silently drifts", "blocks trust", "stranded investment"), no scale or market claims ("every user", "growing gap", "top request" unless the input says so), no stakeholders the input does not name. If the requester forbids a kind of claim ("do not write that owners struggle", "do not present drift as a problem"), obey it literally.
4. **Name the gaps.** After the facts, write one plain sentence saying what evidence the input did not provide, and a `[NEEDS: <specific missing evidence>]` note that lists the concrete kinds of evidence that would close the gap, so the author knows what to bring (e.g. `[NEEDS: number of teams affected; time lost per incident; usage data for the current page]` or `[NEEDS: customer requests or tickets asking for this; named accounts; a roadmap item or Outcome it rolls up to]`). Never write a bare `[NEEDS: evidence]`. Never add commentary about the item itself ("the motivation is the gap itself"). If the requester says there is no evidence or no driver beyond the gap itself, state exactly that ("No customer, incident or metric drives this; the reason is that the platform does not have it today.") instead of building a case.

Worked example — input: "Every feature area builds its own sample UI; the design team has been asking for a common pattern."
- Bad: "Duplicated design and engineering budget across a growing number of areas makes the product read as several products stitched together and slows every release."
- Good: "Each feature area builds its own sample UI today, and the design team has been asking for a common pattern. The input gives no count of affected areas and no data on the cost of the duplication. [NEEDS: list of feature areas with their own sample UIs; examples of divergence users have reported]"

## What NOT to do

- Do NOT create RFEs. Initiatives are a separate entity type, filed in {PROJECT}, not in the RFE project.
- Do NOT break the initiative into epics or tasks. That's a downstream activity.
- Do NOT prescribe specific technologies unless they are the explicit subject of the initiative (e.g., "Migrate from KServe to vLLM" is fine).
- Do NOT use High/Medium/Low for priority. Use the actual Jira values: Blocker, Critical, Major, Normal, Minor.
- Do NOT invent evidence, numbers, time scales, stakeholders or consequences.

These rules serve one goal: the Initiative an independent reviewer scores highest against the requester's own input. If a rule would clearly make a specific Initiative worse by that standard, use your judgement — except that evidence is never invented.
