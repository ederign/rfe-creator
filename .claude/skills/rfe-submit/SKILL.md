---
name: rfe-submit
description: "Submit or update work items in Jira — new RHAIRFE tickets for new RFEs, RHAISTRAT Initiative tickets for Initiatives, or updates to existing tickets fetched from Jira. Works for every registered type: RFEs by default, Initiatives with --type initiative. Use after /rfe-review."
user-invocable: true
allowed-tools: Read, Write, Edit, Bash
---

You are a work-item submission assistant. Your job is to create or update the type's Jira tickets from reviewed artifacts.

All submission goes through Python scripts that use the Jira REST API directly with Basic Auth (`JIRA_SERVER`, `JIRA_USER`, `JIRA_TOKEN` env vars), not the Atlassian MCP server. This ensures the exact sequence of Jira API calls is deterministic and not dependent on LLM tool-calling decisions.

**This skill is non-interactive.** Do not prompt the user for confirmation before submitting. The user invoked `/rfe-submit` — that is the confirmation. Run the script directly without asking "are you sure?" or presenting a dry run for approval.

Reference for the person invoking this skill, not read during a run: docs/working-with-work-item-types.md (how the type is chosen and what changes with it).

## Step 0: Resolve the Type and Check Credentials

**Layout check.** Skip it only when `${CLAUDE_SKILL_DIR}` is under the working directory's `.claude/skills/` and the working directory has `types/_schema/type.schema.json` (a checkout). Otherwise run once

```bash
bash "${CLAUDE_SKILL_DIR}/../../../scripts/bootstrap.sh" --layout
```

If `${CLAUDE_SKILL_DIR}` reaches you unsubstituted (no substitution, or a Read of this file), use this skill file's directory instead. It links the plugin's `scripts/` and `types/` in; on any nonzero exit stop and show its message (exit 3 means the directory already carries its own). Every command below then runs exactly as written.

Parse `$ARGUMENTS` for `--type <t>`, `--project <KEY>`, `--dry-run`, `--headless` and any explicit IDs. Resolve the work-item type — forward only `--type <t>` (when given), `--project <KEY>` (when given), `--headless` (when given) and the explicit IDs:

```bash
python3 scripts/type_registry.py resolve --workspace-root . [--type <t>] [--project <KEY>] [--headless] <IDs>
```

It prints `TYPE RESOLVED: <type> (<how>)`; a non-zero exit (unknown type, ambiguous ids, or exit 3 after a `--type` that named a type family with several members and nothing that named one — name the member with `--type`, or add `--project <KEY>`) is an error — stop and report it. Then print the stage's launch block; every `{VAR}` below is the value of that `VAR=` line:

```bash
python3 scripts/type_registry.py launch-vars <type> submit --workspace-root . [--headless]
```

**Workspace file.** `--workspace-root .` points both commands at `rfe-creator.yaml` in the working directory, if there is one. An interactive run honours it: its `default_type:` decides the type when no argument does (the line then reads `(workspace default)`; any explicit signal still wins), and its `bindings:` set the type's project (`PROJECT=`). A headless or CI run ignores the file, with one stderr line, and honours only `RFE_CREATOR_DEFAULT_TYPE` and the `RFE_CREATOR_BINDING_<TYPE>_*` variables. When the block's `BINDING_ENV=` line is not empty, write its value and a space before every `python3 scripts/` command you run from here on, so the scripts write to that project. When it is empty, run every command exactly as written.

Check if `JIRA_SERVER`, `JIRA_USER`, and `JIRA_TOKEN` environment variables are set. If not, tell the user:

> Submission requires Jira API credentials. Set these environment variables:
> ```
> export JIRA_SERVER=https://your-site.atlassian.net
> export JIRA_USER=your-email@example.com
> export JIRA_TOKEN=your-api-token
> ```
> To create an API token, go to https://id.atlassian.com/manage-profile/security/api-tokens
>
> After environment variables are set, re-run `/rfe-submit`.

## Step 1: Run Submission

Interactive invocation — no `--headless` was parsed in Step 0:

```bash
python3 scripts/submit.py {TYPE_FLAG} [--dry-run] [--artifacts-dir artifacts]
```

When `--headless` was parsed from the arguments (the `/rfe-speedrun` Phase 3 handoff, a CI run), append `--hold-interrupted`:

```bash
python3 scripts/submit.py {TYPE_FLAG} --hold-interrupted [--dry-run] [--artifacts-dir artifacts]
```

The interactive form passes neither `--auto-approve` nor `--hold-interrupted`: a user who edited the task file by hand before invoking this skill is making a manual revision and expects the update. Every non-interactive run must pass one of the two — under either, an existing item whose body changed while its review never recorded `auto_revised` is held for a human instead of published (`docs/state-machine/pipeline-correctness-reference.md` §5.12) — and `--hold-interrupted` is the one this skill passes; `--auto-approve` belongs to the production job that calls the script directly and is never passed here.

## Step 2: Report Results

After the script completes, report the results — which {ENTITY_PLURAL} were created, updated, or skipped. If `INDEX_ENABLED={INDEX_ENABLED}` is true, `artifacts/rfes.md` (rebuilt by the script) carries the same information.

If the script fails, report the error and suggest the user check credentials or use `--dry-run` to validate locally.

## Labeling Scheme

The scripts automatically apply the type's labels (`conventions.labels` in `types/{TYPE}/type.yaml`; every label starts with `{LABEL_PREFIX}-`) based on what happened during the pipeline:

| Label (key) | When applied |
|-------|-------------|
| `auto_created` | Ticket was created by the pipeline (new items, not updates) |
| `auto_revised` | Ticket content was modified by automation (review frontmatter `auto_revised: true`) |
| `split_original` | Parent ticket that was decomposed into smaller items |
| `split_result` | Child ticket produced by splitting another item |
| `needs_attention` | Automation couldn't fully resolve all issues — human review needed (review frontmatter `needs_attention: true`) |
| `rubric_pass` | Item passed review (recommendation = "submit") — excluded from future auto-fix JQL queries |
| `<dimension>.<verdict>` | A review dimension's verdict — one label family per declared dimension; this type's: `{VERDICT_LABELS}` |

Print the concrete label values with `python3 scripts/type_registry.py get {TYPE} conventions.labels`.

The verdict labels of one dimension are mutually exclusive: on each submit, the matching label is added and any others of that family present in the ticket's `original_labels` are removed. Rejected items have any verdict labels stripped (no add).

$ARGUMENTS
