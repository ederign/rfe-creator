# Evaluation — rfe-speedrun

Automated evaluation of the `rfe-speedrun` pipeline using the [agent-eval-harness](https://github.com/fullsend-ai/agent-eval-harness).

## Quick Start

### Setup

Slash commands below (`/eval-setup`, `/eval-run`, etc.) require the [agent-eval-harness](https://github.com/fullsend-ai/agent-eval-harness) to be installed.

```bash
# Install dependencies and configure environment
/eval-setup
```

### Before an eval run

Every case workspace links this checkout's `.context`, and nothing is re-vendored through that link. After upgrading the plugin or bumping `pipeline.rubric.ref`, run these once in the checkout:

```bash
bash scripts/bootstrap.sh --type rfe          # and --type initiative-rhaistrat for the Initiative eval
bash scripts/fetch-architecture-context.sh
```

Otherwise every case stops at its bootstrap ("refusing to replace the vendored tree through it") or runs on the architecture context the checkout already holds. Through a link only a full-SHA pin is served: a branch, tag or abbreviated `ASSESS_RFE_REF` fails in every case, so set it to the full commit in `.context/assess-rfe.commit` or run from the checkout.

### Run an evaluation

```bash
# Run with Opus
/eval-run --model opus

# Run with Sonnet (subagents also on Sonnet)
/eval-run --model sonnet --subagent-model sonnet

# Compare against a previous run
/eval-run --model opus --baseline <previous-run-id>

# Run a subset of cases for faster iteration
/eval-run --model opus --case autoscaling

# Put an open-weights model under test through OpenRouter (see below)
/eval-run --config eval-profiles/openrouter-glm-5.2.yaml
```

### Review results

Each run produces:
- `eval/runs/<run-id>/report.html` — HTML report with scoring summary, per-case details, and baseline diff
- `eval/runs/<run-id>/summary.yaml` — machine-readable scores
- `eval/runs/<run-id>/stdout.log` — full execution trace

## How it works

The evaluation runs the `rfe-speedrun` skill headlessly against 29 test cases: 20 derived from real RHAIRFE Jira issues, 6 deliberately weak drafts, 2 classification cases and 1 attention case (see [Weak-draft cases](#weak-draft-cases) and [Attention case](#attention-case)). Each test case provides a problem statement (prompt + clarifying context), and the pipeline creates, reviews, auto-fixes, and (dry-run) submits RFEs.

### How it was generated

`/eval-analyze` recursively read the speedrun skill chain (speedrun -> create, auto-fix, review, split, submit, assess-rfe; today `rfe-speedrun` and the `rfe-*` skills) and generated the first `eval.yaml` with dataset schema, output descriptions, and suggested judges. The configuration and judges were then iteratively refined through multiple eval runs across Opus and Sonnet.

### Configuration

- **`eval.yaml`** — defines the skill, dataset, outputs, judges, and thresholds. **Generated** —
  do not edit it by hand: `python3 scripts/generate_eval_config.py` renders it from
  `eval/config/skeleton.yaml` (the shared structure, every check and the shared judge prose),
  `types/rfe/eval/fragment.yaml` (the RFE-specific prose) and `types/rfe/type.yaml` (identity,
  directories, score fields and the authoritative thresholds). Change those and regenerate;
  `--check` (part of `make lint` and CI) fails with the diff when the committed file is stale.
- **`types/rfe/eval/pairwise-judge.md`** — prompt for blind A/B comparison across runs.

### Dataset

`eval/dataset/cases/` contains 29 test cases, each with:

| File | Purpose |
|------|---------|
| `input.yaml` | Skill input: `prompt`, `priority`, `clarifying_context` |
| `annotations.yaml` | Expected scores, feasibility/recommendation expectations, test tags; optionally `expected_needs_attention` and `expected_needs_attention_reason` (a regex the final review's attention reason must match). `expected_scores`, `expected_pass` and `expected_recommendation` describe the first review and are graded by `first_review_expectation` (see its row under Judges): the weak drafts set `revise`, the misfiled case (`case-027`) sets `reclassify`, whose review is held and so coincides with the final one |

Input files contain only the fields the skill needs in batch Mode A — no Jira keys or existing RFE content.

#### Weak-draft cases

Cases `case-021` through `case-026` are deliberately weak drafts (`difficulty: hard`) that the pipeline is expected to auto-revise. Their `annotations.yaml` carries `tags: [weak-draft, revision-expected, <mode>]`, where `<mode>` names the flaw the draft carries. Only `revision-expected` has judge semantics: the `revision_coverage` check fails a case tagged with it unless its RFE shows revision evidence. Any one of eight signals counts:

1. `auto_revised: true` in the review frontmatter (or the legacy `revised: true`)
2. `before_score != score`
3. `before_scores != scores` (per-criterion breakdown moved)
4. an `rfe-originals/` body that differs from the current task body (whitespace-normalised)
5. a removed-context companion (`{id}-removed-context.yaml` or `.md`)
6. a leftover `{id}-review-state.json` (a re-review cycle ran)
7. the shared run report recording a revision for the item (`revision_cycles > 0`, `auto_revised: true`, or `before_score != after_score`)
8. a non-empty Revision History section (anything other than the template's `none` placeholder or a decorated variant of it such as "None (first pass)." or "No revisions yet")

Without these cases every draft passed first review at 8-10, so the revise/reassess path was never exercised: `revision_quality` scored the decision not to revise 4-5 and `revision_flag_consistency` passed vacuously.

The judge also carries a run-level rule: in a multi-item run every case fails when neither it nor the shared run report shows a single revised item, so a run that never entered the revise path is loud rather than vacuously green. The rule fires only when the run holds a `revision-expected` case. The run's cases are the entries of the `case_order.yaml` the harness copies into the run in batch mode, together with the directories next to the case's in the run (`cases/`), so a case that left no artifact still counts; their tags are read from the dataset the judge is configured with (`arguments.dataset_dir`, rendered from the type's `eval.dataset`). Quick mode's first two cases, a `--cases` subset and a Jira-sourced batch hold no tagged case, and such a run proves nothing about the revise path by revising nothing, so there the tag alone decides, as in a single-item run. The first quick-mode run through the fullsend job (2026-11-04) scored 0.0 on this judge for that reason alone, every other check passing. When the dataset describes none of the run's cases (Jira-sourced cases live under `eval/jira-cases/`) or cannot be located, the rule is skipped the same way, and the message names the reason: a tagged case still fails on its own evidence, and the threshold arithmetic below breaches the gate on either shipped dataset once three of them fail. A sibling case without an `annotations.yaml` counts as untagged, as in the harness; one whose `annotations.yaml` exists but cannot be read or parsed (including invalid bytes) may be the tagged case, so the rule applies to a run with no revision and the message names the unreadable files, which makes a damaged dataset fail loudly instead of passing.

The `revision_coverage` threshold (`min_pass_rate: 0.92`) tolerates 2 failing cases out of 29: 4 of 6 weak drafts revised leaves 2 failing cases, 27/29 = 0.931 (pass); 3 of 6 leaves 3, 26/29 = 0.897 (fail). That 2-failure slack is shared by every way a case can fail this check:

- a weak draft the create step repairs on its own (passes first review, no revision);
- a weak draft the first review **rejects, splits or holds as `reclassify`** instead of revising. `scripts/filter_for_revision.py` never routes `reject`, `autorevise_reject`, `split` or `reclassify` recommendations into the revise path, so a correct reject, split or reclassify leaves no revision evidence; split children are not routed to any case directory in batch mode and count only towards run-level coverage via the report. Since 2026-11-17 a stage-2 classification flag co-sets `reclassify`, so a stage-2 false positive on a weak draft costs that draft its revision as well as a `classification_signal` precision miss (the flag is no longer advisory on the revise path);
- any case without a review file (`No review files to check`).

The 0.92 value was calibrated on two live 5-case runs on 2026-09-07 (claude-opus-4-6, `--dry-run`). The first authoring of the five drafts, which relied on rewording weaknesses (a mandated design, a chore framing, a vague ask, an internal requester), was repaired by the create step in 4 of 5 cases (first-pass scores 8-9, only the missing-WHY draft was revised). The second authoring added an in-character evidence anchor to each draft and 5 of 5 were revised (first-pass 5-8, every one failing on `why: 0`, three also on `not_a_task`, `what` or `right_sized`), all five passed re-review, and `revision_coverage` scored 1.0. Re-tune only if a future run shows a different distribution.

**Authoring a weak draft that survives the create step.** The creator and the reviser share a model and a rubric, so any weakness that can be fixed by rewording is fixed at create time and the draft passes first review. The only weakness that survives is one that needs information the input does not contain, stated plainly in the requester's voice: no customer has asked, no support case exists, no internal team should be listed as an affected customer, and the customer and business sections should stay honest rather than padded with generic segments. The assessor awards `why: 1` for any generic or internal segment, so the anchor must close every such route; it awards `why: 0` only when the draft names no beneficiaries and no justification at all.

**Cycle-2 coverage.** `case-026` (RFE) and initiative `case-021` were authored to pair an unfixable WHY with one fixable zero so that the re-review would still fail and reassess cycle 2 would launch a second revise agent. The 2026-09-21 calibration runs showed otherwise: `case-026` failed first review at 5/10 (WHY 0, `not_a_task` 0) and one revision took it to 9/10, the reviser padding WHY to 1 with a generic segment despite the draft's do-not-pad anchor; initiative `case-021` had its dictated stack opened by the create step, failed on WHY alone at 8/10 and passed at 9/10 after one revision. Both stay as ordinary `revision-expected` drafts, which is what `revision_coverage` needs; an "unfixable WHY" cannot be engineered reliably. Second-revision coverage comes from drafts whose first revision does not pass, and the same runs supplied it: RFE-024 reached cycle 2 in both rfe runs (Revise, Reassess, Re-review, Revise, Reassess, Re-review) and RFE-021 in one; INIT-012 reached cycle 2, stayed at 5/10 and was flagged at COLLECT (`COLLECT reconcile: restored=1 flagged=1`) — the first live proof of #194's second revision (AISDLC-45) and of the #192 flag path (AISDLC-33). The second launch is read from the run's transcript and the Revision History, not from a judge: `generate_run_report.py` sets `revision_cycles` to 1 only when `auto_revised` is true and the score moved, never higher, and a history entry count is not a stable signal (agents write one bullet per criterion, not per cycle).

#### Misfiled and ambiguous cases

`case-027` is an Initiative described as an RFE (a multi-quarter, three-team programme under an
Outcome, asked to be filed as an RFE) and `case-028` a genuinely ambiguous idea (one customer-facing
capability that touches four components). Their `annotations.yaml` carries `expected_classification`
(`initiative` and `none`); every other case carries `none` except the boundary cases `case-015`
and `case-017`, which straddle the RFE/Initiative boundary (a GA-readiness programme and a
cross-repository rename programme, both filed as RFEs) and carry a comment instead, so
`classification_signal` does not check them. An unannotated case counts as a pass, so the
threshold's slack is spent on the checked cases only, and the check measures precision over the
rest of the dataset as well (AISDLC-192). The two cases exercise stage 2 of
classification (AISDLC-191); stage 1 (the create body's notice or question) never runs in these
headless runs, which the same check asserts.

Since 2026-11-17 the misfiled case's final review recommends `reclassify` (its
`expected_recommendation: reclassify` is graded by `first_review_expectation`): the item is neither split nor revised, keeps
its flag and source, and reaches submit as a label-only item held for a human (needs-attention label
and comment, no rubric-pass label, not auto-approved). `recommendation_consistency` (1.0) pins the
co-setting both ways — a classification flag without `reclassify`, or `reclassify` without the flag,
fails the run — and `classification_signal` counts a bare `reclassify` as a flag, so `case-028` must
carry neither. The cost: a stage-2 false positive on a weak draft (`case-021` to `case-026`, all
`expected_classification: none`) now fails `classification_signal` and loses that draft's revision
(one of `revision_coverage`'s two allowed failures).

#### Attention case

`case-029` is a well-formed need filed under a title that does not describe it, with a draft note
("Confirm the exact hero-model list before submission.") left in the text, both anchored in the
requester's voice so the create step keeps them. The body passes the rubric, so nothing in the
scores says anything is wrong; the review rules want `needs_attention` set with the mismatch as the
reason, a concern the review records that the scores do not reflect. The case pins the recall of
that path through `needs_attention_expectation` (1.0), which until then checked an expected `true`
only on the misfiled Initiative (`case-027`, source `classification`). It comes from RHAIRFE-3899 on
2026-11-12 (issue #299): the production reviewer wrote the mismatch into its feedback and strategy
notes and still set the flag false, while the parallel dry run of the same slot flagged it.

### Judges

| Judge | Type | What it checks |
|-------|------|----------------|
| `files_exist` | check | Task + review files produced |
| `frontmatter_valid` | check | YAML schema, score ranges, pass logic consistency |
| `run_report_exists` | check | Auto-fix YAML run report with required fields |
| `recommendation_consistency` | check | pass/fail aligns with recommendation, infeasible != submit, a classification flag and `reclassify` imply each other (the misfiled item is held: neither split nor revised, whatever its scores) |
| `revision_flag_consistency` | check | `auto_revised` agrees with revision evidence (state file, history, moved score, removed-context) |
| `revision_coverage` | check | Revise path exercised: `revision-expected` cases were revised; every case fails when a multi-item run holding a tagged case revised nothing (single-item runs, and runs without a tagged case such as quick mode: tag alone decides) |
| `classification_signal` | check | Stage 2 of classification (AISDLC-191): the final review's misfiled-item flag matches `expected_classification` (`none`: no review may carry one; a type: one must, naming that type); a `pass --type to override` notice in stdout fails the case (stage 1 never runs headless); a bare `reclassify` counts as a flag; the 0.92 threshold binds precision, the misfiled case's recall is pinned by `needs_attention_expectation` at 1.0, which accepts only the classification flag naming the expected type there, and its recommendation by `recommendation_consistency` (1.0) |
| `needs_attention_expectation` | check | The final review's `needs_attention` matches `expected_needs_attention` (the flag at the end of the run); a classification-only flag does not count against an expected `false`; on a case whose `expected_classification` names a type, only the flag naming that type satisfies an expected `true`; the optional `expected_needs_attention_reason` (a regex, case-insensitive search) additionally requires the flag's `needs_attention_reason` to match it, so an unrelated flag does not satisfy the case, and a missing flag reports the created task's title; expected `true` on `case-027` (classification: the review is held as `reclassify`, never revised, so the flag is still there at the end of the run) and `case-029` (a concern the scores do not reflect, reason matching `title`) |
| `first_review_expectation` | check | The FIRST review matches the case's first-review labels: `expected_scores` (each 0-2 criterion exactly equal to `before_scores`; `score_tolerance` is not used, since on a 0-2 scale a tolerance of 1 fails only an opposite extreme), `expected_pass` and `expected_recommendation` (`split` is read from the review's `before_recommendation`, which `split_collect.py` writes before it rewrites a first-review `split` to `revise` (no-split, no status file or no children) and which re-reviews keep, so batch mode, where split children reach no case, grades it the same; `reject` and `submit` require no revision; an unknown label fails); on a `revision-expected` case `expected_pass: false` and `revise` are left to `revision_coverage`, so one miss is not counted twice; a revised review without `before_scores` fails as "first-review scores not recorded". No threshold and out of the reward (provisional until a baseline). Inside a Harbor trial no `annotations.yaml` travels with the task, so the check always reports "not checked" there; the labels bite on the local runner only |
| `pipeline_flow` | check | All three phases (create, auto-fix, submit) detected in stdout, no fatal tracebacks, no Phase 1 deletions |
| `architecture_context_used` | check | Every feasibility file's writer transcript read `.context/architecture-context`; the prose fallback applies only to runs without transcript capture |
| `rfe_quality` | LLM | RFE content quality, 0-2 per criterion (WHAT/WHY/HOW/task/scope), 0-10 total; WHY graded against the case input (an honest "no evidence" is not penalized; evidence neither the input nor the item's feasibility notes contain, a hedged example included, scores 0); shown only the task files and the item's feasibility notes, never the review's score table; an Archived split parent is ignored for its children, which are attributed to the case only in case mode; 3 samples, median; **provisional, no `min_mean`** until a baseline with the configured judge model (see [Scale change](#scale-change-and-baselines)) |
| `revision_quality` | LLM | Revision improvement + content preservation |
| `evidence_fidelity` | LLM | Diagnostic pass/fail: no customer, business number, quote or incident the input does not contain (the item's feasibility notes may source technical facts only; a hedged or illustrative example that names one is a claim; only `[NEEDS: ...]`/`TBD`-style placeholders are not). "Never invent evidence" is a rule of the revise prompts only: the create guidance asks for named customers, so a create-time draft that pads its WHY and passes first review fails here, which is why the judge has no threshold and stays out of the reward for now; shown only the task files and the item's feasibility notes |
| `self_score_calibration` | LLM | Diagnostic, no threshold, out of the reward: criteria (0-5) where the pipeline's own final scores match what its own assess rubric warrants (for WHY the rubric's evidence ladder, so an honest no-evidence item is warranted 0 here, unlike in the content judge); kept out of the quality judge, where grading it pushed optimized pipelines to lower their own scores |
| `pairwise` | LLM | Blind A/B comparison (only with `--baseline`) |

On a 33-case × 3-trial run of the current pipeline (2026-11-30, GLM 5.3 runner; 8 of the cases
carry an applicable label), `first_review_expectation` failed only on Initiative `case-005` (its
`split` label: the current pipeline submits the item unsplit, the follow-up target) and on RFE
`case-027` in the trials where the misfiled item was not held as `reclassify`. Initiative
`case-012` no longer carries a `revise` label: since #188 forwarded its requester context it
drafts at 7 and is not revised.

#### Reward

Both configs declare a `reward:` block for Harbor's per-case `reward.json`
(`agent_eval/harbor/reward.py`): the structural checks held at 1.0 (`files_exist`,
`frontmatter_valid`, `run_report_exists`, `recommendation_consistency`,
`revision_flag_consistency`, `needs_attention_expectation`, `pipeline_flow`) gate it, and it is
`0.75 × quality + 0.25 × revision_quality`, each normalized over its own `score_range`, with
`gate: false` so that no other pass/fail judge zeros it. Without the block the harness default
zeros the reward on ANY failed pass/fail judge, which would make the provisional
`first_review_expectation` and `evidence_fidelity` hard gates. A sampled judge whose samples
partly error keeps the median (`median_low`) of the samples that scored; a judge with no value
(it errored, or every sample did) leaves its name undefined and the case scores 0.0, as an
unscored trial. The provisional judges are not in the formula, so their failures and errors
never move it. `test_reward_behaviour` pins this against the harness's rules (checked on
agent-eval-harness 1.70.0). cap-evolve does not read this block:
its adapter composes its own reward.

#### Scale change and baselines

`rfe_quality` and `initiative_quality` were 1-5 holistic scores until the per-criterion judge;
they are 0-10 since. The metric keeps its name, and neither `summary.yaml` nor MLflow records a
score range, so a `--baseline` comparison across the change reads as a +4 gain (or, the other way
round, a false regression): quality means before it — the 2026-10-29 table below (4.385 /
4.462) and older runs — are on 1-5 and not comparable. Make the first post-merge run the new
baseline (or re-score a stored run's case dirs with the new config), and set the quality
`min_mean` from it.

#### Judge cost

Per case the LLM judges make 6 calls (quality ×3 samples, `revision_quality`, `evidence_fidelity`,
`self_score_calibration`; 2 before these judges): 174 calls for the 29 RFE cases, 138 for the 23
Initiatives. The quality and fidelity judges read only the task files and the feasibility notes
(about half the full `{{ outputs }}`); the other two read the full listing. On the Anthropic path
judge cost is reported unpriced, so it does not show in the report or in the workflow's "~$50
full / ~$5 quick" note, which counts the skill only; under `eval-profiles/openrouter.yaml` the
judges share the run's budget pool with the skill. `score.py judge --samples 1` drops the quality
judge to one call.

### Tool interception

During evaluation, PreToolUse hooks:
- **Auto-answer** `AskUserQuestion` prompts from test case context
- **Block Jira** interactions (the skill runs with `--dry-run`)

## Open-weights models through OpenRouter

The same eval can put an open-weights model (GLM, DeepSeek, Kimi, Qwen, …) under test
through [OpenRouter](https://openrouter.ai). The harness's direct transport
(agent-eval-harness ≥ 1.53.1; see its
[OpenRouter guide](https://fullsend-ai.github.io/agent-eval-harness/guides/openrouter/))
does the routing: no proxy to start, no hook, nothing to reconcile afterwards.

### Run

```bash
export OPENROUTER_API_KEY=sk-or-...        # the one variable the run needs: agent and judges

# The judges call Anthropic's Opus through OpenRouter too, so no Anthropic/Vertex credentials are needed.
/eval-run --config eval-profiles/openrouter-glm-5.2.yaml
/eval-run --config eval-profiles/openrouter-glm-5.2.yaml \
    --cases case-001-model-signature-verification-at-serving --no-llm-judges   # smoke test: one case, no judge, OpenRouter key only

# Any other model: the shared layer plus the two role flags
/eval-run --config eval-profiles/openrouter.yaml \
    --model openrouter:/moonshotai/kimi-k3 --subagent-model openrouter:/moonshotai/kimi-k3
```

`eval-profiles/` holds one profile per evaluated model (`openrouter-<model>.yaml`) over a
shared layer (`openrouter.yaml`) that itself `extends: ../eval.yaml`. A profile is a few
lines — the two roles, the timeout, the MLflow experiment, the extra permissions weaker
models need — so the dataset, the judges and the thresholds cannot drift from the Anthropic
baseline. The judges run on Anthropic's Opus through OpenRouter
(`openrouter:/anthropic/claude-opus-5.5`), priced inline, so one key covers the whole run and
the report's Judge Cost row is a real figure. They run two at a time with eight retries
(`providers.openrouter.judge` in the shared layer): a new OpenRouter account caps Opus 5.5 at
20 requests a minute, and the harness's default of four concurrent calls with three retries
can exhaust its retries inside one window. Anthropic also rejects a forced tool call
(`tool_choice` `tool`/`any`) for Opus 5.5 through OpenRouter: a harness without
[agent-eval-harness#250](https://github.com/fullsend-ai/agent-eval-harness/pull/250)
fails every LLM judge on this profile with a 400 instead of stepping down to `auto`.
Inspect a merged profile
with `python3 -m agent_eval.config --print eval-profiles/openrouter-glm-5.2.yaml` (harness
on `PYTHONPATH`); the run records the chain in `run_result.json` under
`eval_params.config_chain`.

### What the harness does

- Writes a per-run settings overlay that points Claude Code at OpenRouter with the key from
  `OPENROUTER_API_KEY`, blanks the Vertex/Bedrock switches the user settings force, and maps
  every model alias (the haiku slot and the subagents included) to the model under test. Do
  not put any of that in `execution.env`: the harness rejects it while a plan is active.
- Checks the provider pins against the public catalog before the first request (preflight)
  and audits the providers that actually served the run afterwards (`routing.violations`
  in `run_result.json`; a violation marks the run degraded). It does not apply the pins in
  flight: see [Provider pins](#provider-pins).
- Replaces Claude Code's Anthropic-priced estimate — 2 to 60 times the real charge for these
  models — with the cost OpenRouter reports per generation id (`cost_source:
  openrouter:generation`, `cost_confidence`; the estimate is kept as `cost_usd_estimate`).
  Runs before 2026-09-28 went through a local LiteLLM proxy and carry the reconciled figure
  in `real_cost.json` instead.

### Provider pins

The pins live once, in `eval.yaml` under `models.providers.openrouter.routing.models`
(rendered from `eval/config/skeleton.yaml`: edit the skeleton and regenerate). Entries are
keyed by the bare OpenRouter slug and `order` names provider *slugs*; the block is inert for
the Anthropic baseline. Claude Code cannot send routing in a request, so a pin is a
declared **set** the harness checks, not a request-time control:

| `routing.enforcement` | Needs | What happens to the pins |
|---|---|---|
| `audit` (default) | `OPENROUTER_API_KEY` | checked against the catalog before the first request, audited after the run. Not applied in flight: OpenRouter's own routing picks among every endpoint of the model, and each request served outside the set is a violation (`policy: strict` marks the run degraded). Only the account's ignored-providers setting or a `:variant` on the model id steers the request. |
| `key-guardrail` | `OPENROUTER_MANAGEMENT_KEY` as well | a per-run key limited to the pinned providers (as a set; `order` is not a priority) and to `budget.run_usd`, enforced server-side and revoked at run end; the agent never holds the operator key. The comparison-grade setting. |

`enforcement` and `policy` are switched in `eval-profiles/openrouter.yaml`, next to
`budget.run_usd`, never in the skeleton: `key-guardrail` is validated against `run_usd` at
load, and the base configs do not carry one.

Endpoints come and go (the 2026-09-28 port dropped WandB and moved Gemma to Crusoe for that
reason): re-verify a pin at `https://openrouter.ai/api/v1/models/<slug>/endpoints`
(quantization, tool support, status) before relying on it.

### Secrets and permissions

At `audit` the agent runs with the operator key: the harness puts it in the run's
settings env (`provider.key_exposed_to_agent: true` in `run_result.json`) and every Bash
command inherits it. Two consequences for this profile:

- Use a dedicated, credit-capped OpenRouter key for evals, or `key-guardrail`, which hands
  the agent a per-run key limited to the pinned providers and to `budget.run_usd` and
  revokes it at run end.
- The profile adds no Bash rule. Weaker models call the pipeline scripts by absolute
  workspace path, which no relative project rule matches, and a headless denial ends the
  run; the harness (≥ 1.53.1) adds an absolute-workspace twin to every relative script
  rule it carries over from `.claude/settings.json`, the same program on the same file
  and never a wildcard. A blanket `Bash(python3 *)` would only add an exfiltration
  transport for subagents (the orchestrator already holds unrestricted Bash through the
  skill's own `allowed-tools`). Anything that is not one of the project's scripts, such
  as a `python3 -c` one-liner, stays denied; a model that leans on those is denied, not
  the run.

`eval-profiles/openrouter-sandboxed.yaml` is the opt-in egress control: Claude Code's OS
sandbox around every Bash command with an empty network allow-list, the key scrubbed from
command environments, sandboxed commands auto-approved (even a `python3 -c` one-liner
runs, with no network and no key) and the bootstrap scripts skipped. Local runner on macOS only until the Harbor images ship
bubblewrap, and not yet exercised by a live run: the file header describes the smoke test
that promotes it to the default.

### Adding a model

1. Look up the slug and its endpoints, pick the providers (one quantization across the pinned
   set), add the entry to the skeleton's routing table and run
   `python3 scripts/generate_eval_config.py`.
2. Copy `eval-profiles/openrouter-glm-5.2.yaml` to `openrouter-<model>.yaml` and change the
   two role URIs. A `:nitro` / `:exacto` variant goes on the URI; the routing entry stays
   keyed by the bare slug.
3. `python3 -m agent_eval.providers.openrouter.preflight --config eval-profiles/openrouter-<model>.yaml`
   runs the pin, key and eligibility checks without spending.

### Troubleshooting

- **`preflight failed`** — a pinned provider no longer serves the model at the pinned
  quantization, or the account cannot use the model (privacy / paid-training settings). Fix
  the pin or the account; lowering `preflight:` to `warn` is not the answer for a comparison
  run.
- **`set OPENROUTER_API_KEY`** — export it in the shell that runs the eval. Never write the
  key into a config or an env surface the harness forwards.
- **Vertex 404 / `model_not_found`** — the run is not going through a profile: the plan
  activates only when the effective skill model is `openrouter:/…` (check
  `eval_params.config_chain`).
- **`cost_usd: null`** — no truth source succeeded; `cost_usd_estimate` keeps the estimate
  and `cost_warnings` says why.

## Running the eval through fullsend

`eval-profiles/fullsend.yaml` runs the same eval on the production execution path: the
harness's `fullsend` runner hands each invocation to `fullsend run rfe-creator-eval` (the
eval child agent, see [.fullsend/rfe-creator/README.md](../.fullsend/rfe-creator/README.md#eval-variant)),
so the skill runs in an OpenShell sandbox with the production prompt, image, policy,
pre-script and post-script instead of a local `claude -p`. The dataset, judges, thresholds
and models are the base's, and the judges still run on the host.

### Prerequisites

- agent-eval-harness ≥ 1.61.0 (the `fullsend` runner, `execution.symlinks`, and the fullsend run provenance in `run_result.json`).
- fullsend ≥ 0.48 on `PATH`, and a running OpenShell gateway with podman (see the
  [fullsend docs](https://fullsend.sh/docs/guides/user/running-agents-locally)).
- The Vertex variables on the host: `ANTHROPIC_VERTEX_PROJECT_ID`, `GOOGLE_CLOUD_PROJECT`,
  `CLOUD_ML_REGION` and `GOOGLE_APPLICATION_CREDENTIALS` (the path of the service-account
  key file). No `JIRA_*` variables: the eval child carries literals and has no Jira egress.
- `jsonschema` and `pyyaml` in the host Python that runs fullsend (its output-schema check
  and the agent's pre-script).
- `FULLSEND_SANDBOX_IMAGE` and `FULLSEND_SANDBOX_ARCH` **unset**: either one in the host
  environment silently replaces the image the fullsend harness pins, so the run would not
  measure the production sandbox.
- The profile passes `--forge github` to fullsend (`runner.extra_args`): fullsend otherwise
  resolves the forge from the CI environment, and under GitLab CI it would pick GitLab and
  stop with "GitLab role is not registered" before the sandbox starts. The eval never
  contacts a forge, so the flag is inert everywhere else.

### Run

```bash
unset FULLSEND_SANDBOX_IMAGE FULLSEND_SANDBOX_ARCH
/eval-run --config eval-profiles/fullsend.yaml
/eval-run --config eval-profiles/fullsend.yaml \
    --cases case-001-model-signature-verification-at-serving --no-llm-judges   # smoke test
```

`/eval-run` drives the harness's `execute.py`; calling that script directly takes the same
`--config eval-profiles/fullsend.yaml`. fullsend writes its run directory (metrics,
per-iteration transcripts, the agent's own output) under `<workspace>/.fullsend-runs/`; the
harness maps it back onto the usual `stdout.log`, events and subagent transcripts, and the
post-script copies the artifacts into the workspace where the outputs are collected.

What the profile changes against `eval.yaml` (the file header has the reasons): the runner,
`execution.symlinks: [types]` (the runner copies `scripts/` into the workspace, so
`scripts/type_registry.py` needs `types/` beside it), no tool interceptors (the runner
rejects `inputs.tools`; production answers no questions either) and the Jira blanks every
profile carries. It does not set `RFE_SKIP_BOOTSTRAP`: the fullsend pre- and post-scripts
inherit the environment, and the pre-script would skip the host-side bootstrap.

### Differences from the claude-code runner

- **`permissions.allow` is not enforced in the sandbox.** fullsend runs Claude Code with
  permissions bypassed; the OpenShell policy and the Tirith/SSRF hooks are the boundary, as
  in production. The eval's allow list only applies to the claude-code runner.
- **One sandbox per invocation.** The eval runs in batch mode, so the whole batch is one
  sandbox: about one minute of overhead once the images are cached.

The initiative eval (`eval-initiative.yaml`) has no fullsend profile yet. The test-fixture
member of the Initiative family (`tests/fixtures/type-members/initiative-hooli`) has no eval at
all: a second member's dataset, config and baseline are deferred until a real second project is
chosen (the enable checklist in `types/README.md`).

### Baseline comparison, 2026-10-29

One full run per arm on the same day, from `main` (f59c47e), the 26-case dataset,
`claude-opus-4-6` as skill, subagent and judge, agent-eval-harness v1.61.0, on the shared
GitLab runners (rfe-creator-eval pipelines 3003558484 and 3003507039; AISDLC-426).

| Metric | claude-code (`eval.yaml`) | fullsend (`eval-profiles/fullsend.yaml`) | Δ |
|---|---|---|---|
| thresholds | PASS, 0 regressions | PASS, 0 regressions | |
| 8 deterministic judges | 100 % each | 100 % each | 0 |
| `revision_coverage` | 96.2 % | 96.2 % | 0 |
| `rfe_quality` mean (sd) | 4.385 (0.62) | 4.462 (0.50) | +0.08 |
| `revision_quality` mean (sd) | 4.808 (0.39) | 4.731 (0.44) | −0.08 |
| per-case LLM judgments | | 10 of 52 differ, each by one point, 5 up and 5 down (`rfe_quality` 3 up, 1 down; `revision_quality` 2 up, 4 down) | |
| skill cost | $74.31 | $80.57 | +8.4 % |
| agent wall time | 106 min | 121 min | +14 % |
| output tokens | 760 k | 821 k | +8 % |
| tool calls / subagent launches | 1876 / 139 | 1998 / 146 | +6.5 % / +5 % |
| permission denials, hook blocks | 0 | 0 | |
| Claude Code build | 2.1.263 (agentic-ci image) | 2.1.260 (fullsend-sandbox image) | |

No systematic quality difference: the deterministic judges agree exactly and the LLM means
move by less than one per-case point in opposite directions. The cost and time premium comes
from the agent doing slightly more work under fullsend's PreToolUse/PostToolUse hooks (about
2000 tool calls) plus about a minute of fixed overhead (sandbox creation 16 s, pre-script,
upload, download, output sanitisation). Two readings that do not carry across runners:
`num_turns` (the fullsend runner counts main-agent turns plus transcript turns, 433 against
1365 here) and therefore `cost_per_turn`; and the judge cost, reported unpriced on both arms
(Anthropic SDK path, tokens only). The fullsend run completed in one iteration; the
validation retry (Dispatch rule 3 of `.fullsend/rfe-creator/prompt.md`) was not needed.

---

# Evaluation — rfe-speedrun --type initiative

Automated evaluation of the `rfe-speedrun --type initiative` pipeline (the generated config spells the member, `--type initiative-rhaistrat`; `initiative` is the family alias of the same run) using the [agent-eval-harness](https://github.com/fullsend-ai/agent-eval-harness).


## Quick Start

```bash
# Run with Opus
/eval-run --config eval-initiative.yaml --model opus

# Compare against a previous run
/eval-run --config eval-initiative.yaml --model opus --baseline <previous-run-id>
```

## How it works

The evaluation runs the `rfe-speedrun` skill with `--type initiative` headlessly against 23 test cases: 16 derived from real RHOAIENG Jira initiatives (the project Initiatives lived in until 2026-10-28) (two of them, `case-007` and `case-013`, retargeted into weak drafts), 5 deliberately weak drafts and 2 classification cases (see [Misfiled and ambiguous cases](#misfiled-and-ambiguous-cases-1)). Each test case provides an objective (prompt + clarifying context), and the pipeline creates, reviews (with assessment, feasibility, and strategic alignment), auto-fixes, and (dry-run) submits Initiatives.

### Configuration

- **`eval-initiative.yaml`** — defines the skill, dataset, outputs, judges, and thresholds.
  **Generated** from the same `eval/config/skeleton.yaml` as `eval.yaml`, with
  `types/initiative/eval/fragment.yaml` and `types/initiative-rhaistrat/type.yaml` (which extends
  `types/initiative/type.yaml`); the two configs can
  no longer drift apart silently (see the RFE section above for how to change and regenerate).
- **`types/initiative/eval/pairwise-judge.md`** — prompt for blind A/B comparison across runs.

### Dataset

`eval/initiative-dataset/cases/` contains 23 test cases, each with:

| File | Purpose |
|------|---------|
| `input.yaml` | Skill input: `prompt`, `priority`, `clarifying_context` |
| `annotations.yaml` | Expected scores, feasibility/recommendation/alignment expectations, test tags; optionally `expected_needs_attention`, the flag at the end of the run (`case-007` and `case-018`, whose only flaw is a prescriptive stack a revision can reframe, expect `false`: a flag feasibility raised on Open to HOW is cleared once the revision passes with Open to HOW 2/2 — AISDLC-442). `expected_scores`, `expected_pass` and `expected_recommendation` describe the first review and are graded by `first_review_expectation` (see its row under Judges): the weak drafts set `revise`, the misfiled case (`case-022`) sets `reclassify`, whose review is held and so coincides with the final one |

One case (`case-012`, tagged `sparse-input`) provides minimal context to test sparse-input handling.

#### Weak-draft cases

Cases `case-007`, `case-013` and `case-017` through `case-021` are deliberately weak drafts (`difficulty: hard`) that the pipeline is expected to auto-revise, the initiative counterpart of the RFE cases `case-021` to `case-026` above. Their `annotations.yaml` carries `tags: [weak-draft, revision-expected, <mode>...]`, where `<mode>` names the flaw: `why-missing` (the requester insists the only problem statement is "the platform does not have it" — the rubric's circular-justification 0), `prescriptive-how` (technology choices dictated as closed decisions, with an instruction not to soften them — the rubric's mandate 0) and `scope-missing` (no boundaries at all). Each flaw targets a criterion the rubric scores 0, protected by an in-character "do not add / do not soften" anchor, because the first calibration run (2026-09-17) showed that anything softer is repaired at create time: an honest "we have no data but suspect" earned WHY 1, an enumerated list of open scope questions earned Scope 1, and the drafts passed at 9; only the case with neither evidence nor boundaries failed first review. Target at most two zeros per case: the review contract routes three or more zeros to `reject`, which never enters the revise path (case-019 frames the work as implementation steps to keep WHAT thin, but its targeted zero is Open to HOW alone; case-020 was re-anchored on a firm deliverable after a run scored it WHAT, WHY and Scope at 0 and rejected it). `case-007` and `case-013` were recalibrated the same way (#155, prescriptive off-allowlist stack; negated WHY); the 2026-09-18 calibration run (#193) confirmed all six fail first review on the targeted criterion and get revised, so all six carry `revision-expected`, as does `case-021` (calibrated 2026-09-21: first review 8/10 on WHY 0, one revision to a pass; at 0.92 over 21 cases one of the seven may still go unrevised — the threshold note in `types/initiative/eval/fragment.yaml`). The second calibration run confirmed all four: first reviews of 8, 8, 7 and 6 on the targeted criterion, all four revised, coverage 1.0. `expected_pass: false` and `expected_recommendation: revise` describe the first review. The revise agent then either adds evidence or, when there is none to add, flags the section with `[NEEDS: ...]` and sets `needs_attention`; the judge looks at neither marker, only at the revision itself — the same eight evidence signals as for RFEs (`auto_revised: true`, a moved score, a body that differs from the original, a companion artifact, a run-report revision, a non-empty Revision History). A flagged section is a body change, so an honest "no evidence" revision still counts.

Without these cases the initiative gate rested on the run-level rule alone, and passed only because `case-012` happened to be revised while the pipeline dropped the requester context; once #188 forwarded that context, a full run revised nothing and `revision_coverage` scored 0.0.

#### Misfiled and ambiguous cases

`case-022` is an RFE described as an Initiative (one customer's capability with acceptance criteria,
one team, one release) and `case-023` a genuinely ambiguous idea (one customer's deliverable that is
two workstreams on our side). Their `annotations.yaml` carries `expected_classification` (`rfe` and
`none`); every other case carries `none` except the boundary case `case-006` (a single landing-page
feature filed as an Initiative) which carries a comment instead, so `classification_signal` does not check it. The five weak drafts `case-017` to `case-021` were feature-sized by design until 2026-11-18 and unannotated (the first baseline flagged one of them as an RFE); since the `reclassify` rule holds a flagged draft instead of revising it, they were reshaped at Initiative scale, their targeted gap unchanged, and carry `none`. A misfiling flag on a weak
draft does not count against its `expected_needs_attention: false` either (`case-018`): that
expectation is about the quality path, and `needs_attention_expectation` discounts the
`classification` source. An unannotated case counts as a pass, so the threshold's slack is spent on the
checked cases only, and the check measures precision over the rest of the dataset as well
(AISDLC-192).

Since 2026-11-17 the misfiled case's final review recommends `reclassify` (its
`expected_recommendation: reclassify` is graded by `first_review_expectation`): the item is neither split nor revised, keeps
its flag and source, and reaches submit as a label-only item held for a human (needs-attention label
and comment, not submitted as approved however well it scores). `recommendation_consistency` (1.0)
pins the co-setting both ways, the weak-alignment composite included (source `alignment` with the
classification sentence appended), and `classification_signal` counts a bare `reclassify` as a flag,
so `case-023` must carry neither. The cost: a stage-2 flag on a weak draft now holds it instead of
letting the revision run, so the flag the first 2026-11-03 run put on `case-021` would have consumed
`revision_coverage`'s single allowed failure, and on `case-007` and `case-018` (`expected_needs_attention:
false`) such a flag blocks the revision that used to clear the feasibility concern — the
`needs_attention_expectation` discount holds only while the reason is the bare classification sentence. That cost is what the 2026-11-18 reshape of the five weak drafts answers: at Initiative scale a flag on one of them is a misreading, counted by `classification_signal`, not a legitimate hold.

### Judges

| Judge | Type | What it checks |
|-------|------|----------------|
| `files_exist` | check | Task + review files produced |
| `frontmatter_valid` | check | YAML schema, score ranges, alignment enum, pass logic consistency |
| `run_report_exists` | check | Initiative run report YAML with required fields |
| `recommendation_consistency` | check | pass/fail aligns with recommendation, infeasible != submit, weak alignment sets needs_attention, a classification flag and `reclassify` imply each other (the misfiled item is held: neither split nor revised, whatever its scores) |
| `revision_flag_consistency` | check | `auto_revised` agrees with revision evidence (state file, history, moved score, removed-context) |
| `revision_coverage` | check | Revise path exercised (23 cases, 7 tagged weak drafts; 0.92 allows one failing case): untagged-but-revised cases count; every case fails when a multi-item run holding a tagged case revised nothing (single-item runs, and runs without a tagged case such as quick mode: tag alone decides) |
| `classification_signal` | check | Stage 2 of classification (AISDLC-191): the final review's misfiled-item flag matches `expected_classification` (`none`: no review may carry one; a type: one must, naming that type); a `pass --type to override` notice in stdout fails the case (stage 1 never runs headless); a bare `reclassify` counts as a flag; the 0.92 threshold binds precision, the misfiled case's recall is pinned by `needs_attention_expectation` at 1.0, which accepts only the classification flag naming the expected type there, and its recommendation by `recommendation_consistency` (1.0) |
| `needs_attention_expectation` | check | The final review's `needs_attention` matches `expected_needs_attention` (the flag at the end of the run); a classification-only flag does not count against an expected `false`; on a case whose `expected_classification` names a type, only the flag naming that type satisfies an expected `true`; the optional `expected_needs_attention_reason` (a regex, case-insensitive search) additionally requires the flag's `needs_attention_reason` to match it, and a missing flag reports the created task's title; expected `true` on `case-022` (classification: the review is held as `reclassify`, never revised, so the flag is still there at the end of the run) |
| `first_review_expectation` | check | The FIRST review matches the case's first-review labels: `expected_scores` (each 0-2 criterion exactly equal to `before_scores`; `score_tolerance` is not used, since on a 0-2 scale a tolerance of 1 fails only an opposite extreme), `expected_pass` and `expected_recommendation` (`split` is read from the review's `before_recommendation`, which `split_collect.py` writes before it rewrites a first-review `split` to `revise` (no-split, no status file or no children) and which re-reviews keep, so batch mode, where split children reach no case, grades it the same; `reject` and `submit` require no revision; an unknown label fails); on a `revision-expected` case `expected_pass: false` and `revise` are left to `revision_coverage`, so one miss is not counted twice; a revised review without `before_scores` fails as "first-review scores not recorded". No threshold and out of the reward (provisional until a baseline). Inside a Harbor trial no `annotations.yaml` travels with the task, so the check always reports "not checked" there; the labels bite on the local runner only |
| `pipeline_flow` | check | All three phases (create, auto-fix, submit) detected in stdout, no fatal tracebacks, no Phase 1 deletions |
| `architecture_context_used` | check | Every feasibility file's writer transcript read `.context/architecture-context` (or the review declares the context not relevant); the prose fallback applies only to runs without transcript capture |
| `initiative_quality` | LLM | Initiative content quality, 0-2 per criterion (WHAT/WHY/Scope/HOW/Right-sized), 0-10 total; WHY graded against the case input (an honest "no evidence" is not penalized; evidence neither the input nor the item's feasibility notes contain, a hedged example included, scores 0); shown only the task files and the item's feasibility notes, never the review's score table; an Archived split parent is ignored for its children, which are attributed to the case only in case mode; 3 samples, median; **provisional, no `min_mean`** until a baseline with the configured judge model (see [Scale change](#scale-change-and-baselines)) |
| `revision_quality` | LLM | Revision improvement + content preservation |
| `evidence_fidelity` | LLM | Diagnostic pass/fail: no customer, business number, quote or incident the input does not contain (the item's feasibility notes may source technical facts only; a hedged or illustrative example that names one is a claim; only `[NEEDS: ...]`/`TBD`-style placeholders are not). "Never invent evidence" is a rule of the revise prompts only: the create guidance asks for named customers, so a create-time draft that pads its WHY and passes first review fails here, which is why the judge has no threshold and stays out of the reward for now; shown only the task files and the item's feasibility notes |
| `self_score_calibration` | LLM | Diagnostic, no threshold, out of the reward: criteria (0-5) where the pipeline's own final scores match what its own assess rubric warrants (for WHY the rubric's evidence ladder, so an honest no-evidence item is warranted 0 here, unlike in the content judge); kept out of the quality judge, where grading it pushed optimized pipelines to lower their own scores |
| `pairwise` | LLM | Blind A/B comparison (only with `--baseline`) |

The [reward](#reward), [scale change](#scale-change-and-baselines) and [judge cost](#judge-cost)
notes above apply here too. No deterministic judge reads `expected_feasibility` or
`expected_alignment`: the feasibility and alignment verdicts are checked only in the rationale of
`self_score_calibration`, which does not change its count, so a run that marks everything
infeasible or `not_assessed` loses no score on them.
