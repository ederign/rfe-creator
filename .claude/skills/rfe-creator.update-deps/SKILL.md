---
name: rfe-creator.update-deps
description: Force re-vendor the dependencies — assess-rfe skills at the descriptor-pinned commit and the latest architecture context. Use after bumping pipeline.rubric.ref or to repair a stale copy.
user-invocable: true
disable-model-invocation: true
allowed-tools: Bash
---

**Layout check.** Skip it only when `${CLAUDE_SKILL_DIR}` is under the working directory's `.claude/skills/` and the working directory has `types/_schema/type.schema.json` (a checkout). Otherwise run once

```bash
bash "${CLAUDE_SKILL_DIR}/../../../scripts/bootstrap.sh" --layout
```

If `${CLAUDE_SKILL_DIR}` reaches you unsubstituted (no substitution, or a Read of this file), use this skill file's directory instead. It links the plugin's `scripts/` and `types/` in; on any nonzero exit stop and show its message (exit 3 means the directory already carries its own). Every command below then runs exactly as written.

Force update all vendored dependencies by removing the vendored copies and re-fetching. Run it in the checkout itself, not in a workspace that links `.context` (an eval case workspace): there the removal goes through the link and the bootstrap then refuses to re-vendor through it.

## Steps

### 1. Update assess-rfe

The removal list mirrors everything `scripts/bootstrap.sh` installs: the vendored tree and its revision marker, every skill directory it vendors, and the agent definitions it copies into `.claude/agents/`. The bootstrap fetches assess-rfe at the commit the type descriptors pin (`pipeline.rubric.ref` in every descriptor that uses the assess-rfe rubric: `types/rfe/type.yaml`, `types/initiative/type.yaml` and `types/react-shopping-cart/type.yaml`, one shared value) and verifies it, so re-running it does not pick up newer assess-rfe commits: to update assess-rfe, bump `pipeline.rubric.ref` in all of those descriptors first (`python3 scripts/validate_types.py` refuses different pins), then run the steps below. `artifacts/rfe-rubric.md` is exported from that pinned tree.

```bash
rm -rf .context/assess-rfe .context/assess-rfe.commit \
  .claude/skills/assess-rfe .claude/skills/assess-initiative .claude/skills/export-rubric \
  .claude/agents/rfe-scorer.md .claude/agents/initiative-scorer.md
bash scripts/bootstrap.sh
```

### 2. Update architecture context

```bash
rm -rf .context/architecture-context
bash scripts/fetch-architecture-context.sh
```

Then refresh each type that fetches its own architecture context: a type whose `ARCH_FETCH` (`python3 scripts/type_registry.py launch-vars <type> review`) carries `--repo/--path/--dest`. Today that is `react-shopping-cart`:

```bash
rm -rf .context/react-shopping-cart-architecture
bash scripts/fetch-architecture-context.sh --repo https://github.com/fullsend-ai/react-shopping-cart --path docs/architecture --dest .context/react-shopping-cart-architecture
```

### 3. Report

List what was re-vendored: the assess-rfe commit the bootstrap reports (`assess-rfe at <sha> (...)`) and the architecture-context version, plus each per-type context it refreshed.

$ARGUMENTS
