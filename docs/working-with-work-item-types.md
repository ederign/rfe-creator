# Working with work item types

This page is for the person filing the work item: a product manager writing an RFE, or a team
lead writing an Initiative. It explains what a work item type is, how the skills decide which
type you are working with, what changes from one type to the other, and how to file an
Initiative end to end.

## What a work item type is

A work item type is the kind of thing you are filing. It decides which Jira project and issue
type the ticket lands in, which template the skill writes to, which clarifying questions it
asks, how the review scores the item, which labels show up in Jira, and where the files go in
your working directory. Three types are registered:

| Type | Jira project | Jira issue type | Purpose | Jira key | Id before submit |
|---|---|---|---|---|---|
| RFE | RHAIRFE | Feature Request | A business need from the user's perspective: the WHAT and the WHY, never the HOW. | `RHAIRFE-1234` | `RFE-001` |
| Initiative | RHAISTRAT | Initiative | A team commitment: a scoped body of work with a clear objective and the evidence for why it matters. It sits between a strategic Outcome and the Epics. | `RHAISTRAT-12345` | `INIT-001` |
| Shop RFE | TSTAPP | Story | A change the store owner wants in the [react-shopping-cart](https://github.com/fullsend-ai/react-shopping-cart) demo storefront: the WHAT and the WHY of one shopper-facing need. Pass `--type react-shopping-cart`. | `TSTAPP-12` | `RSC-001` |

A new item carries a local id (`RFE-001`, `INIT-001`) until it is submitted; submit renames it
to the Jira key the ticket was created under.

## The skills

Six skills run the pipeline, and every one of them works for every type:

| Skill | What it does |
|---|---|
| `/rfe-create` | Writes a new item from a problem statement (RFE) or an objective (Initiative), after a few clarifying questions. |
| `/rfe-review` | Scores an item, runs the type's review checks and auto-revises what it finds. Takes Jira keys to fetch existing tickets, or reviews the local files written by `/rfe-create`. |
| `/rfe-split` | Splits an oversized item into right-sized ones and reviews the pieces. |
| `/rfe-submit` | Creates the Jira ticket for a new item, or updates the ticket an existing item came from. |
| `/rfe-speedrun` | Create, review, auto-fix and submit in one go, from an idea, a Jira key or a batch file. |
| `/rfe-auto-fix` | Reviews, revises and splits a batch of existing tickets, from explicit keys or a JQL query, without asking questions. |

The dotted names (`/rfe.create`, `/rfe.review`, `/rfe.split`, `/rfe.submit`, `/rfe.speedrun`,
`/rfe.auto-fix`) are compatibility aliases kept so existing invocations keep working. Each one
runs the same skill as its dashed twin with the same arguments, `--type` included. Prefer the
dashed names in anything new.

## How the type is chosen

Every run works on exactly one type. The skill decides which one from your arguments, in this
order; the first signal present wins:

1. **`--type rfe`, `--type initiative`, or `--type initiative --project <KEY>`** on the command
   line. Always wins. An unknown name is an error that lists the registered types. `initiative`
   is the short name of the Initiative type family; `initiative-rhaistrat` (the Initiative type
   bound to the RHAISTRAT project) is its member and the name the run's files and reports
   record, so `--type initiative-rhaistrat` is exact. While the family has one member,
   `--type initiative` resolves to it directly. Once it has several — one per Jira project —
   `--type initiative` alone narrows the run to the family's members and the member comes from
   what the run carries — a key in a member's project, a `--parent` in a member's Outcome
   family, the `project` clause of a batch query (any one decides; two that disagree are an
   error) — else, in a terminal, from your idea read against each member's description, then
   from one question with one option per member; `--type initiative --project <KEY>` and
   `--type <member>` skip all of that.
2. **The batch file's `type:`** (`/rfe-speedrun --input <file>`), when the file is written as
   `type: initiative` followed by `items:`; an optional `project: <KEY>` line beside it names
   the member of a type family. A `--type` or `--project` that disagrees with the file is an
   error.
3. **What you pass.** A Jira key or local id names its type on its own: `RHAIRFE-` and `RFE-`
   ids are RFEs, `RHAISTRAT-` and `INIT-` ids are Initiatives. A `--parent` key (or, in a batch
   file whose `type:` names a type family, an entry's `parent_key`) names the member whose
   parent-key family (its Outcome keys or its own ids) it belongs to; a batch query
   (`/rfe-auto-fix --jql`) with a `project =` or `project in (...)` clause names the member
   bound to that project — a query naming two projects, or a key and a parent that name two
   different members, is an error, never a question: the signals are checked against each
   other, none is taken first. An item file (not reachable from the skills, which take ids)
   names its type through its `type:` field, or failing that through the folder it sits in
   (`artifacts/rfe-tasks/` is RFE, `artifacts/initiatives/` is Initiative).
4. **The working directory's default.** An `rfe-creator.yaml` file next to `artifacts/` can
   name the type every run started from that directory uses when nothing above decides, so a
   user who works on one project never passes `--type` or `--project`:

   ```yaml
   default_type: initiative            # or a member's name, once a family has several
   bindings:
     rfe:
       jira: { project: KONFLUX, issue_type: Feature Request }
   ```

   `default_type` picks the type (a family's name with several members then works as
   `--type initiative` alone does); `bindings` points a type at another Jira project, and the
   run's fetches and submissions follow it. Anything you pass still wins, without an error; a
   `default_type` that names no registered type stops the run before anything is written. Only
   a run in a terminal reads the file. A headless or CI run ignores it (one note on stderr says
   so) and takes the same two settings from protected variables instead:
   `RFE_CREATOR_DEFAULT_TYPE` and the `RFE_CREATOR_BINDING_<TYPE>_*` variables.
   The batch pipeline is the exception: `/rfe-auto-fix`, and `/rfe-speedrun`, which runs it,
   never wait for a command approval, so in a terminal they take a `bindings:` entry only from
   those same `RFE_CREATOR_BINDING_<TYPE>_*` variables, exported in the shell that starts the
   session; with the file alone they stop at their first step and name the assignments to
   export before starting the session.
5. **Nothing at all**: the run is an RFE run, the historical default. In a terminal,
   `/rfe-create` then reads your idea against each type's description (the descriptor's
   `classification` block) before asking anything else: a clear match prints
   `Type: rfe — pass --type to override`, or `Type: initiative — pass --type to override` and
   switches the run to Initiatives; an idea that could be either asks you one question, with one
   option per type. The same reading decides between the members of a type family when
   `--type initiative` alone did not: each member's own signals and examples are what tells it
   from its siblings, and the question then has one option per member, labelled by the member's
   name for its project. A headless or CI run never asks: it stays an RFE run, and a type family
   with several members needs `--type <member>`, `--type initiative --project <KEY>`, or a key, a
   parent or a query that decides — otherwise it stops with the ambiguous error below.

A review looks at the same descriptions the other way round: an item that reads as the other
type (an Initiative filed as an RFE, or an RFE filed as an Initiative) is flagged for attention
with a note that starts `likely an Initiative:` or `likely an RFE:` and names the command to
file it under the right type. It judges the substance of the text, not its shape: every file
follows its type's template, so the headings prove nothing, while the teams, the time span and
the distinct deliverables the text names do. One team, one release and one capability is an
RFE however it is laid out; several teams over several quarters under an Outcome is an
Initiative. The review does not move, relabel or retype it; that stays a human decision. An
item of one member of a type family filed under a sibling's project is a project misfile, not
a type misfile: the review does not flag it as the wrong type.

### The `TYPE RESOLVED` line

The first thing every skill prints, before it fetches or writes anything, is one line saying
which type it settled on and which rule decided it:

```
TYPE RESOLVED: initiative-rhaistrat (--type)
TYPE RESOLVED: initiative-rhaistrat (id grammar)
TYPE RESOLVED: initiative-rhaistrat (--project)
TYPE RESOLVED: initiative-rhaistrat (jql project)
TYPE RESOLVED: initiative-rhaistrat (workspace default)
TYPE RESOLVED: rfe (legacy default)
```

The words in parentheses name the rule: `--type`, `--project` (the project you named for a type
family), `batch type`, `frontmatter type` (the file's `type:` field), `artifact dir` (the
folder), `id grammar` (the id you passed), `parent key` (the `--parent` you passed or a batch
entry's `parent_key`), `jql project` (the `project` clause of the batch query),
`workspace default` (the working directory's `rfe-creator.yaml` or `RFE_CREATOR_DEFAULT_TYPE`)
or `legacy default` (nothing decided it, so RFE). Read this line first when a run surprises you.

### Conflicts are errors, not questions

Two signals that name different types stop the run at once; the skill neither picks one nor
asks. This is what the error looks like:

```
ERROR: conflicting type signals: --type initiative-rhaistrat vs RHAIRFE-123 -> rfe; a run is single-typed — split the input by type
ERROR: conflicting type signals: RHAIRFE-123 -> rfe, RHAISTRAT-456 -> initiative-rhaistrat; a run is single-typed — split the input by type or pass --type
```

The fix is what the message says: run the RFEs and the Initiatives as separate invocations. A
`--type initiative` you passed is printed as `--type initiative-rhaistrat`, the member it resolved
to. A family name that did not resolve to a member is printed as given, `--type initiative`.
Five more shapes you may meet:

- `ERROR: unknown type 'epic' (--type); registered types: rfe, initiative-rhaistrat`: a `--type`
  that is not registered.
- An id no type owns, say `FOO-1`: in a terminal the skill prints
  `TYPE AMBIGUOUS: rfe, initiative-rhaistrat - pass --type` and stops; re-run with `--type`. In a
  headless or CI run it stops with `ERROR: ambiguous type for FOO-1: candidates rfe,
  initiative-rhaistrat — pass --type`, because a headless run never guesses.
- `--type initiative` naming a type family with several members, with nothing that decides the
  member: in a terminal the skill prints `TYPE AMBIGUOUS: <member>, <member> - pass --type` —
  `/rfe-create` goes on to read your idea or ask, every other skill stops and nothing is fetched
  or written until you pass `--type <member>` or `--type initiative --project <KEY>`; under
  `--headless` or a CI marker every skill, `/rfe-create` included, stops with `ERROR: ambiguous
  type for --type initiative: candidates <member>, <member> — pass --type <member> or --project
  <KEY>`.
- `--project KONFLUX` naming a project no type is bound to: `ERROR: --project KONFLUX names no
  registered type's project (rfe: RHAIRFE, initiative-rhaistrat: RHAISTRAT)`; a `--project` that
  disagrees with the member you named is a conflict like the ones above.
- A batch file with a `type` on an individual entry is rejected: a batch is single-typed, so
  split it into one file per type.

## What changes with the type

| | RFE | Initiative |
|---|---|---|
| Jira ticket | project RHAIRFE, issue type Feature Request | project RHAISTRAT (one member per project once the family has several), issue type Initiative |
| Template | Summary, Affected Customers, Business Justification, Acceptance Criteria; medium items add Problem Statement and Success Criteria; large items add User Scenarios, Scope and Open Questions. Sized S, M, L or XL by the number of acceptance criteria. | Objective, Problem Statement, Scope. Prose is fine; there is no size. |
| Clarifying questions (two to five) | Who are the affected customers? What is the business justification? What is the user's problem? How big is this? What does success look like? | What is the objective? What problem does it solve, with what evidence? What is in and out of scope? Is there a parent RHAISTRAT Outcome? |
| Parent | none | `--parent RHAISTRAT-NNNN` on create, `parent_key` in a batch entry; links the ticket to the Outcome |
| Review scores | WHAT, WHY, HOW (open to how), Not-a-task, Right-sized | WHAT, WHY, Scope, HOW (open to how), Right-sized |
| Review checks | Technical feasibility | Technical feasibility, plus strategic alignment with the parent Outcome when the item has a RHAISTRAT parent (`not_assessed` otherwise; weak alignment flags the item for human attention) |
| Item files | `artifacts/rfe-tasks/` | `artifacts/initiatives/` |
| Review files | `artifacts/rfe-reviews/` | `artifacts/initiative-reviews/` |
| Jira description as fetched | `artifacts/rfe-originals/` | `artifacts/initiative-originals/` |
| Companion files | `<id>-comments.md` (stakeholder comments) and `<id>-removed-context.yaml` (implementation detail moved out during review) | `<id>-removed-context.yaml` only |
| Index | `artifacts/rfes.md`, rebuilt after every write | none |
| Jira comment the pipeline posts | starts with `[RFE Creator]` | starts with `[Initiative Creator]` |
| Batch query (`/rfe-auto-fix --jql`) | a query on project RHAIRFE | a query on project RHAISTRAT |
| Run report of a batch run | `artifacts/auto-fix-runs/<run-id>.yaml`, items listed under `per_rfe` | `artifacts/auto-fix-runs/initiative-run-<run-id>.yaml`, items listed under `per_initiative`, each with its `alignment` and `feasibility` |

For either type, the batch query is checked against the type's project before anything is
fetched: a `project =` clause that names another project is refused with an error naming the
expected one, a query that names no project is not checked, and for a type family with
several members the clause is what picks the member.

### Labels in Jira

The pipeline sets these labels on the tickets it creates or updates. They are exact strings;
the last three rows are the ones a human sets or clears.

| Meaning | RFE | Initiative |
|---|---|---|
| Created by the pipeline | `rfe-creator-auto-created` | `initiative-auto-created` |
| Description revised by the pipeline | `rfe-creator-auto-revised` | `initiative-auto-revised` |
| Passed review; a later batch run re-checks it only if its description changed in Jira | `rfe-creator-autofix-rubric-pass` | `initiative-autofix-rubric-pass` |
| Needs a human; comes off again when a later review no longer flags the item (after you answered the note, say) and that review is published, by `/rfe-submit` or the submit phase of a batch run | `rfe-creator-needs-attention` | `initiative-needs-attention` |
| Parent that was split | `rfe-creator-split-original` | `initiative-split-original` |
| Child produced by a split | `rfe-creator-split-result` | `initiative-split-result` |
| Split bookkeeping on a child | `rfe-creator-split-child-<parent>-<child>-<fingerprint>` | `initiative-split-child-<parent>-<child>-<fingerprint>` |
| Feasibility verdict | `rfe-creator-feasibility-pass`, `rfe-creator-feasibility-fail`, `rfe-creator-feasibility-unknown` | `initiative-feasibility-pass`, `initiative-feasibility-fail`, `initiative-feasibility-unknown` |
| Alignment verdict | none | `initiative-alignment-strong`, `initiative-alignment-partial`, `initiative-alignment-weak` |
| Keep this ticket out of batch runs for good (set by a human) | `rfe-creator-ignore` | `initiative-ignore` |
| Parked after a split failed partway (a human removes it) | `rfe-creator-split-quarantine` | `initiative-split-quarantine` |
| You confirmed the type; the review stops suggesting another one (set by a human; takes effect at the next review of the ticket, not on its own) | `rfe-creator-type-confirmed` | `initiative-type-confirmed` |

## When the wrong type was picked

How to tell:

- The `TYPE RESOLVED` line at the top of the run names the type and the rule that chose it.
- The folder: an RFE lands in `artifacts/rfe-tasks/RFE-NNN.md`, an Initiative in
  `artifacts/initiatives/INIT-NNN.md`.
- The ticket: an RFE is created in RHAIRFE, an Initiative in RHAISTRAT.
- The review: an item that reads as the other type comes back flagged for attention with a
  note that starts `likely an Initiative:` or `likely an RFE:`, the evidence in one line, and
  the `/rfe-create --type ...` command to file it under the right type. The scores are
  unchanged and the recommendation is `reclassify`: the item is held for you — not revised,
  not split, not approved — and an existing ticket gets the needs-attention label and a
  comment in Jira. Nothing moves it; the decision is yours.

What to do:

- Nothing reaches Jira until you run `/rfe-submit` (or the submit phase of a speedrun). Before
  that point, re-run with the type spelled out, `/rfe-create --type initiative <the same text>`,
  and delete the file that landed in the wrong folder (and its review file, if any) so a later
  run of that type does not pick it up.
- For the review, split or submit of an existing ticket, pass the key together with `--type`,
  or just the key: `RHAISTRAT-12345` resolves to Initiative on its own, and the conflict error
  above tells you when a `--type` and a key disagree.
- Once a ticket exists in Jira under the wrong project, no skill moves it: close it in Jira and
  file it again with the right `--type`. That is also the answer to the review's `likely an
  Initiative:` or `likely an RFE:` note on an existing ticket; if you disagree with the note,
  leave the ticket where it is, clear the needs-attention label and add
  `rfe-creator-type-confirmed` (`initiative-type-confirmed` for an Initiative): the next review
  skips the check and scores the ticket like any other. The label alone does not trigger a
  review — only an edited description, `--reprocess` or `/rfe-review <KEY>` does, and the
  review reads the labels the fetch recorded, so `/rfe-review <KEY>` sees the new label from a
  clean workspace (or after removing the local task file), not from one that already holds
  the ticket.
- A held ticket is left as it was when the review found it: labels and a comment, no new text.
  The one exception is a ticket the same run had already revised before a later review held
  it: that revision is published, with the auto-revised and needs-attention labels, so the
  text you read in Jira is the improved one and the comment still says why it is held.

## Worked example: file an Initiative

### 1. Create

```
/rfe-create --type initiative Cut the cold-start time of model serving in half for the next release, so that autoscaled deployments stop timing out under burst load
```

Add `--parent RHAISTRAT-1234` when you know the Outcome it rolls up to, and `--priority Critical`
(Blocker, Critical, Major, Normal or Minor; the default is Normal) when the default is wrong. A
parent in a member's Outcome family also picks the member of a type family, without asking.

The run prints `TYPE RESOLVED: initiative-rhaistrat (--type)`, asks two to five questions (the objective,
the problem and its evidence, the scope boundary, the parent Outcome) and writes
`artifacts/initiatives/INIT-001.md`: a header with `initiative_id: INIT-001`, `title`,
`priority`, `status: Draft` and `type: initiative-rhaistrat` (plus `parent_key` when given), then the
Objective, Problem Statement and Scope sections. Edit the file by hand if you like.

### 2. Review

```
/rfe-review --type initiative INIT-001
```

The review scores WHAT, WHY, Scope, HOW and Right-sized, checks technical feasibility, checks
strategic alignment when a RHAISTRAT parent is set, and revises the file itself for the problems
it can fix (up to two passes). It writes `artifacts/initiative-reviews/INIT-001-review.md` with
the score, a `recommendation` (`submit`, `revise`, `split`, `reject`, `reclassify` when the item
reads as another type, or `autorevise_reject` when a revision scored lower than the text it
replaced), `feasibility`, `alignment` and
`needs_attention`, and ends by telling you one of four things: the item is ready for
`/rfe-submit --type initiative`; edit the file and re-run `/rfe-review --type initiative INIT-001`;
run `/rfe-split --type initiative INIT-001` because the item is too big; or the item is held as
misfiled (`reclassify`) and `/rfe-submit` would only label and comment it. Whichever it says,
read `needs_attention` and its reason in the review file first: a reason that starts
`likely an RFE:` means the item reads as an RFE, whatever it scored (the review marks it
`reclassify` and leaves the text alone), and the right move is `/rfe-create --type rfe` with
the same text, deleting the Initiative file.

### 3. Submit

Submission needs Jira credentials in the environment:

```
export JIRA_SERVER=https://your-site.atlassian.net
export JIRA_USER=your-email@example.com
export JIRA_TOKEN=your-api-token
```

Then:

```
/rfe-submit --type initiative --dry-run    # optional: validate without touching Jira
/rfe-submit --type initiative
```

The skill does not ask for confirmation; invoking it is the confirmation. For each item it
prints what happened, for example:

```
  INIT-001: Created RHAISTRAT-12345
           Labels: initiative-auto-created, initiative-feasibility-pass
```

What you get:

- In Jira: an **Initiative** in project **RHAISTRAT**, status New, with the labels above (plus an
  `initiative-alignment-*` label when alignment was assessed, and `initiative-auto-revised` when
  the review changed the text), and its parent set to the RHAISTRAT Outcome when you gave one.
- Locally: the files renamed to the Jira key, `artifacts/initiatives/RHAISTRAT-12345.md` and
  `artifacts/initiative-reviews/RHAISTRAT-12345-review.md`, with `initiative_id: RHAISTRAT-12345`,
  `status: Submitted` and `local_id: INIT-001` in the header.
- An item the review did not clear is skipped, with the reason printed next to its id.

### The same in one command

```
/rfe-speedrun --type initiative <the objective text>
/rfe-speedrun --type initiative RHAISTRAT-12345        # review, revise and update an existing Initiative
/rfe-speedrun --input initiatives.yaml --headless     # a batch; the file carries the type
```

A batch file for Initiatives:

```yaml
type: initiative
project: RHAISTRAT   # optional: the member's Jira project, when type: names a type family
items:
  - prompt: "Cut the cold-start time of model serving in half for the next release"
    priority: Major
    parent_key: RHAISTRAT-1234
    clarifying_context: |
      Three customer escalations last quarter trace back to autoscaling timeouts.
  - prompt: "Retire the legacy model registry endpoints"
```
