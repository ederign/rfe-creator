# Work item type provider guide

How a new work item type is added to rfe-creator, what the contract enforces, and where the
authoritative text lives. Running a type in production afterwards (its schedule, the stage dry
run, what each run writes, how to narrow or stop it) is documented with the deployment, in the
rfe-autofixer repository's operator runbook. Design:
`design-proposals/work-item-types-unified.md` §3 (contract), §3.2.1 (binding override), §3.3
(gates), §3.4 (provider obligations), §3.5 (discovery), §3.7 (cross-type chain).

**Status (PR-3a): 28 scripts read the registry at import** — the "Adoption status" table in
[`docs/work-item-types-development.md`](work-item-types-development.md) lists them and what is
still pending. Since PR-2b the
artifact schemas (`artifact_utils.SCHEMAS`), the scan / rename / parse helpers and the poll phase
table (`check_review_progress.PHASE_CHECKS`) are projections too, so a registered type gets its
`<type>-task` / `<type>-review` schemas, its `<poll_prefix><phase>` rows and the generics without
a code change; since PR-2c so are the snapshot tables (`snapshot_fetch.SNAPSHOT_CONFIG`,
`bootstrap_snapshot.BOOTSTRAP_CONFIG`) and the `fetch_issue.py --fetch-all` layout (`--type`,
default `rfe`), so a registered type gets its hard-filter labels, snapshot / run-report file
prefixes and fetch layout the same way; since PR-2d the Jira write path (`submit.TYPE_CONFIGS`,
`split_submit.SPLIT_CONFIG`) is a projection too, so a registered type submits, approves, splits
and closes with its own binding and conventions. Every per-type value a pending script still carries is pinned by test to its
descriptor projection; each adoption deletes its pin (design §10). Adopted scripts read descriptor
values for everything that is not a tracker binding; the tracker binding the fetch checks, the
writers (`submit.py`, `split_submit.py`, `check_conflicts.py`) and the artifact helpers act on is
the effective one — `resolve`, `assert_registered_binding` and `binding()`, in the registry since
PR-3a and wired in since PR-3b/PR-3c — and with no override set every effective value is the
descriptor value ("Deployment binding override" below).

## The surface, in one table

| What | Where |
|---|---|
| Field reference (every key, with its consuming `file:line`) | `types/_schema/type.schema.json` `description` strings; `types/rfe/type.yaml`, `types/initiative/type.yaml` (the Initiative family) and `types/initiative-rhaistrat/type.yaml` (its member) |
| Extension points vs shared machinery, reserved vocabulary, R7 frozen strings, binding override and trust boundary, gate list | [`types/README.md`](../types/README.md) |
| Which scripts read the registry, delivery history, where the descriptors depart from the design text | [`docs/work-item-types-development.md`](work-item-types-development.md) |
| Copy-from skeleton | `types/rfe/` (`cp -r types/rfe types/<name>`) |
| Reference type family | `tests/fixtures/type-families/` (a two-member family that passes gate 1, resolves and renders launch vars; "Type families" in `types/README.md`) |
| Registry API and CLI | `scripts/type_registry.py` (`list`, `families`, `canonical`, `show`, `get`, `binding`, `candidates`, `resolve`); in code `load()`, `names()`/`choices()`/`get()`, `families()`/`members(family)`/`family(name)`/`canonical(name)`, `Descriptor.family` / `.own` / `.extends`, `detect(item_id)`, `candidates(item_id)`, `resolve(registry, ...)`, `assert_registered_binding(desc)`, `is_headless(env, flag)`, `parse_type_arg(registry, argv)`, `type_arg(registry)` (the argparse `--type` converter) |
| Validator (gates 1–3) | `scripts/validate_types.py` (`make lint` runs gate 1) |
| Anti-regression prefix lint and its ratchet baseline | `scripts/lint_prefix_predicates.py`, `tests/data/prefix_predicate_baseline.json` (only ever shrinks) |
| Recorded gaps (R1): what the v1 vocabulary cannot say | `NOT EXPRESSIBLE AT V1` comments in `tests/fixtures/types/epic/type.yaml`; `not_expressible_at_v1` in `tests/fixtures/types/strategy-inputs.yaml` |
| Contract tests | `tests/test_type_registry.py`, `tests/test_validate_types.py`, `tests/test_lint_prefix_predicates.py`, `tests/test_type_registry_pins.py`; `tests/test_schemas_golden.py` pins the derived artifact schemas byte for byte |

## Adding a type

Follow "Adding a type" in [`types/README.md`](../types/README.md): copy `types/rfe/`, edit only the
extension points, run `python3 scripts/validate_types.py` (gate 1) and, after
`bash scripts/bootstrap.sh`, `python3 scripts/validate_types.py --with-deps` (gate 2).
Keep `pipeline.rubric.repo` and `pipeline.rubric.ref` identical to the shipped descriptors: the
bootstrap fetches that repository at that commit and copies its files into `.context/assess-rfe`, and gate 1 refuses
a second external rubric repository or a second pin (rule 6) until the bootstrap can keep a checkout
per repository.

Since PR-5b the skills are generic: `/rfe-create`, `/rfe-review`, `/rfe-split`, `/rfe-submit`,
`/rfe-auto-fix` and `/rfe-speedrun` take `--type <name>` (or resolve it, design §5) and read every typed
literal from `python3 scripts/type_registry.py launch-vars <name> <stage>` — ids, dirs, schemas, the
scorer agent, the rubric path, the dimensions, the score-field stubs, the re-split threshold. The
typed-file paths in that block are the descriptor's own relative values while the working directory
carries those files — the checkout is the cwd, or `scripts/bootstrap.sh` linked the
plugin's `scripts/` and `types/` into it (its layout step, run alone by `--layout` and at the start of
every normal run, does so for any working directory that is not the checkout: the eval harness's run
directory, which already links `scripts/`, gets `types/`; a marketplace project gets both) — and
absolute only when it does not: a drop-in root outside the
checkout (a `types/<name>/...` path then resolves from the descriptor's own directory, so the root
carries its files wherever it lives). One frame on purpose: a subagent whose first instruction names a
file under an absolute root infers that root for every relative path after it — a drop-in root outside
the checkout is the one layout where its own files render absolute next to the shipped relative ones.
Commands and workspace paths are always relative. What a type
author writes is the judgement: `types/<name>/template.md`, `prompts/create-guidance.md`,
`prompts/review-rules.md`, `prompts/review-sections.md`, `prompts/revise-rules.md` (the Tier-2 slots the
shared review/revise skeletons read), `prompts/split-rules.md` (Tier 3 — the whole split prompt, with
the launcher tokens for its mechanical lines) and `dimensions/<dimension>.md` (whole files, launched
directly). `pipeline.prompts.*` and `pipeline.dimensions[].prompt` point at them; gate 1 checks they
exist, that `split-rules.md` carries its tokens, that `template.md` is named when the type creates or
splits, that no typed file names a skill directory, and that every `pipeline.stages` entry has its
generic body (`.claude/skills/rfe-<stage>/SKILL.md` — a type cannot declare a stage no body drives,
and a drop-in root ships no bodies). The headless dispatcher launches the
`create`, `review`, `split` and `auto-fix` stages through the registry, so `pipeline.stages` must
list them: `pipeline_state.py init` refuses a type that omits one before any state is written.
Author the eval prose in `types/<name>/eval/fragment.yaml` (schema
`types/_schema/eval-fragment.schema.json`) and `types/<name>/eval/pairwise-judge.md`, name the
quality threshold `<name>_quality`, and let `python3 scripts/generate_eval_config.py --type <name>`
write the committed config ("Generated eval configs" in `types/README.md`). Then meet the provider
floor (design §3.4): a ≥16-case anonymized eval dataset with at least one sparse or adversarial
case and at least four `revision-expected`-tagged weak-draft cases (each an honest evidence or
scope gap the create step cannot repair, so the first review fails and the revise path runs — see
"Weak-draft cases" in `eval/README.md`; without them the `revision_coverage` gate never fires and
passes vacuously), populated `expected_*` annotations, explicit `eval.thresholds`, the committed eval
config, one QUICK_MODE run on the PR with `type=<name>`, and a seed for the tracker emulator.
A demo type that ships no eval harness (e.g. `react-shopping-cart`) omits the descriptor's `eval`
block and everything in this paragraph; `validate_types.py` and `generate_eval_config.py` skip it.

Rules that are easy to trip:

- **Context-source args are plain words.** Each `pipeline.context_sources[].args` item must
  match `^(?!.*\.\.)[A-Za-z0-9._:/@=+-]+$`: no whitespace, quotes, shell metacharacters, braces
  or `..`. A descriptor whose args do not fit fails `validate_types.py`. Before the
  react-shopping-cart type the schema took any string, so this is a breaking change for an
  out-of-tree descriptor written against the looser schema; reword such args into plain words
  (the fetch script takes each as one argv entry, so quoting never helped). The fetch for an
  application's own architecture docs is `--repo <url> --path <dir> --dest .context/<dir>`, and
  omitting `context_sources` keeps the rubric bootstrap plus the default RHOAI fetch.
  Declaring the list replaces both defaults: SETUP runs exactly the entries listed, so a list
  without a rubric-bootstrap entry gets no rubric bootstrap and one without an
  `architecture-context` entry gets no architecture fetch (`ARCH_FETCH` is `none`).
- **The eval config is generated.** Never edit `eval.config` by hand: the shared structure and
  every check live in `eval/config/skeleton.yaml`, your type's prose in `eval/fragment.yaml`,
  the facts and thresholds in `type.yaml`. `generate_eval_config.py --check` (gate 1, `make lint`,
  CI) fails with the diff when the committed file is stale, and generation refuses an unused
  fragment key, an unresolved slot or a threshold naming a judge the config does not define.

- **Data only.** Nothing executable under a descriptor root — `validate_types.py` fails on any
  `*.py`/`*.sh`/`*.bash`/`*.zsh` or shebang file there. Scripts live in `scripts/` and are invoked
  by their cwd-relative path (the working directory is the plugin root, design §3.5.1).
- **`kind: work-item` only.** The schema also admits `strategy` and `decomposition` so sibling
  pipelines' descriptors validate as fixtures, but a registered descriptor of another kind is a
  gate-1 finding: the v1 engine has one phase table.
- **Second-requester rule.** New vocabulary is promoted only when a second type needs it. Tiers, in
  order: descriptor data → declarative rule → a companion skill in your own repo consuming the
  declared-stable script CLIs → core PR.
- **Schemas need every schema fact.** `artifact_utils.SCHEMAS` derives `<type>-task` /
  `<type>-review` from `identity.{tracker,id_field,local_id_pattern}`,
  `conventions.parent_key_patterns`, `schema.task.priority.enum` and `schema.review.score_fields`
  (plus the optional `schema.{task,review}.extra_fields`). `conventions.parent_key_patterns` governs
  both the task schema and the batch validator (`Descriptor.parent_key_pattern` is the one join;
  `batch.extra_fields` decides whether a batch entry may carry `parent_key` at all). Gate 1 does not require all of them,
  so a drop-in that omits one is registered but gets no schemas (and no `frontmatter.py` path
  entry): every read / write / validate against it fails with "Unknown schema type" instead of
  the import failing. That tolerance is for drop-in roots only — a type under `types/` itself is
  built unconditionally, and a missing fact fails the import with a `KeyError` naming the field.
  `check_review_progress.PHASE_CHECKS` applies the same rule to `dirs.{tasks,reviews}` and
  `pipeline.poll_prefix`: a drop-in without them polls no phase. Copying `types/rfe/` keeps them
  all.
- **Snapshot facts are read at import, for every type.** `snapshot_fetch.SNAPSHOT_CONFIG` reads
  `conventions.labels.{ignore,split_quarantine}` and `snapshot.prefix`, and
  `bootstrap_snapshot.BOOTSTRAP_CONFIG` reads `snapshot.report_prefix` and `reporting.item_key`,
  over every registered type when the module is imported — and `submit.py` imports
  `snapshot_fetch` (since PR-2d it loads the registry directly as well). Gate 1 already requires
  `snapshot.prefix` and `snapshot.report_prefix`
  (schema `$defs/snapshot`, the `else` branch of the `mode` conditional; the prefix is also
  linted non-empty and collision-free) and `reporting.item_key`, but NOT
  `conventions.labels.ignore` / `.split_quarantine` (`$defs/labels` is an open map with no
  required keys), so a drop-in that omits either label passes `validate_types.py` and then fails
  the import of `snapshot_fetch.py`, `bootstrap_snapshot.py` and `submit.py` with a `KeyError`
  naming the type and the field. Copying `types/rfe/` keeps them; a third type must also pass
  `prefix=` explicitly to the snapshot helpers (their default is the rfe `snapshot.prefix`).
  `conventions.labels.type_confirmed` (the human exit of the review's misfiled-item check,
  "The classification block" below) is the other way round: reserved in the schema but read
  through the review launch block (`TYPE_CONFIRMED_LABEL`), by no script, so a type that omits
  it registers and runs — the launch block then renders the schema's default,
  `<label_prefix>-type-confirmed`, and that is the label a human sets.
- **Opt-in by label.** A type that production selects by label (the Initiative trial,
  AISDLC-205) names the label as `conventions.labels.opt_in`; the autofixer's selection JQL
  and any downstream intake should read it with `python3 scripts/type_registry.py get <type>
  conventions.labels.opt_in` rather than carry their own copy (rfe-autofixer does so from
  MR !22 when its job variable is empty; strat-creator's intake is planned under AISDLC-301).
  Leave the key out for a type
  whose every item is in scope (rfe). No rfe-creator script reads it.
  `fetch_issue.py --fetch-all --type <t>` reads `dirs.{tasks,originals}`, `identity.id_field`
  and `companions.comments` (all schema-required), plus the effective
  `identity.jira.{project,issue_type}` it verifies the fetched issue against.
- **A type that wants the tracker's parent link fetched declares a stage that reads it.** The fetch
  requests Jira's `parent`, and records its key as the task's `parent_key`, only for a type with a
  `pipeline.dimensions[].condition: { frontmatter_field: parent_key, prefix: "<PARENT-PROJECT->" }`
  (`Descriptor.condition_prefixes("parent_key")`; the initiative alignment dimension), and only for
  a parent carrying one of those prefixes that also matches `conventions.parent_key_patterns` —
  list the prefix's grammar there, or the REST fetch leaves the parent in Jira with a `Note:` on
  stderr and the MCP fallback's `frontmatter.py set` is refused by the schema. Never name the
  type's own key prefix in such a condition: a same-family `parent_key` means "split from" to
  `submit.py` and the run report, so the fetch leaves such a parent in Jira with a stderr note
  ("Parent field" in `types/README.md`). A type without the condition requests and writes exactly
  what it did before.
- **A type picks its results subtree.** `snapshot.results_subdir` names the type's subtree of
  the shared results repository (`<subdir>/<run>/` and `<subdir>/latest`; `''` is the root,
  grandfathered for `rfe`). Name it `<type>-<project lowercased>` (`initiative-rhaistrat`): the
  Jira project is part of the name so that a second deployment of the type against another
  project gets a subtree of its own. Gate 1 requires the field next to `prefix` /
  `report_prefix`, keeps non-empty values unique and refuses the reserved names `latest`,
  `test-data` and `test-run`; `clone_results_repo.py` reads it for every type named in
  `DATA_REPO_TYPES`, and the autofixer's push / restore scripts read it through
  `type_registry.py get` (`docs/snapshot-incremental-fetch.md` "Results repository layout").
- **Submit facts are read at import, for every type.** `submit.TYPE_CONFIGS` and
  `split_submit.SPLIT_CONFIG` read `identity.jira.{project,issue_type,key_prefixes}`,
  `identity.{id_field,local_prefix}`, `dirs.{tasks,reviews,originals}`,
  `display.{entity,entity_plural}`,
  `conventions.{type_label,label_prefix,comment_prefix,removed_context_preamble}`,
  `conventions.labels.{rubric_pass,feasibility}` (`alignment` optional), `index.enabled` and
  `snapshot.prefix` over every registered type when either module is imported (descriptor
  values; `main()` overlays the resolved type's effective `project`, `issue_type` and write
  prefix on its entry after `resolve` and `assert_registered_binding`, "Deployment binding
  override" below). Everything but
  the two label keys is schema-required, so a drop-in that omits `labels.rubric_pass` or
  `labels.feasibility` passes gate 1 and fails the import of `submit.py` with a `KeyError`
  naming the type and the field. `identity.jira.split_link_type` and
  `identity.jira.state_map.{approved,close_superseded}` are optional in the schema, so their
  absence is refused when it matters rather than at import: `split_submit.py` reads the link
  type and the close-superseded transition / resolution with a `None` default at import and
  refuses to split a parent of a type missing any of them before any scan or Jira call (exit 5,
  the systemic code, so `submit.py`'s split loop aborts instead of flagging every parent);
  because it recovers those two facts by the `(project, issue_type)` pair, two registered types
  sharing a pair fail its import with a `RegistryError` naming both. `submit.py` reads
  `state_map.approved` with a `None` default at startup and only `--auto-approve` requires it
  (a usage error naming the type and the field, before any scan or Jira call). A type without
  `approved` is label-only by design: the Initiative family omits it (AISDLC-206), so a passing
  Initiative is recorded as labels (`rubric_pass`, the feasibility and alignment labels), never
  transitioned (an `[Initiative Creator]` comment reports removed context or a needs-attention
  hold, not the pass itself), and the next station keys off the labels.
  Omit it when the tracker workflow has no status the tool should move a passing item to — a
  declared status the workflow cannot reach only turns `--auto-approve` into a skipped
  transition at run time. Copying `types/rfe/` keeps them all.
- **Frozen strings (R7).** `conventions.labels.rubric_pass`, `conventions.removed_context_preamble`
  and the `{key}-strategy.md` attachment convention are consumed downstream; change them only with
  a migration note.

### The classification block

The one block written for a reader rather than a script: `summary`, `driver`, `signals`,
`counter_signals`, `examples` ("Classification block" in [`types/README.md`](../types/README.md)).
Optional in the schema, required in practice for a type that lists the `create` stage: once any
registered type declares the block, and `rfe` and the `initiative` family (hence its member
`initiative-rhaistrat`) do, every create-stage type needs one. A member inherits the family's block,
appends its own `signals` (the digest lists them under `Member signals:` once the family has two
members; a member declaring none gets no such line) and may replace `examples`; declare
`display.entity` on the member you add (the create question's label and the `likely a <entity>`
sentence), or the digest labels it `<entity> (<project>)` — the shipped member's own spelling,
`Red Hat AI Initiative`, is an item of the enable checklist in
[`types/README.md`](../types/README.md). `classification --others <your type>` lists the
types outside your family only: a sibling filed under your project is a project misfile, not a
reclassify. Within the block `summary`, `signals` (at least one) and `examples` (one to five) are
required, `driver` and `counter_signals` optional. The generic create body classifies a free-text
idea against every installed type's block (stage 1, AISDLC-190): it reads
`python3 scripts/type_registry.py classification`, the digest of every create-stage type's block,
so your type takes part in the notice and the question as soon as it is registered; the review
agent reads `classification --others <your type>` (stage 2, AISDLC-191) and, when your
`prompts/review-rules.md` says the item reads as another type, flags it with
`needs_attention_source=classification`, a `likely a <entity>: …` reason and
`recommendation: reclassify` (held for a human: not revised, not split, not auto-approved,
label-only at submit), nothing more: write that condition — and the `reclassify` bullet of your
recommendation list — in your review rules from your `counter_signals` (the shipped rules are
the model), and name your `conventions.labels.type_confirmed` label so a human can confirm the
filing: the agent skips the check when the task's `original_labels` carry it, from the next
re-review on (a description edit, `--reprocess` or `/rfe-review <KEY>` from a workspace that
fetches the ticket afresh; a label change alone does not re-select an issue).
Write it after the template and the create guidance, from the same vocabulary: the summary is the
one sentence you would give a colleague who asks "is this an X or a Y"; `signals` are what an idea
of your type typically mentions (an escalation, an acceptance criterion, a quarter-long objective,
a parent Outcome), not keywords; `counter_signals` are what the sibling type would claim;
`examples` are one to five anonymized ideas, one line each, that a reader would file as your type
without hesitation (the eval dataset's titles are a good source). Gate 1 refuses an unknown key, a
missing required field, an empty `signals` list, more than five examples, a repeated or blank
phrase anywhere in the block, a signal another type also lists, and, once any registered type
carries the block, a type that lists the `create` stage without one.

### Adding a member of a family (how-to)

When the judgement already exists and only the Jira project differs — the same prompts, dimensions,
rubric, labels and thresholds, run against a second project with its own local ids and artifact
directories — do not copy the type: make it a member of a family ("Type families" in
[`types/README.md`](../types/README.md), design §3.2.2). The family is the descriptor that holds the
shared judgement (`abstract: true`; it is never listed, bound or run), each member is a concrete type
that `extends` it, and the registry merges the family under the member before anything reads it.

1. `mkdir types/<family>-<project lowercased>` (the directory name is the member's `type` and its
   `snapshot.results_subdir`) and write a `type.yaml` that carries `extends: <family>` plus what a
   member owns: the tracker's discriminator and key prefixes (`identity.jira.{project,key_prefixes}`;
   `identity.github.{repo,alias_prefix}`), `identity.local_prefix`, `identity.local_id_pattern`,
   `identity.id_field`, `dirs.{tasks,originals,reviews}`, `snapshot.results_subdir` equal to the
   member name and `eval.config` (one rendered config per type). Add `conventions.query_default`
   and `conventions.parent_key_patterns` when the project changes what they say, the rest of the
   eval facts a render needs — `eval.{dataset,mlflow_experiment}` when the member's differ from the
   family's; the quality judge and the run name of the generated config are the
   family's (`generate_eval_config.eval_stem`), so the `<family>_quality` threshold lives on the
   family, not on the member — and the poll/state/snapshot prefixes unless the family carries them
   (the reference family leaves them to its members; the shipped Initiative family carries them,
   inherited by its sole shipped member). The reference member is
   `tests/fixtures/type-families/brief-acme/type.yaml`, abridged here to the keys a member must own
   (the file itself adds the prefixes, the eval dataset and experiment, the query default, the
   parent-key patterns and one own signal):

   ```yaml
   schema_version: 1
   type: brief-acme
   extends: brief
   identity:
     jira: { project: ACME, key_prefixes: ["ACME-"] }
     local_prefix: "BRA-"
     local_id_pattern: '^BRA-\d+$'
     id_field: brief_acme_id
   dirs: { tasks: artifacts/brief-acme-tasks, originals: artifacts/brief-acme-originals, reviews: artifacts/brief-acme-reviews }
   snapshot: { prefix: brief-acme-snapshot-, report_prefix: brief-acme-run-, results_subdir: brief-acme }
   ```

   The same shape on the shipped family: `tests/fixtures/type-members/initiative-hooli/type.yaml`
   is a second member of `initiative`, bound to the fictional HOOLI project and kept in the test
   tree — a registry root of its own, never under `types/`, loaded beside `types/` (where its
   family lives) by the tests and by nothing shipped:

   ```bash
   python3 scripts/type_registry.py --root types --extra-roots tests/fixtures/type-members families
   # initiative: initiative-hooli initiative-rhaistrat
   python3 scripts/validate_types.py --extra-roots tests/fixtures/type-members --no-eval-sync
   # OK: 3 type(s) valid: rfe, initiative-hooli, initiative-rhaistrat; 1 family(ies) checked: initiative
   python3 scripts/type_registry.py --root types --extra-roots tests/fixtures/type-members resolve --type initiative
   # exit 3: TYPE AMBIGUOUS: initiative-hooli, initiative-rhaistrat - pass --type
   python3 scripts/type_registry.py --root types --extra-roots tests/fixtures/type-members resolve --type initiative-hooli
   # TYPE RESOLVED: initiative-hooli (--type)
   ```

   Its one file is the whole list of what a second member of a shipped family owns: the HOOLI
   binding (`identity.jira: { project: HOOLI, key_prefixes: ["HOOLI-"] }`), `INITH-` local ids and
   the `initiative_hooli_id` field, the three `artifacts/initiative-hooli*` directories,
   `results_subdir: initiative-hooli`, and the four prefixes the shipped member inherits from the
   family and a second member must own — `pipeline.{poll_prefix,state_prefix}` and
   `snapshot.{prefix,report_prefix}`, all `initiative-hooli-…`. Its Outcomes live in its own
   project, as RHAISTRAT's do, so `conventions.parent_key_patterns` is `['HOOLI-\d+', 'INITH-\d+']`
   (the write prefix is in the list) and the `alignment` dimension is overridden by name with
   `condition: { prefix: "HOOLI-" }` and a `skip_stub.reason` naming the project; the launch block
   renders `PARENT_KEY_PREFIX=HOOLI-` and `DIMENSION_ALIGNMENT_CONDITION=parent_key startswith
   HOOLI-` from them. It shows every override kind a member uses: `display` (`Hooli Initiative`,
   the member question's label — the shipped member's stays the derived `Initiative (RHAISTRAT)`),
   two own `classification.signals` (appended after the family's six; the digest lists them under
   `Member signals:`), a replaced `counter_signals` list (the family's four restated plus one
   domain counter-signal — a member list replaces the family's whole, so the shape counter-signals
   are restated to be kept), a replaced `examples` list (one line), the `alignment` dimension
   merged by name and a replaced `pipeline.context_sources` list (both sources restated,
   `--type initiative-hooli` in the rubric bootstrap). Its `eval.config` names
   `eval-initiative.yaml` as an existence stand-in, so the sync gate is off for it as for every
   fixture — the same `validate_types.py` run without `--no-eval-sync` reports exactly one
   finding, `ERROR initiative-hooli: eval config eval-initiative.yaml is out of date …` — whereas
   a shipped member's config is generated and checked. `tests/conftest.py` seeds the tracker
   emulator with the HOOLI project (Initiatives and their Outcomes, a workflow without an
   `Approved` status and the global `Close` a split's parent closure needs), which is what the
   member's integration tests create, update, split and fetch against. The commands the root
   answers are in `tests/fixtures/type-members/README.md`; the member's pins are
   `tests/test_fixture_member.py`.

   A member whose Outcome family is another Jira project must list its own write prefix in
   `conventions.parent_key_patterns` beside the Outcome prefix and the local one (a `GLOBEX`-bound
   member with its Outcomes in `GLOBEXOUT` and `INITG-` local ids lists `['GLOBEXOUT-\d+',
   'GLOBEX-\d+', 'INITG-\d+']`): the task schema's `parent_key` grammar is `^(a|b|c)$` over that
   list (`artifact_utils.SCHEMAS`) and a split child's `parent_key` is its parent's key in the
   member's own project, so without the write prefix every child of a Jira-keyed parent fails the
   `<member>-task` schema and the split cannot submit it; only the alignment `condition.prefix`
   decides what arms the dimension. A member whose Outcomes live in its own project (RHAISTRAT,
   HOOLI) satisfies it with one pattern. The brief fixture members list their Outcome and local
   patterns only — they never submit — and gate 1 has no rule for it.

2. Override by key, not by file. What a member typically overrides: a dimension's `condition.prefix`
   and `skip_stub` (a same-name `pipeline.dimensions` entry merges into the family's and keeps its
   `prompt`, `blocking` and `frontmatter_field`), its own `classification.signals` (appended after
   the family's), `examples` (a list: it replaces the family's) and `display.entity` (its label in
   the member question), one label under `conventions.labels` (a mapping: the rest stay
   inherited). Everything else is inherited: the
   typed files (`types/<family>/...` paths resolve from the family's directory, wherever its root
   lives), the rubric pin, the schema facts, the eval prose (`types/<family>/eval/` serves a member
   with no `eval/` directory of its own) and — when the family declares them — the poll/state
   prefixes and the snapshot prefixes (the reference family does not; the shipped Initiative family
   does, and its sole shipped member inherits them). A second member gives those their own values: the cross-type
   rules keep the prefixes, `results_subdir` and every `dirs.*` value unique and allow one member
   per project. A file placed under `types/<member>/` is read only when a descriptor key names it.

3. Check it: `python3 scripts/validate_types.py` (the OK line lists the members and ends with
   `; 1 family(ies) checked: <family>`; a member missing an own key reads `ERROR <member>:
   dirs.tasks: a member of family '<family>' declares its own value ...`),
   `python3 scripts/type_registry.py show <member>` (the merged descriptor, `extends` kept),
   `python3 scripts/type_registry.py launch-vars <member> review` (the block the generic skills
   render — `TYPE`, `POLL_PREFIX`, `STATE_PREFIX`, the inherited prompt paths) and
   `python3 scripts/generate_eval_config.py --type <member>` (the committed config, rendered from
   the family's fragment when the member has none). Then run the pipeline with `--type <member>`.
   The family name is accepted everywhere a type name is handed in while the family has exactly one
   member (`canonical()`: every script's `--type`, `resolve`, `validate_types.py --verify --type`,
   `generate_eval_config.py --type`, a workspace `bindings:` key, `bootstrap.sh --type`,
   `frontmatter.py --schema-type <family>-<kind>`; the `get` / `binding` / `launch-vars` CLI adds a
   stderr note naming the member) — never in a stored `type:`, which the readers compare as written
   (AISDLC-856). With two or more members `resolve` takes it as a scope: the run is narrowed to the
   members and a `--project <KEY>`, a key in a member's project, a `--parent` or batch `parent_key`
   in a member's parent-key family, or a `--jql` `project` clause picks the member — nothing
   deciding is the ambiguous verdict (exit 3); `parse_type_arg` (the three gates) accepts it only
   beside `--project <KEY>` and otherwise exits 2 naming the members and the flag; every other
   boundary still needs one concrete type — the `canonical()` paths (`get` / `binding` /
   `launch-vars`, `--verify --type`) refuse it naming the members, the argparse converter, the eval
   generator, a workspace `bindings:` key and `bootstrap.sh --type` answer with the registered
   list; the stored-name readers compare as written, so a stored family name is reported against
   the expected member. The family itself is never runnable, so
   `/rfe-review --type <family> <KEY>` runs the member the key names, `/rfe-create --type <family>
   <idea>` reads the idea against the members and asks once, and a headless run with no deciding
   signal stops with exit 3. New artifacts and run reports carry the member's name either way.

For a family that lands under `types/`: `scripts/bootstrap.sh` reads the type through the registry
and, without Python, through the shipped root (`registered_types_from_root`, which a drop-in root
never reaches — it needs the registry, as before): a family directory (`abstract: true`) is skipped,
a family name resolves to its sole member, and a member without `rubric:` lines of its own is read
through its `extends:` family (`rubric_field_from_root`); the rubric path and the scorer agent it
checks after the clone are every type's own `pipeline.rubric.path` / `pipeline.scorer_agent`. The
state-file tables (`check_review_progress._FAST_POLL_CONFIGS`,
`tmp/<state_prefix>{review,split,speedrun}-config.yaml`, and `check_autofix_complete._TYPE_CONFIG`,
`tmp/<state_prefix>speedrun-all-ids.txt`) derive from `pipeline.state_prefix`, so an own prefix on a
member is followed automatically.

### Gates checklist

A new type is done when every gate below passes; `make lint` runs all of them (and CI runs
`make lint`). Run each one on its own while you work: the failure output names the type and the
field.

- [ ] **Descriptor lint** — `python3 scripts/validate_types.py` (gate 1; add
  `--extra-roots <dir>` for a drop-in root, `--verify --type <name>` for a one-line verdict on one
  type, without the eval gate the pipeline does not need).
  - Passes with `OK: <n> type(s) valid: rfe, initiative-rhaistrat, <name>; 1 family(ies) checked:
    initiative` (add your family to the tail when it has one) — members only, a family is never a
    type; a family's own finding reads `ERROR <family>: ...` (kept by `--verify --type <member>`
    for each of its members).
  - Fails with one `ERROR <type>: <message>` line per finding, `*` in place of the type for a
    cross-type finding, then a `validate_types: <n> finding(s) across <m> type(s)` summary on
    stderr and exit 1. A copy of `types/rfe/` with only `type:` changed prints, among others,
    `ERROR *: duplicate effective binding (jira, RHAIRFE, Feature Request) shared by types: demo, rfe`,
    `ERROR *: duplicate identity.local_prefix 'RFE-' shared by types: demo, rfe` and
    `ERROR *: pipeline.poll_prefix is empty for type 'demo' (an empty prefix is grandfathered for type 'rfe' only)`.
  - Fix: a per-type finding names the dotted key to set or the file to create; a cross-type
    finding names the value your type shares with another — give your type its own (binding,
    `local_prefix`, `local_id_pattern`, `id_field`, poll / state / snapshot / report prefixes,
    `results_subdir`), as "Lint gates" in [`types/README.md`](../types/README.md) lists.
  - A `classification` finding names the phrase: reword it so each type's signals are its
    own, keep a phrase on one side only, and give every type with a `create` stage a block once
    one type has it.
- [ ] **Set `org`** — the owning org's identifier (`^[a-z][a-z0-9-]{0,63}$`; `rhai` is Red Hat AI's),
  on the type or on its family. The telemetry bundler records it as `usage.json` `org`
  ("Owning org (`org`)" in [`types/README.md`](../types/README.md)).
  - Fails, under the descriptor lint, with `ERROR <type>: org is required on concrete type
    '<type>': ...` when neither the type nor its family declares it.
- [ ] **No new literal key-prefix predicates** — `python3 scripts/lint_prefix_predicates.py`.
  - Passes with `OK: <n> file(s) scanned, <k> grandfathered occurrence(s) in <f> file(s) within
    baseline (prefixes: ...)`; the prefix list includes your type's prefixes as soon as it is
    registered.
  - Fails with `ERROR scripts/<file>.py: <n> literal prefix occurrence(s) in code, baseline <b>
    -- read the prefix from the type registry instead` (or `not in baseline`), followed by one
    `<path>:<line>:<col>: <prefix> in '<literal>' | <code>` line per occurrence, exit 1.
  - Fix: read the value from the registry (`Descriptor.get`, `key_prefixes`, `local_prefix`,
    `detect()`, `snapshot.prefix`) instead of spelling it. Never grow
    `tests/data/prefix_predicate_baseline.json`: it only shrinks.
- [ ] **Generated eval configs in sync** — `python3 scripts/generate_eval_config.py --check`.
  - Passes with one `<type>: <config> up to date` line per type.
  - Fails with `<type>: <config> is out of date` and the unified diff on stderr, then
    `generate_eval_config: <n> config(s) out of date; run python3 scripts/generate_eval_config.py
    and commit the result`, exit 1. A config that cannot be rendered at all (an unresolved
    placeholder, an unused fragment key, a threshold naming a judge the config does not define)
    is one `generate_eval_config: <reason>` line, exit 2.
  - Fix: never edit the config by hand; change `types/<name>/eval/fragment.yaml`, the
    descriptor or `eval/config/skeleton.yaml`, run
    `python3 scripts/generate_eval_config.py --type <name>` and commit the result. A copied
    `rfe_quality` threshold is renamed `<name>_quality`.
- [ ] **The pytest pins that read the registry** — `python3 -m pytest tests/test_user_guide_doc.py
  tests/test_readme_doc.py tests/test_type_registry_pins.py`. Each iterates `type_registry.load().names()`, so registering the type is enough to
  enrol it.
  - `tests/test_user_guide_doc.py` fails with `AssertionError: ('<name>', '<Display name>')`
    (then the Jira project, the issue type, `--type <name>`) when
    `docs/working-with-work-item-types.md` has no row for the type. Fix: add the type's row to
    the page's type table — display name, Jira project, Jira issue type, purpose, key and local id
    examples — and mention `--type <name>` on the page.
  - `tests/test_readme_doc.py` fails the same way when `README.md` does not name the type's
    display name, Jira project and `--type <name>`. Fix: add the type next to the others in the
    README's "Work Item Types" section and quick start.
  - `tests/test_type_registry_pins.py` fails with `<field>: descriptor projection <value> !=
    live <value> (<where>)` when a script that does not read the registry yet carries a per-type
    table without your type, or with a different value for it. Fix: add the type to that
    script's table with the descriptor's value in the same change (or move the script onto the
    registry, which deletes the pin); `<where>` names the file.

## Developing against a drop-in root

`RFE_CREATOR_EXTRA_TYPES` (`os.pathsep`-separated directories holding `<name>/type.yaml`) adds
roots after `types/`. The seam is development and test only: in a headless or CI run (any of
`RFE_CREATOR_HEADLESS`, `CI`, `GITHUB_ACTIONS` set) an entry is honoured only when its canonical
path is listed in `RFE_CREATOR_EXTRA_TYPES_ALLOWLIST` — a protected CI variable, the same trust
boundary as the binding override — and every other entry is dropped with one stderr line. Explicit
`--extra-roots` values are never gated. Drop-ins pass the same gates as shipped types. A drop-in root
may hold a member whose family lives under `types/` (one level of `extends`, across roots in that
direction only); a `types/` member may not depend on a drop-in family, and a family with its members
in one drop-in root loads as a unit.

Two fixture roots are the reference shapes. `tests/fixtures/type-families/` is a family with its
members in one root (`brief` with `brief-acme` and `brief-globex`), loadable alone (`python3
scripts/type_registry.py --root tests/fixtures/type-families list`) or beside `types/`;
`tests/fixtures/type-members/` is a member of the shipped `initiative` family (`initiative-hooli`),
loadable only beside `types/` (`--root types --extra-roots tests/fixtures/type-members`, "Adding a
member of a family" above) — alone, `--root tests/fixtures/type-members list` is `ERROR:
…/initiative-hooli/type.yaml: 'extends: initiative' names no registered type family (families:
(none))`. Each root's README lists the commands to run against it. Run them from the checkout
root: a missing root is an error (`ERROR: type root not found: <path>`), and in a headless run the
allowlist is mandatory — `CI=true RFE_CREATOR_EXTRA_TYPES=$PWD/tests/fixtures/type-members python3
scripts/type_registry.py list` prints the two shipped names after one stderr line (`type_registry:
headless/CI run — ignoring RFE_CREATOR_EXTRA_TYPES root(s) not in RFE_CREATOR_EXTRA_TYPES_ALLOWLIST:
…`) and three once `RFE_CREATOR_EXTRA_TYPES_ALLOWLIST=$PWD/tests/fixtures/type-members` is set
beside it; `--extra-roots` is never gated. The test suite strips both variables
(`tests/conftest.py`), so a root exported to play with the two-member ladder never reaches an
unrelated test module.

## Deployment binding override

`identity.<tracker>` is the default binding; three sources overlay it, highest precedence first:
`RFE_CREATOR_BINDING_<TYPE>_{PROJECT,ISSUE_TYPE,LOCAL_PREFIX}` (env — the only source a headless
or CI run honours), the bare `JIRA_PROJECT` / `JIRA_ISSUE_TYPE` shorthand (applied by `resolve` to
the resolved type only — a `resolve`-CLI verdict: every writer refuses a shorthand-sourced binding
with one `Error:` line, because the artifact layer does not read it), and the `bindings:` block of a
workspace `rfe-creator.yaml` (read only from an explicit `--workspace-root`, honoured in interactive
runs of the `resolve` and `launch-vars` CLI only, never by a writer). `python3
scripts/type_registry.py binding <type>` shows the effective value (env and descriptor; the
shorthand and the workspace file are resolve-time sources; `overrides` and a re-rendered
`local_id_pattern` are printed only when something is overridden, so the zero-override output is
the PR-1 output). An overridden `local_prefix`
re-renders the effective `local_id_pattern` (D13) and is a hard error when the descriptor pattern
does not start with `^` + the descriptor prefix. The full rule set, including the trust boundary
for headless and CI runs and the ownership check before a tracker write, is in
[`types/README.md`](../types/README.md) "Deployment binding override" and "Effective binding in
the writers".

### The workspace file (the user path)

A user who works on one project puts one file next to `artifacts/` in the working directory and
runs every skill — `/rfe-create`, `/rfe-review`, `/rfe-submit` and the rest — without `--type` or
`--project`:

```yaml
# rfe-creator.yaml
default_type: initiative            # or a member name, once a family has a second member
bindings:
  rfe:
    jira: { project: KONFLUX, issue_type: Feature Request }
```

Each generic skill's Step 0 passes `--workspace-root .` to `resolve` and to `launch-vars`. In an
interactive run `default_type` is the `workspace default` rung — below every explicit signal,
above the legacy `rfe` default — and the first line names it (`TYPE RESOLVED:
initiative-rhaistrat (workspace default)`); an explicit `--type`, id, `--project`, `--parent` or
JQL project wins without an error, a family name scopes the run exactly as `--type <family>`
does, and a name no type is registered under is one `ERROR:` line before anything is written.
`bindings` reach the writers through the launch block: `PROJECT=` renders the effective project and
`BINDING_ENV=` the typed assignments (`RFE_CREATOR_BINDING_RFE_PROJECT=KONFLUX
RFE_CREATOR_BINDING_RFE_ISSUE_TYPE='Feature Request'`), which an interactive skill writes before
every `python3 scripts/` command after Step 0, so `submit.py` creates under `KONFLUX`. Exporting the
same variables in your shell empties `BINDING_ENV`, keeps every command text literal (the allow
rules match it) and reaches the agents a skill launches. The non-interactive `rfe-auto-fix`, and
`rfe-speedrun`, which invokes it, never prefix a command: a non-empty `BINDING_ENV` stops them at
Step 0 and names the assignments to export; the dispatcher's own launch blocks then render against
an environment that covers the file, so their `BINDING_ENV` is empty.

Headless and CI runs ignore the file, with one stderr line (`type_registry: headless/CI run —
ignoring the workspace bindings file …`), and honour only the environment twins:
`RFE_CREATOR_DEFAULT_TYPE` for the default type (read by the `resolve` CLI of Step 0; an entry
script run without `--type` keeps the legacy default) and the `RFE_CREATOR_BINDING_<TYPE>_*`
variables below for the project. Re-binding a
member of a type family to another project through `bindings:` is the wrong tool for a second
project of that family: add a member descriptor ("Adding a member of a family") and name it
in `default_type`.

```bash
python3 scripts/type_registry.py resolve --workspace-root .                 # TYPE RESOLVED: initiative-rhaistrat (workspace default)
python3 scripts/type_registry.py launch-vars rfe submit --workspace-root .  # PROJECT=KONFLUX, BINDING_ENV=RFE_CREATOR_BINDING_RFE_PROJECT=KONFLUX ...
```

### Pointing a type at another project (how-to)

To run the `rfe` pipeline against, say, a `KONFLUX` project, set the type-scoped variables —
`<TYPE>` is the type name upper-cased with non-alphanumerics mapped to `_` — as protected CI
variables for a headless run, or in the shell for a local one. Nothing is required: an unset
variable means the descriptor value.

```bash
export RFE_CREATOR_BINDING_RFE_PROJECT=KONFLUX                # the tracker project key
export RFE_CREATOR_BINDING_RFE_ISSUE_TYPE="Feature Request"   # only when it differs from the descriptor
```

Set the typed variables, never the bare `JIRA_PROJECT` / `JIRA_ISSUE_TYPE` shorthand: the writers
refuse a shorthand-sourced binding (`Error: JIRA_PROJECT / JIRA_ISSUE_TYPE shorthand is not honoured
by the artifact layer; set RFE_CREATOR_BINDING_RFE_PROJECT / _ISSUE_TYPE instead`) because the
artifact id grammar and the rename guard do not read it. `RFE_CREATOR_BINDING_RFE_LOCAL_PREFIX` is
not a deployment knob yet: the registry honours it (`binding()`, `candidates()`, `owns_effective()`),
but the artifact id grammar and the rename guard's local-id check stay the descriptor's until the
grammar reads `binding()["local_id_pattern"]` (D6 deferred).

What changes — and nothing else: judgement content, `dirs`, schemas, rubric and eval are never
overridable, and every other type keeps its own binding.

- **Fetch and JQL checks** compare against `(KONFLUX, Feature Request)`: `fetch_issue.py
  --fetch-all` writes a `KONFLUX-N` issue into the rfe layout (`artifacts/rfe-tasks/KONFLUX-N.md`
  with `type: rfe` and `tracker_ref: KONFLUX-N`, plus the original and the comments companion),
  `snapshot_fetch.py` / `bootstrap_snapshot.py` accept a `project = KONFLUX` JQL and refuse one
  naming `RHAIRFE`.
- **Writes** (`submit.py`, `split_submit.py`) create under `KONFLUX` with the effective issue
  type, treat a task as an existing issue when its `tracker_ref` starts with `KONFLUX-` — or
  `RHAIRFE-`, the descriptor prefix kept as a read prefix: an item submitted before the override
  is still updated in place, its `(RHAIRFE, Feature Request)` pair being accepted by the
  pre-update check for a key that carries the descriptor prefix (`Descriptor.accepted_pairs`;
  `check_conflicts.py`, which only reads and reports, applies the same ownership rule and the
  same check ahead of a submit), while a `KONFLUX-N` whose issue type is not the binding's is
  skipped — split a parent only after the same check on it, rename a submitted draft to
  `KONFLUX-N`, use `KONFLUX-DRY` as the dry-run key and record the effective binding in the run
  report (`binding: {tracker: jira, project: KONFLUX, issue_type: Feature Request, source: env}`).
- **Artifacts**: the `rfe-task` / `rfe-review` id grammar admits `KONFLUX-\d+` next to `RFE-\d+`
  and `RHAIRFE-\d+` (`artifact_utils.SCHEMAS`, built from the environment at import — export the
  variables once, so `frontmatter.py` sees what the script that spawns it sees), and so does the
  `parent_key` grammar (`Descriptor.parent_key_pattern_effective`, applied by the task schema and
  by `validate_batch_input.py`), so the children of a fetched `KONFLUX-N` validate and can be split.
- An override that selects the pair another registered type owns (`RHAISTRAT` / `Initiative` for
  `rfe`) is refused by every entry script before any access, and so are a value that fails the
  grammar (`lower` is not a project key) and the bare `JIRA_PROJECT` / `JIRA_ISSUE_TYPE`
  shorthand: one `Error:` line, non-zero exit.

Verify before the first real run:

```bash
python3 scripts/type_registry.py binding rfe            # project: KONFLUX, key_prefixes: [KONFLUX-, RHAIRFE-], source: env, overrides: [project]
python3 scripts/type_registry.py resolve --type rfe     # TYPE RESOLVED: rfe (--type; binding override project=KONFLUX)
python3 scripts/type_registry.py candidates KONFLUX-12  # key_prefix: rfe  (without the override: tracker_grammar (provisional): rfe initiative-rhaistrat)
python3 scripts/submit.py --dry-run --type rfe          # the same resolve line on stderr, then the plan against KONFLUX; no tracker write
```

Unset the variables and the same commands print the descriptor values (`source: descriptor`, no
resolve clause) and the dry-run plan of a stock deployment, byte for byte.

## Resolution

`python3 scripts/type_registry.py resolve [--type T] [--project KEY] [--parent KEY ...] [--jql QUERY]
[--batch FILE] [--artifact PATH] [--headless] [--workspace-root DIR] [--json] [ID ...]` decides the
type of a run and prints `TYPE RESOLVED: <type> (<rung>[; binding override project=...])`. Rungs:
`--type` (a family with two or more members narrows the run to its members) > `--project` > batch
mapping `type:` (and its optional `project:`) > deterministic signals (artifact frontmatter `type:`,
the artifact's directory, id grammar through `candidates()` over effective bindings — with the Jira
key grammar as a provisional last rung — the parent key against `parent_key_pattern_effective`, the
JQL's positive `project` clause) > the workspace default (`RFE_CREATOR_DEFAULT_TYPE`, else — in an
interactive run — the `default_type:` of the `--workspace-root` `rfe-creator.yaml`; "The workspace
file" above) > the legacy `rfe` default. An unknown type, a `--type` disagreeing
with the batch `type:` (D1), a per-item `type` key (D2) and conflicting deterministic signals exit 1
with an `ERROR:` line; an ambiguous run exits 3 (`TYPE AMBIGUOUS: rfe, initiative-rhaistrat - pass
--type` interactively, an `ERROR:` line when headless; a type family named by `--type` whose member
nothing decided takes the same exit, its headless line naming `--type <member> or --project <KEY>`).
A batch file is either the legacy bare list (the type is `--type`, else `rfe`) or
`{type: <t>, items: [...]}` with an optional `project: <KEY>`; `validate_batch_input.py` and
`next_rfe_id.py --from-batch` accept both through `type_registry.read_batch` — read once as
`(type, project, items)`, then `resolve(..., batch_items=,
items_are_ids=False, binding=False)`: string items are entries, not ids, and the binding is not
evaluated — and print the resolve line on stderr only for a non-default rung (`types/README.md`
"Batch input forms"). Headless is `is_headless(env, flag)`: `RFE_CREATOR_HEADLESS` (the
headless pipeline exports it), `CI` or `GITHUB_ACTIONS`, or `--headless` — which also gates the
`RFE_CREATOR_EXTRA_TYPES` seam and the workspace file for that run (`load(headless=True)`). A drop-in type takes part
in every rung automatically: its `local_id_pattern`, `key_prefixes`, `local_prefix` and `dirs` are
the signals, and its Jira binding makes it a provisional candidate for any Jira-shaped key. The rung
table, the workspace file format and the shorthand scope are in
[`types/README.md`](../types/README.md) "Resolution".

New artifacts are self-describing: the writers that mint them append `type: <t>` (and, once an
artifact refers to a tracker issue, `tracker_ref: <key>`), so a drop-in type's artifacts take the
frontmatter rung without any id-grammar work. Which writers stamp which field, the no-back-fill rule
(D7), the review stamping by `verify_phase` (D8) and how readers fall back for pre-migration artifacts
are in [`types/README.md`](../types/README.md) "Self-describing artifacts".

Fetches verify against the effective binding before they write: `fetch_issue.py --fetch-all
--type <t>` compares the issue's `(project, issuetype)` with `binding()` and on a mismatch writes
nothing and exits non-zero (headless: the `fetch_failed` error-stub path; interactive: the stderr
line names the `--type` to re-run with; an override that binds the type to another registered
type's pair is refused before the fetch), `snapshot_fetch.py` refuses a `--jql` whose positive
`project` / `issuetype` (or `type`) clauses — `= X`, or any member of `in (X, Y)`; a `NOT`-negated
clause is not read — name a key or type other than it (a project given by name or id is left to
Jira), `bootstrap_snapshot.py` runs the same check over its own JQL positional and refuses a run
report whose `type:` is not `--type` (a report without one is read as today). A drop-in type gets
all of these checks from its `identity.jira` block with nothing to write
([`types/README.md`](../types/README.md) "Fetch verification").
