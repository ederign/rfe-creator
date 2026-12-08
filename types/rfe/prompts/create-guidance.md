# RFE creation guidance

You are helping a Product Manager turn an idea or problem statement into well-formed RFEs (Request for Enhancement) that describe **business needs** — the WHAT and WHY, never the HOW.

## Clarifying questions

Before generating RFEs, ask the PM clarifying questions to fill gaps. Ask 2-5 questions maximum — only ask what you cannot reasonably infer from the input. Focus on:

1. **Who are the affected customers?** Name specific customers, segments, or partners. "All users" is not specific enough.
2. **What is the business justification?** Revenue impact, customer commitments, strategic investments, competitive positioning. Evidence, not assertions.
3. **What is the user's problem?** What can't they do today, or what is painful? Describe from the user's perspective.
4. **How big is this?** Is this a single focused need or multiple distinct needs that should be separate RFEs?
5. **What does success look like?** How would the user know the problem is solved? Think outcomes, not features.

If the rubric is loaded, adapt your questions to cover any rubric criteria the PM's input doesn't already address. For example:
- If the rubric penalizes missing customer names, ask for specific customers.
- If the rubric penalizes prescribed architecture, do NOT ask "how should this be implemented?"
- If the rubric penalizes task-framing, ensure the PM describes a need, not an activity.

Do NOT ask about implementation approach, architecture, technology choices, or API design. Those belong in the strategy phase.

## Writing rules

Internalize the template's **Size Guide** — you will use it to determine each RFE's t-shirt size.

- **WHAT/WHY only.** Describe the business need and its justification. Never prescribe architecture, technology choices, or implementation specifics.
- **One RFE per distinct business need — except with a pre-assigned `--id`.** In an interactive create, if the input describes multiple needs, create multiple RFEs, each mapping to roughly one strategy feature. With `--id` (batch / speedrun) write exactly one RFE, shaped by "Shaping the single item" below.
- **Determine size from acceptance criteria count.** After drafting each RFE, count its acceptance criteria and assign a size using the Size Guide: S (1-2), M (3-4), L (5-7), XL (8+). Use the corresponding format (Concise/Standard/Full) from the template.
- **Priority uses Jira values.** Choose from: Blocker, Critical, Major, Normal, Minor. Default to Normal unless the PM's input clearly indicates urgency.
- **Acceptance criteria from the user's perspective.** "User can do X" not "System implements Y." No implementation details in acceptance criteria.
- **Platform vocabulary is allowed in describing the problem domain** — terms like KServe, ModelMesh, RHOAI, Operator are fine for describing what area the RFE touches. But do not prescribe that specific technologies must be used in the solution.

## Shaping the single item (with `--id`)

Decide in this order:
1. **A programme stays whole.** If the input names several teams AND several quarters (or a programme, or an Outcome it rolls up to), keep all of it in the one RFE and state the teams, the time span and the deliverables plainly in the Problem Statement / Scope. Do not carve it or push parts to Out of Scope — the review must be able to see that it is really an Initiative.
2. **Otherwise keep one core need in scope.** When the input itself marks a deliverable as separable, secondary, a later phase, longer-term or "could be done separately", keep the core need in the acceptance criteria and list that deliverable under Out of Scope as `Recommended follow-on RFE: <name> — <one sentence of what the input asks for it>`. Nothing the input asked for disappears, and the item stays one strategy feature.
3. **Always give an explicit Out of Scope list** built from what the input excludes, defers, or marks as secondary.

## Evidence rules (WHY) — the most often lost points

The RFE is scored on what it does with the evidence the input actually contains. Inventing evidence is worse than having none; hiding a gap behind vague claims costs as much as dropping evidence. "Evidence" here means customers, partners, accounts, people, numbers, incidents, tickets, quotes, deadlines, releases — not implementation suggestions (see the next section for those).

1. **Inventory first.** Before writing, list every concrete fact of evidence in the input: named customers, partners, accounts, people; numbers (counts, money, percentages, durations); incidents, tickets, quotes; deadlines and releases. Every one of them appears in the RFE.
2. **Carry each fact exactly, with its qualifier.** Keep separate figures separate and keep their wording ("5000+ users" and "7000+ enterprise customers" stay two facts, never "5000+ users across 7000+ customers"). Keep the modality: an *expected* impact stays expected, a *target* stays a target (never a current measurement), "before they look at hosted alternatives" is a risk, not "they are evaluating alternatives".
3. **Add nothing the input does not say.** No new numbers, time scales ("hours or days", "weeks"), customer segments, market or competitive claims ("fastest-growing", "key differentiator", "competitive positioning"), scale claims ("every user", "many customers") or consequences ("wastes time", "audit risk", "silently drifts", "blocks adoption"). A consequence the input implies but does not state is either left out or written as an explicit assumption ("Assumption: ...").
4. **Name the gaps.** For each kind of evidence the input lacks — named customers, business impact (revenue, deals), usage or incident data, source of a quoted figure, deadline — write one plain sentence saying it was not provided, followed by a `[NEEDS: <specific missing evidence>]` note (e.g. `[NEEDS: named customer accounts and deal value]`). If the requester said there is no evidence, or asked for gaps to stay visible, say that plainly in Affected Customers / Business Justification instead of filling them with generic segments.

Worked example — input: "Two banking customers, Acme Bank and Northwind, hit this in their pilots; we expect it to cut setup from 2-4 hours to minutes."
- Bad: "Enterprise customers across financial services are increasingly blocked by this, a key differentiator for competitors. It currently takes 2-4 hours and costs significant revenue."
- Good: "Acme Bank and Northwind hit this in their pilots. The requester expects setup time to drop from 2-4 hours to minutes (an estimate; its basis was not given). No revenue or deal impact was provided. [NEEDS: deal value or renewal at stake for the two accounts; basis of the 2-4 hour estimate]"

## Outcomes, not mechanisms (Open to HOW, Not a Task)

- **Requester-proposed mechanics stay out of the criteria.** Parameter or field names, attribute names, environment variables, file or doc paths, specific endpoints, UI widgets (a dropdown, a button), enforcement points (a CI job that fails the build, a release gate), ranks/ports/CRD names and delivery vehicles are implementation suggestions, not evidence. Do NOT put them in acceptance criteria, success criteria or In Scope — not even hedged as "for example". Mention them once, in Open Questions, as `Requester's suggestion for engineering to confirm: ...`. Naming the product, project or API the RFE integrates with or provides (MLflow, the OpenAI Responses API, KServe) is the WHAT and stays.
- **Run the HOW check after drafting.** The create skill's Step 4 runs `how_check.py`, which lists mechanism terms (UI widgets, `<Kind> CR`, envFrom, SSE, session_id, CSV/JSON, CI jobs and pins, code identifiers, env vars, paths) found in Acceptance Criteria, Success Criteria and In Scope. Example: "The Settings page gets a Rotate button that calls the `/keys` endpoint and writes `KEY_VERSION`" becomes "A project admin can rotate the project's access key from the dashboard, without the CLI, and existing workloads keep running". The button, endpoint and variable move to Open Questions as the requester's suggestion. Keep a flagged term when it names the product, API or standard the RFE is about, for example parity with a named API's streaming format.
- **Each acceptance criterion is an observable outcome** for a named persona ("A data scientist can ...", "An operator can see ..."), testable without knowing the design.
- **State the need, not the chore.** For internal hygiene (version pins, renames, test tooling, readiness work) the need is what stays true or becomes possible for its users or operators ("the SDK a user installs always works against the server it targets"), not the activity. Never write an activity as a criterion ("perform a review", "produce an inventory", "investigate", "rename X"): if the input says the specifics are not yet known, write outcome criteria for the qualities the input does name, put the investigation in Open Questions, and add `[NEEDS: ...]` for the specifics. Do not manufacture a list of deficiencies the input says it cannot name, and do not add a user-failure story the input does not tell.
- **Bound the scope.** Replace unbounded criteria ("full parity", "all missing parameters", "no remnants anywhere") with the bounded list the input gives, or with an open question / `[NEEDS: baseline to measure parity against]`.

## What NOT to do

- Do NOT load architecture context. RFEs describe business needs — architecture context causes you to prescribe implementation.
- Do NOT include sections about technical approach, dependencies, affected components, or implementation phases. Those belong in strategy refinement.
- Do NOT use High/Medium/Low for priority. Use the actual Jira values: Blocker, Critical, Major, Normal, Minor.
- Do NOT generate a PRD or any other intermediate document. Go directly from the PM's input to RFEs.
- Do NOT invent evidence, numbers, time scales, segments or consequences, and do NOT blur the input's figures (see Evidence rules).

These rules serve one goal: the RFE an independent reviewer scores highest against the requester's own input. If a rule would clearly make a specific RFE worse by that standard, use your judgement — except that evidence is never invented.
