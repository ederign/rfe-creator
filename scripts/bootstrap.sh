#!/bin/bash
# The workspace bootstrap: prepares the working directory for a pipeline run.
#
#   1. validates --type against the type registry (before anything else);
#   2. gives the working directory the plugin's layout when it is not the plugin
#      checkout — links the plugin's scripts/ and types/ into it (a marketplace
#      install runs the skills from the user's project; design §3.5.1 keeps every
#      body, prompt, typed file and pipeline command cwd-relative);
#   3. vendors the assess-rfe plugin into .context/assess-rfe/ at the commit the type
#      descriptor pins (pipeline.rubric.ref, design §7.3 / Q9) — or at ASSESS_RFE_REF
#      when that is set (a branch, tag or commit for an ad-hoc run) — and its scorer
#      agents and skills into .claude/; exports the rubric. The checkout itself lives in
#      a cache outside the working directory and only its plain files are copied in, so
#      the working checkout carries no nested .git (issue #334). (The architecture context
#      is fetched by scripts/fetch-architecture-context.sh, SETUP's second command.)
#      Safe to run repeatedly: clones on first run, fetches and re-pins after.
#
# Usage: bootstrap.sh [--type <name>] [--layout]
#
#   --layout   step 2 only, then exit 0 — a skill calls this through its own
#              plugin-relative path before it can run anything relative.
#
# The caller declares which pipeline's assets it needs: the requested type's
# rubric (pipeline.rubric.path) and scorer agent (pipeline.scorer_agent) are
# checked after the clone and the agent install. Validating only the RFE rubric
# let a checkout that lacks the initiative rubric or the initiative-scorer agent
# exit 0, after which the ASSESS phase can never complete and wait-for-wave
# spins on exit 3 with nothing to diagnose.

PIPELINE_TYPE="rfe"
LAYOUT_ONLY=""
while [ $# -gt 0 ]; do
  case "$1" in
    --type)
      if [ $# -lt 2 ]; then
        echo "ERROR: --type needs a value" >&2
        echo "Usage: bootstrap.sh [--type <name>] [--layout]" >&2
        exit 2
      fi
      PIPELINE_TYPE="$2"
      shift 2
      ;;
    --type=*)
      PIPELINE_TYPE="${1#--type=}"
      shift
      ;;
    --layout)
      LAYOUT_ONLY=1
      shift
      ;;
    *)
      echo "ERROR: unknown argument: $1" >&2
      echo "Usage: bootstrap.sh [--type <name>] [--layout]" >&2
      exit 2
      ;;
  esac
done

# The registered type names come from the registry (scripts/type_registry.py list,
# one name per line): an unknown --type fails with the registered list (design §5
# rung 1) and a type added under types/ is accepted without editing this script.
# Validation stays ahead of the RFE_SKIP_BOOTSTRAP short-circuit — a mistyped
# pipeline must fail even in an offline run. This script IS the dependency
# bootstrap, so it must not need a bootstrapped Python itself: when the registry
# cannot be read (no PyYAML yet, no python3 on PATH) the names fall back to the
# shipped root, <scripts>/../types/<name>/type.yaml — the set `list` prints when
# RFE_CREATOR_EXTRA_TYPES is unset (a drop-in root needs the registry) — and the
# registry's own stderr is not shown, so a valid --type behaves exactly as before
# the registry existed. Only when that root holds no descriptor either is the
# failure fatal (exit 2).
SCRIPT_DIR="$(dirname "$0")"
TYPES_ROOT="$SCRIPT_DIR/../types"

registered_types_from_root() {
  # rfe first, then the rest in glob order — the order `list` prints (names()).
  # Directories starting with "_" (types/_schema) are never types.
  local descriptor name rest="" have_rfe=0
  for descriptor in "$TYPES_ROOT"/*/type.yaml; do
    [ -f "$descriptor" ] || continue
    grep -qE '^abstract:[[:space:]]*true[[:space:]]*(#.*)?$' "$descriptor" && continue  # a type family is never a type
    name="$(basename "$(dirname "$descriptor")")"
    case "$name" in _*) continue ;; esac
    if [ "$name" = "rfe" ]; then
      have_rfe=1
    else
      rest+="$name"$'\n'
    fi
  done
  if [ "$have_rfe" -eq 1 ]; then
    echo "rfe"
  fi
  printf '%s' "$rest"
}

sole_member_from_root() {
  # The member of type family "$1" when the shipped root holds exactly one (the no-Python twin
  # of type_registry.canonical): empty when "$1" is not an abstract family or has 0 or 2+ members.
  local family="$1" descriptor member="" count=0
  [ -f "$TYPES_ROOT/$family/type.yaml" ] || return 0
  grep -qE '^abstract:[[:space:]]*true[[:space:]]*(#.*)?$' "$TYPES_ROOT/$family/type.yaml" || return 0
  for descriptor in "$TYPES_ROOT"/*/type.yaml; do
    [ -f "$descriptor" ] || continue
    if grep -qE "^extends:[[:space:]]*[\"']?${family}[\"']?[[:space:]]*(#.*)?$" "$descriptor"; then
      member="$(basename "$(dirname "$descriptor")")"
      count=$((count + 1))
    fi
  done
  [ "$count" -eq 1 ] && printf '%s' "$member"
  return 0
}

REGISTERED="$(python3 "$SCRIPT_DIR/type_registry.py" list 2>/dev/null)" || REGISTERED=""
REGISTRY_READ=1
if [ -z "$REGISTERED" ]; then
  REGISTRY_READ=0
  REGISTERED="$(registered_types_from_root)"
  if [ -z "$REGISTERED" ]; then
    echo "ERROR: could not read the type registry (python3 $SCRIPT_DIR/type_registry.py list failed and $TYPES_ROOT holds no <name>/type.yaml)" >&2
    exit 2
  fi
fi
KNOWN=0
REGISTERED_LIST=""
while IFS= read -r registered_type; do
  [ -n "$registered_type" ] || continue
  if [ "$registered_type" = "$PIPELINE_TYPE" ]; then
    KNOWN=1
  fi
  REGISTERED_LIST="${REGISTERED_LIST:+$REGISTERED_LIST, }$registered_type"
done <<EOF
$REGISTERED
EOF
if [ "$KNOWN" -ne 1 ]; then
  # A type family with exactly one member answers through that member (design §3.2.2,
  # AISDLC-851): the registry's `canonical`, or the shipped root when the registry cannot be
  # read. Silent on purpose: the BOOTSTRAP launch var and the pipeline already name the member.
  # The root fallback runs only when the registry could not be read at all: a registry that
  # answered and refused the name (a family with two members) is the final word. `--` keeps an
  # option-shaped value (`-h`) out of argparse, and the answer is accepted only when it is one of
  # the registered names, never help text or other stdout noise.
  CANONICAL=""
  if [ "$REGISTRY_READ" -eq 1 ]; then
    CANONICAL="$(python3 "$SCRIPT_DIR/type_registry.py" canonical -- "$PIPELINE_TYPE" 2>/dev/null)" || CANONICAL=""
  else
    CANONICAL="$(sole_member_from_root "$PIPELINE_TYPE")"
  fi
  if [ -n "$CANONICAL" ]; then
    CANONICAL_KNOWN=0
    while IFS= read -r registered_type; do
      [ "$registered_type" = "$CANONICAL" ] && CANONICAL_KNOWN=1
    done <<EOF
$REGISTERED
EOF
    if [ "$CANONICAL_KNOWN" -eq 1 ]; then
      PIPELINE_TYPE="$CANONICAL"
      KNOWN=1
    fi
  fi
fi
if [ "$KNOWN" -ne 1 ]; then
  echo "ERROR: unknown --type '$PIPELINE_TYPE' (registered types: $REGISTERED_LIST)" >&2
  exit 2
fi

# ---- Layout: the working directory as the plugin root ---------------------------
# Every skill body, prompt skeleton, typed file and pipeline_state command names the
# helpers as `python3 scripts/<x>.py` and the typed files as `types/<name>/...`,
# relative to the working directory (the literal-match allowlist convention, design
# §3.5.1). That holds in a checkout and in the eval harness's run directory (which
# links scripts/ in). A marketplace install runs the skills from the user's project,
# where neither entry exists: link both into it, so the relative paths resolve and
# every subagent keeps one path frame (Descriptor.launch_path). A checkout cwd is a
# no-op; an entry that already is the link is left alone; a different entry is a
# refusal (exit 3) — falling back to absolute paths would bring back the wrong-root
# reads #203 removed.
PLUGIN_ROOT="$(cd -P "$SCRIPT_DIR/.." 2>/dev/null && pwd -P)" || PLUGIN_ROOT=""
CWD_P="$(pwd -P)"

# check_plugin_entry: 0 = already the plugin's link, 1 = absent (to link); a foreign
# entry is the refusal. link_plugin_entry makes the link. Checks run for every entry
# before any link is made, so a refusal leaves the directory as it was.
check_plugin_entry() {
  local name="$1" target="$PLUGIN_ROOT/$1"
  [ -d "$target" ] || return 0
  if [ -L "$name" ]; then
    if [ "$(cd -P "$name" 2>/dev/null && pwd -P)" = "$(cd -P "$target" && pwd -P)" ]; then
      return 0
    fi
    echo "ERROR: $CWD_P/$name is a link to something else, not to the plugin's $name/." >&2
    echo "       Run from the plugin checkout, or from a project directory without its own $name/." >&2
    exit 3
  elif [ -e "$name" ]; then
    echo "ERROR: $CWD_P/$name exists and is not the plugin's $name/." >&2
    echo "       Run from the plugin checkout, or from a project directory without its own $name/." >&2
    exit 3
  fi
  return 1
}

link_plugin_entry() {
  local name="$1" target="$PLUGIN_ROOT/$1"
  if ln -s "$target" "$name" 2>/dev/null; then
    echo "$name/ -> $target (linked into the working directory)"
  else
    echo "ERROR: could not link $target as $CWD_P/$name" >&2
    exit 3
  fi
}

lay_out_working_directory() {
  [ -n "$PLUGIN_ROOT" ] && [ "$PLUGIN_ROOT" != "$CWD_P" ] || return 0
  local name to_link=()
  for name in scripts types; do
    check_plugin_entry "$name" || to_link+=("$name")
  done
  for name in "${to_link[@]}"; do
    link_plugin_entry "$name"
  done
}

# Hygiene: what the bootstrap writes into a project is not the project's. Inside a
# git repository, list those paths in the repository's info/exclude (local,
# uncommitted, idempotent): `git rev-parse --git-path` names the file git reads — the
# common dir's in a linked worktree — and `--show-prefix` anchors the entries when
# the working directory is a subdirectory. Best effort: Codex's sandbox protects
# .git under the workspace, so an unwritable exclude file prints the list once
# instead of failing. A checkout cwd is skipped (its .gitignore covers them).
note_excludes() {
  [ -n "$PLUGIN_ROOT" ] && [ "$PLUGIN_ROOT" != "$CWD_P" ] || return 0
  local exclude prefix e entry missing=()
  exclude="$(git rev-parse --git-path info/exclude 2>/dev/null)" || return 0
  [ -n "$exclude" ] || return 0
  prefix="$(git rev-parse --show-prefix 2>/dev/null)"
  for e in "$@"; do
    entry="/${prefix}${e#/}"
    grep -qxF -- "$entry" "$exclude" 2>/dev/null && continue
    # tmp/ is the one entry that may already be the project's own (scripts/ and types/
    # were linked above; the vendored paths are written by this run): an existing one is
    # left out rather than have its untracked files hidden - unless git already ignores it.
    if [ "$e" = "/tmp/" ] && [ -e tmp ]; then
      git check-ignore -q -- tmp 2>/dev/null \
        || echo "NOTE: tmp/ already exists here and stays out of $exclude - the pipeline keeps its state under tmp/ (pipeline-*, <type>-assess/)"
      continue
    fi
    missing+=("$entry")
  done
  [ ${#missing[@]} -eq 0 ] && return 0
  if { mkdir -p "$(dirname "$exclude")" \
       && { [ ! -s "$exclude" ] || [ -z "$(tail -c 1 "$exclude")" ] || printf '\n' >> "$exclude"; } \
       && printf '%s\n' "${missing[@]}" >> "$exclude"; } 2>/dev/null; then
    echo "git: excluded ${missing[*]} in $exclude"
  else
    echo "NOTE: could not write $exclude - add to your ignore file: ${missing[*]}"
  fi
}

if [ -n "$LAYOUT_ONLY" ]; then
  lay_out_working_directory
  note_excludes /scripts /types /tmp/
  exit 0
fi

if [ -n "${RFE_SKIP_BOOTSTRAP:-}" ]; then
  echo "RFE_SKIP_BOOTSTRAP set - skipping dependency bootstrapping step"
  exit 0
fi

lay_out_working_directory

CONTEXT_DIR=".context/assess-rfe"
# The checkout is kept in a cache OUTSIDE the working directory; only its plain files
# are copied into CONTEXT_DIR, without Git metadata. fullsend >= 0.58.0 rejects a target
# checkout containing a nested .git directory before upload, and a shallow partial clone
# cannot ride along as a submodule either (issue #334). The cache persists between runs,
# so repeated runs clone once. RFEC_CONTEXT_CACHE overrides the location (tests, CI). No
# shared /tmp fallback: a predictable path another user can plant would turn the cache into
# an attack surface for the scripts that read and execute its files.
if [ -n "${RFEC_CONTEXT_CACHE:-}" ]; then
  CACHE_ROOT="$RFEC_CONTEXT_CACHE"
elif [ -n "${XDG_CACHE_HOME:-}" ]; then
  CACHE_ROOT="$XDG_CACHE_HOME/rfe-creator"
elif [ -n "${HOME:-}" ]; then
  CACHE_ROOT="$HOME/.cache/rfe-creator"
else
  echo "ERROR: cannot locate a user cache directory (HOME and XDG_CACHE_HOME are unset)" >&2
  echo "       Set RFEC_CONTEXT_CACHE to a writable directory outside the repository." >&2
  exit 2
fi
WORK_DIR="$(pwd -P)"
case "$CACHE_ROOT" in
  /*) ;;
  *) CACHE_ROOT="$WORK_DIR/$CACHE_ROOT" ;;
esac
# Create the directory first, then compare its physical path: this canonicalizes symlinks
# and ".." even where the path did not exist yet (a textual prefix check would miss a
# path that resolves inside the target). Remember the components this run creates, so a
# rejected cache location leaves no empty directories inside the checkout.
MISSING_DIRS=()
probe="$CACHE_ROOT"
while [ ! -d "$probe" ]; do
  MISSING_DIRS+=("$probe")
  probe="$(dirname "$probe")"
done
if ! mkdir -p "$CACHE_ROOT"; then
  echo "ERROR: cannot create the dependency cache at $CACHE_ROOT" >&2
  echo "       Set RFEC_CONTEXT_CACHE to a writable directory outside the repository." >&2
  exit 2
fi
# Restrict only a directory this run created: an override may name an existing shared
# directory (a CI temp dir, a team cache) whose mode is not ours to change.
[ "${#MISSING_DIRS[@]}" -eq 0 ] || chmod 700 "$CACHE_ROOT" 2>/dev/null || true
CACHE_REAL="$(cd "$CACHE_ROOT" && pwd -P)"
# The cache must stay outside the upload target: the fullsend target when the host sets
# one, and the enclosing repository. A local run in a plain directory has no upload, so
# it is not guarded (the default cache may sit under $HOME there).
GUARD_ROOTS=()
if [ -n "${TARGET_REPO_DIR:-}" ] && [ -d "$TARGET_REPO_DIR" ]; then
  GUARD_ROOTS+=("$(cd "$TARGET_REPO_DIR" && pwd -P)")
fi
if GIT_TOP="$(git rev-parse --show-toplevel 2>/dev/null)" && [ -n "$GIT_TOP" ]; then
  GUARD_ROOTS+=("$(cd "$GIT_TOP" && pwd -P)")
fi
for root in "${GUARD_ROOTS[@]}"; do
  case "$CACHE_REAL/" in
    "$root/"*)
      echo "ERROR: the dependency cache ($CACHE_REAL) is inside the uploaded checkout ($root)" >&2
      echo "       Set RFEC_CONTEXT_CACHE to a path outside it: nested Git checkouts are rejected at upload." >&2
      for d in "${MISSING_DIRS[@]}"; do rmdir -- "$d" 2>/dev/null || true; done
      exit 2
      ;;
  esac
done
# Resolved per repository below, once ASSESS_REPO is known.
SOURCE_DIR=""

# Serialize the shared cache: concurrent runs on this host otherwise race on the clone,
# the pin and the materialization. The lock is a symlink whose target names its holder
# (host:pid): `ln -s` creates the lock and records the holder in one atomic step, so a held
# lock never looks ownerless. A lock whose holder is gone (a killed run) is reclaimed under
# a second symlink mutex that re-reads the holder before removing it, so two waiters cannot
# both reclaim one stale lock and then remove each other's replacement.
# The holder's scope is its host and, on Linux, its PID namespace: two containers can share
# a hostname without seeing each other's pids, and a pid is only checkable in its own scope.
LOCK_SCOPE="$(uname -n 2>/dev/null)" || LOCK_SCOPE=""
LOCK_SCOPE="${LOCK_SCOPE:-localhost}"
if PID_NS="$(readlink /proc/self/ns/pid 2>/dev/null)" && [ -n "$PID_NS" ]; then
  LOCK_SCOPE="$LOCK_SCOPE-pidns${PID_NS//[^0-9]/}"
fi
LOCK_TOKEN="$LOCK_SCOPE:$$"
holder_alive() {
  local token="$1" host pid
  [ -n "$token" ] || return 1
  host="${token%:*}"
  pid="${token##*:}"
  # A pid from another host, container or PID namespace cannot be checked here: treat it
  # as alive (the worst case is a wait that times out, never a stolen lock).
  [ "$host" = "$LOCK_SCOPE" ] || return 0
  case "$pid" in '' | *[!0-9]*) return 1 ;; esac
  # kill -0 fails with EPERM for another user's live process; ps sees it either way.
  kill -0 "$pid" 2>/dev/null || ps -p "$pid" >/dev/null 2>&1
}
acquire_cache_lock() {
  local start=$SECONDS holder reclaimer err
  if [ -d "$CACHE_LOCK" ] && [ ! -L "$CACHE_LOCK" ]; then
    # `ln -s` onto a real directory would create the link inside it and "succeed".
    echo "ERROR: $CACHE_LOCK is a directory, not a cache lock; remove it and retry" >&2
    exit 1
  fi
  # -n: an existing lock symlink is never followed, even when it resolves to a directory
  # (`ln -s` would otherwise create the link inside that directory and "succeed").
  while ! err="$(ln -sn "$LOCK_TOKEN" "$CACHE_LOCK" 2>&1)"; do
    if [ ! -L "$CACHE_LOCK" ]; then
      # Not contention: the lock could not be created at all (read-only or foreign cache).
      echo "ERROR: cannot create the dependency cache lock $CACHE_LOCK: $err" >&2
      exit 1
    fi
    if [ $((SECONDS - start)) -ge "${RFEC_CONTEXT_LOCK_TIMEOUT:-600}" ]; then
      echo "ERROR: timed out waiting for the dependency cache lock $CACHE_LOCK (held by $(readlink "$CACHE_LOCK" 2>/dev/null))" >&2
      exit 1
    fi
    holder="$(readlink "$CACHE_LOCK" 2>/dev/null)"
    if ! holder_alive "$holder"; then
      if ln -sn "$LOCK_TOKEN" "$CACHE_LOCK.reclaim" 2>/dev/null; then
        holder="$(readlink "$CACHE_LOCK" 2>/dev/null)"
        if [ -n "$holder" ] && ! holder_alive "$holder"; then
          echo "WARN: removing stale dependency cache lock $CACHE_LOCK (holder $holder)" >&2
          rm -f -- "$CACHE_LOCK"
        fi
        rm -f -- "$CACHE_LOCK.reclaim"
        continue
      fi
      reclaimer="$(readlink "$CACHE_LOCK.reclaim" 2>/dev/null)"
      if [ -n "$reclaimer" ] && ! holder_alive "$reclaimer"; then
        echo "WARN: removing stale dependency cache reclaim lock (holder $reclaimer)" >&2
        rm -f -- "$CACHE_LOCK.reclaim"
        continue
      fi
    fi
    sleep 1
  done
  CACHE_LOCK_HELD=1
}
release_cache_lock() {
  # Remove only our own lock.
  if [ "${CACHE_LOCK_HELD:-0}" = 1 ] \
    && [ "$(readlink "$CACHE_LOCK" 2>/dev/null)" = "$LOCK_TOKEN" ]; then
    rm -f -- "$CACHE_LOCK"
  fi
  return 0
}

# Remove staging trees left by runs that were killed mid-export, so they are not uploaded
# with the checkout. A stage is named after its run's lock token (scope:pid); a live run's
# stage, or one from a scope this run cannot check, is left alone. A bare-pid name is a stage
# from an earlier version of this script, in this scope.
remove_stale_stages() {
  local stage id
  for stage in "$1".stage.*; do
    [ -e "$stage" ] || continue
    id="${stage##*.stage.}"
    case "$id" in *:*) ;; *) id="$LOCK_SCOPE:$id" ;; esac
    holder_alive "$id" && continue
    rm -rf -- "$stage"
  done
}

# Fail, naming the owner, when a cache entry cannot be removed (another user's files).
remove_cache_entry() {
  if ! rm -rf -- "$1" 2>/dev/null || [ -e "$1" ]; then
    echo "ERROR: could not remove the cached checkout $1 (owner: $(find "$1" -maxdepth 0 -printf '%u' 2>/dev/null || stat -f '%Su' "$1" 2>/dev/null))" >&2
    echo "       Remove it as its owner, or set RFEC_CONTEXT_CACHE to a directory you own." >&2
    exit 1
  fi
}

# A checkout is what git accepts AND whose top level is SOURCE_DIR itself. Without the
# containment check, a plain SOURCE_DIR makes git discover the enclosing repository
# upward — the working checkout, or a cache parent — and operate on that instead.
is_own_checkout() {
  local top
  top="$(git -C "$SOURCE_DIR" rev-parse --show-toplevel 2>/dev/null)" || return 1
  [ "$(cd "$SOURCE_DIR" 2>/dev/null && pwd -P)" = "$(cd "$top" 2>/dev/null && pwd -P)" ]
}

# The no-Python readers of the descriptor (no PyYAML yet, no python3) follow a type family one
# level, field by field, like the registry's merge: a member's own line wins, a line it does not
# carry is read from the family its `extends:` line names.
family_dir_from_root() {
  local file="$TYPES_ROOT/$PIPELINE_TYPE/type.yaml" family
  [ -f "$file" ] || return 0
  family="$(awk '$1 == "extends:" { gsub(/["'"'"']/, "", $2); print $2; exit }' "$file" 2>/dev/null)"
  if [ -n "$family" ] && [ -f "$TYPES_ROOT/$family/type.yaml" ]; then
    printf '%s' "$family"
  fi
  return 0
}

# The types/<dir>/type.yaml the `rubric:` block is read from FIRST: the type's own when it
# carries one, else its family's (a member with no rubric lines of its own).
rubric_descriptor_dir() {
  local file="$TYPES_ROOT/$PIPELINE_TYPE/type.yaml" family
  if [ -f "$file" ] && ! grep -qE '^  rubric:' "$file"; then
    family="$(family_dir_from_root)"
    if [ -n "$family" ]; then
      printf '%s' "$family"
      return
    fi
  fi
  printf '%s' "$PIPELINE_TYPE"
}

# One field of the `rubric:` block: the `<key>:` line under `  rubric:` of the type's own
# descriptor, quotes stripped; then the family's when the own file does not carry that key.
rubric_field_from_root() {
  local value family
  value="$(awk -v key="$1" '/^  rubric:/ { f = 1; next }
       f && $1 == key ":" { gsub(/"/, "", $2); print $2; exit }
       f && /^  [a-z]/ { exit }' "$TYPES_ROOT/$PIPELINE_TYPE/type.yaml" 2>/dev/null)"
  if [ -z "$value" ]; then
    family="$(family_dir_from_root)"
    if [ -n "$family" ]; then
      value="$(awk -v key="$1" '/^  rubric:/ { f = 1; next }
       f && $1 == key ":" { gsub(/"/, "", $2); print $2; exit }
       f && /^  [a-z]/ { exit }' "$TYPES_ROOT/$family/type.yaml" 2>/dev/null)"
    fi
  fi
  printf '%s\n' "$value"
}

# The descriptor's `scorer_agent:` line (own first, then the family's; same fallback).
scorer_agent_from_root() {
  local value family
  value="$(awk '$1 == "scorer_agent:" { print $2; exit }' "$TYPES_ROOT/$PIPELINE_TYPE/type.yaml" 2>/dev/null)"
  if [ -z "$value" ]; then
    family="$(family_dir_from_root)"
    if [ -n "$family" ]; then
      value="$(awk '$1 == "scorer_agent:" { print $2; exit }' "$TYPES_ROOT/$family/type.yaml" 2>/dev/null)"
    fi
  fi
  printf '%s\n' "$value"
}

# The repository this checkout is cloned from. The descriptor owns it
# (pipeline.rubric.repo; validate_types rule 6 keeps every external rubric on
# ONE repo, since there is one checkout); ASSESS_RFE_REPO overrides it for an
# ad-hoc run. Read through the registry, then the descriptor line, and only
# when neither can be read the historical default. A bare `owner/repo` slug
# (the schema's other spelling) is a GitHub repository.
if [ -n "${ASSESS_RFE_REPO:-}" ]; then
  ASSESS_REPO="$ASSESS_RFE_REPO"
  REPO_SOURCE="ASSESS_RFE_REPO"
else
  ASSESS_REPO="$(python3 "$SCRIPT_DIR/type_registry.py" get "$PIPELINE_TYPE" pipeline.rubric.repo 2>/dev/null)" || ASSESS_REPO=""
  if [ -z "$ASSESS_REPO" ]; then
    ASSESS_REPO="$(rubric_field_from_root repo)"
  fi
  if [ -n "$ASSESS_REPO" ]; then
    REPO_SOURCE="types/$PIPELINE_TYPE/type.yaml pipeline.rubric.repo"
  else
    ASSESS_REPO="https://github.com/fullsend-ai/assess-rfe"
    REPO_SOURCE="built-in default"
  fi
fi
case "$ASSESS_REPO" in
  *://*|*@*:*) ;;
  *) ASSESS_REPO="https://github.com/$ASSESS_REPO" ;;
esac
# Scripts now live under each skill dir (assess-rfe moved them out of the repo
# root in fullsend-ai/assess-rfe#5 "move-scripts-to-skill-dirs").
RUBRIC_FILE="$CONTEXT_DIR/skills/assess-rfe/scripts/agent_prompt.md"
# The requested type's own rubric and scorer agent (pipeline.rubric.path, pipeline.scorer_agent;
# PIPELINE_TYPES rubric_path/scorer_type in scripts/pipeline_state.py read the same fields):
# the registry first, the descriptor line (a member's family file) when it cannot be read. Both
# are checked for EVERY type after the clone and the agent install: a checkout that lacks them
# fails here, not in an ASSESS wave that never completes.
TYPE_RUBRIC_PATH="$(python3 "$SCRIPT_DIR/type_registry.py" get "$PIPELINE_TYPE" pipeline.rubric.path 2>/dev/null)" || TYPE_RUBRIC_PATH=""
[ -n "$TYPE_RUBRIC_PATH" ] && [ "$TYPE_RUBRIC_PATH" != null ] || TYPE_RUBRIC_PATH="$(rubric_field_from_root path)"
TYPE_SCORER_AGENT="$(python3 "$SCRIPT_DIR/type_registry.py" get "$PIPELINE_TYPE" pipeline.scorer_agent 2>/dev/null)" || TYPE_SCORER_AGENT=""
[ -n "$TYPE_SCORER_AGENT" ] && [ "$TYPE_SCORER_AGENT" != null ] || TYPE_SCORER_AGENT="$(scorer_agent_from_root)"

# The commit this checkout must sit at. The descriptor owns the pin
# (pipeline.rubric.ref); ASSESS_RFE_REF overrides it for an ad-hoc run. Read
# through the registry like the type list above, with the same no-Python
# fallback. Every descriptor pins the same commit (validate_types rule 6), so
# the requested type's pin is the checkout's pin.
if [ -n "${ASSESS_RFE_REF:-}" ]; then
  ASSESS_REF="$ASSESS_RFE_REF"
  REF_SOURCE="ASSESS_RFE_REF"
else
  ASSESS_REF="$(python3 "$SCRIPT_DIR/type_registry.py" get "$PIPELINE_TYPE" pipeline.rubric.ref 2>/dev/null)" || ASSESS_REF=""
  if [ -z "$ASSESS_REF" ]; then
    ASSESS_REF="$(rubric_field_from_root ref)"
  fi
  if [ -z "$ASSESS_REF" ]; then
    echo "ERROR: could not read pipeline.rubric.ref for type '$PIPELINE_TYPE' (python3 $SCRIPT_DIR/type_registry.py get failed and $TYPES_ROOT/$PIPELINE_TYPE/type.yaml holds no rubric ref)" >&2
    exit 2
  fi
  REF_SOURCE="types/$PIPELINE_TYPE/type.yaml pipeline.rubric.ref"
fi

# Key the cache by the resolved repository, so an ad-hoc ASSESS_RFE_REPO run cannot inherit
# a checkout of the descriptor's repository (or fail on a pin only the other one has). The
# key is a hash: a repository URL may carry a credential, and the path must not. Trailing
# "/" and ".git" are stripped first, so equivalent spellings of one repository share a
# checkout (validate_types rule 6 treats them as one). Without git (an offline container
# with a tree already vendored) fall back to the unkeyed directory.
SOURCE_KEY_URL="${ASSESS_REPO%/}"
SOURCE_KEY_URL="${SOURCE_KEY_URL%.git}"
if SOURCE_KEY="$(printf '%s' "$SOURCE_KEY_URL" | git hash-object --stdin 2>/dev/null)" \
  && [ -n "$SOURCE_KEY" ]; then
  SOURCE_DIR="$CACHE_ROOT/assess-rfe-$SOURCE_KEY"
else
  echo "WARN: git is unavailable; using the unkeyed dependency cache" >&2
  SOURCE_KEY=""
  SOURCE_DIR="$CACHE_ROOT/assess-rfe"
fi

CACHE_LOCK="$SOURCE_DIR.lock"
CACHE_LOCK_HELD=0
acquire_cache_lock
trap release_cache_lock EXIT

# A cache entry is trusted only once its completion marker ($SOURCE_DIR.ok) exists: the
# marker is written after a clone succeeds and removed before an entry is deleted, so an
# entry without it is an interrupted clone or refresh. Such an entry is removed and cloned
# again instead of being vendored as found. An entry this account cannot delete (another
# user's) is left to the checks below, which use it as found and say why.
CACHE_OK="$SOURCE_DIR.ok"
if [ -n "${RFEC_CONTEXT_REFRESH:-}" ] && [ -e "$SOURCE_DIR" ]; then
  echo "refreshing assess-rfe cache at $SOURCE_DIR"
  rm -f -- "$CACHE_OK"
  remove_cache_entry "$SOURCE_DIR"
elif [ -e "$SOURCE_DIR" ] && [ ! -e "$CACHE_OK" ] && [ -O "$SOURCE_DIR" ]; then
  echo "WARN: incomplete assess-rfe cache entry at $SOURCE_DIR (interrupted clone or refresh); cloning again" >&2
  remove_cache_entry "$SOURCE_DIR"
fi

if [ ! -e "$SOURCE_DIR" ]; then
  echo "cloning assess-rfe from $ASSESS_REPO ($REPO_SOURCE)"
  if git clone "$ASSESS_REPO" "$SOURCE_DIR" 2>&1; then
    : > "$CACHE_OK"
  fi
fi

# A git checkout is whatever `rev-parse --show-toplevel` accepts AND owns: a clone
# (.git is a directory), a worktree or a submodule (.git is a file). A checkout owned
# by another user is refused by git ("dubious ownership") and that refusal is
# respected — never overridden with safe.directory: a foreign-owned repository can
# carry hooks a checkout would run with this account's privileges. Such a checkout is
# one git cannot operate on, and its vendored files are used as found (the WARN branch
# below).
gitc() {
  git -C "$SOURCE_DIR" "$@"
}
pin_is_commit() {
  # A commit pin is all-hex, at least 7 characters, and resolves to a commit
  # whose id starts with it. Anything else — a branch, a tag, even a hex-named
  # one like `cafe` — is a ref name with nothing to compare HEAD against.
  case "$1" in *[!0-9a-f]*) return 1 ;; esac
  [ "${#1}" -ge 7 ] || return 1
  local id
  id="$(gitc rev-parse --verify -q "$1^{commit}" 2>/dev/null)" || return 1
  case "$id" in "$1"*) return 0 ;; *) return 1 ;; esac
}

CHECKOUT_OWNED=0
is_own_checkout && CHECKOUT_OWNED=1
if [ "$CHECKOUT_OWNED" -eq 0 ] && [ -e "$SOURCE_DIR/.git" ]; then
  # Present but unusable (another UID, an unreadable .git): the vendored files
  # are still there, so keep the pre-pin behaviour — use them, say why.
  GIT_ERR="$(gitc rev-parse --git-dir 2>&1 >/dev/null)"
  echo "WARN: git cannot operate on $SOURCE_DIR (${GIT_ERR:-unknown error}); the rubric pin $ASSESS_REF ($REF_SOURCE) is not enforced, using the checkout as is" >&2
elif [ "$CHECKOUT_OWNED" -eq 0 ]; then
  echo "WARN: $SOURCE_DIR is not a git checkout; the rubric pin $ASSESS_REF ($REF_SOURCE) is not enforced" >&2
else
  HEAD_SHA="$(gitc rev-parse HEAD 2>/dev/null)" || HEAD_SHA=""
  AT_PIN=0
  if [ -n "$HEAD_SHA" ] && pin_is_commit "$ASSESS_REF"; then
    case "$HEAD_SHA" in "$ASSESS_REF"*) AT_PIN=1 ;; esac
  fi
  if [ "$AT_PIN" -eq 1 ]; then
    # Already where the pin says: no network, nothing to move.
    echo "assess-rfe at ${HEAD_SHA:0:12} ($REF_SOURCE, already checked out)"
  else
    # Refresh the objects (a detached checkout cannot `pull`); offline, the
    # cached objects may already hold the pin.
    gitc fetch --quiet origin 2>&1 || echo "WARN: assess-rfe fetch failed, using cached objects" >&2
    # A full SHA (GitHub serves reachable commits by name) or a branch/tag
    # override lands in FETCH_HEAD; an abbreviated SHA only resolves locally.
    if gitc fetch --quiet origin "$ASSESS_REF" 2>/dev/null; then
      CHECKOUT_TARGET="FETCH_HEAD"
    else
      CHECKOUT_TARGET="$ASSESS_REF"
    fi
    if CHECKOUT_ERR="$(gitc checkout --quiet --detach "$CHECKOUT_TARGET" 2>&1 >/dev/null)"; then
      HEAD_SHA="$(gitc rev-parse HEAD 2>/dev/null)"
      if pin_is_commit "$ASSESS_REF"; then
        case "$HEAD_SHA" in
          "$ASSESS_REF"*) ;;
          *)
            echo "ERROR: assess-rfe checkout is at $HEAD_SHA, not the pinned $ASSESS_REF ($REF_SOURCE)" >&2
            exit 1
            ;;
        esac
      fi
      echo "assess-rfe at ${HEAD_SHA:0:12} ($REF_SOURCE)"
    elif [ -z "$HEAD_SHA" ]; then
      # No readable HEAD and no way to move: git cannot operate here either.
      echo "WARN: git cannot check out $SOURCE_DIR (${CHECKOUT_ERR:-unknown error}); the rubric pin $ASSESS_REF ($REF_SOURCE) is not enforced, using the checkout as is" >&2
    else
      # A positive mismatch: HEAD is readable, is not the pin, and the pin
      # cannot be reached. git's own message tells a commit the remote lacks
      # from local modifications or a stale index.lock.
      echo "ERROR: could not check out assess-rfe at $ASSESS_REF ($REF_SOURCE) in $SOURCE_DIR (HEAD is ${HEAD_SHA:0:12}): ${CHECKOUT_ERR:-no error text}" >&2
      exit 1
    fi
  fi
fi

# Materialize the checkout as plain files under CONTEXT_DIR. The checkout itself stays
# in the cache: fullsend >= 0.58.0 rejects a target checkout containing a nested .git
# directory before upload (#334). The directory is replaced wholesale, so a nested
# checkout an older run left behind cannot survive into the upload. A checkout git
# cannot operate on (another UID) is copied as found, minus its Git metadata. When no
# source is available (the clone failed, an offline run), a tree already vendored here
# is kept, with any nested Git metadata stripped: destroying it would leave the run with
# nothing to fall back to. The provenance marker is cleared first: it is rewritten only
# when the files came from a readable HEAD, so a branch that does not write it (a kept
# tree, a plain source) cannot leave a stale commit naming a revision nobody read.
# A symlinked .context would send the recursive replace (and the marker) through it, so
# refuse one before anything is deleted.
if [ -L ".context" ]; then
  echo "ERROR: .context is a symlink; refusing to replace the vendored tree through it" >&2
  exit 1
fi
rm -f -- "$WORK_DIR/$CONTEXT_DIR.commit"
if [ -d "$SOURCE_DIR" ] && [ -n "$(ls -A "$SOURCE_DIR" 2>/dev/null)" ]; then
  # Export into a staging sibling and swap it in only after the pipeline succeeds: a
  # failed export must not leave the workspace without the tree it already had.
  remove_stale_stages "$WORK_DIR/$CONTEXT_DIR"
  STAGE="$WORK_DIR/$CONTEXT_DIR.stage.$LOCK_TOKEN"
  if ! rm -rf -- "$STAGE" || ! mkdir -p -- "$STAGE"; then
    echo "ERROR: could not prepare a staging directory for the vendored tree" >&2
    exit 1
  fi
  # One export pipeline: tracked files at HEAD for an owned checkout, everything but .git
  # otherwise (a plain directory, or an owned checkout whose HEAD is unreadable — the
  # WARN path above promises to use its files as found). Neither carries Git metadata.
  if [ "$CHECKOUT_OWNED" -eq 1 ] && [ -n "${HEAD_SHA:-}" ]; then
    export_cmd=(git -C "$SOURCE_DIR" archive --format=tar HEAD)
  else
    export_cmd=(tar -C "$SOURCE_DIR" -cf - --exclude=.git .)
  fi
  if ! ( set -o pipefail; "${export_cmd[@]}" | tar -xf - -C "$STAGE" ); then
    rm -rf -- "$STAGE"
    echo "ERROR: could not materialize assess-rfe from $SOURCE_DIR" >&2
    exit 1
  fi
  if ! rm -rf -- "$CONTEXT_DIR" || ! mv -- "$STAGE" "$CONTEXT_DIR"; then
    rm -rf -- "$STAGE"
    echo "ERROR: could not replace $CONTEXT_DIR with the vendored tree" >&2
    exit 1
  fi
  # Record the commit beside the vendored tree (not inside it, so it stays pristine) for
  # the run report's provenance (AISDLC-193): .context/assess-rfe.commit.
  if [ "$CHECKOUT_OWNED" -eq 1 ] && [ -n "${HEAD_SHA:-}" ]; then
    printf '%s\n' "$HEAD_SHA" > "$WORK_DIR/$CONTEXT_DIR.commit"
  fi
elif [ -d "$CONTEXT_DIR" ]; then
  echo "WARN: no cached assess-rfe checkout at $SOURCE_DIR; keeping the existing $CONTEXT_DIR as is" >&2
  # A legacy kept tree may still be a checkout: read its HEAD before stripping .git, so
  # the report can name the revision the scorer reads.
  KEPT_COMMIT=""
  if KEPT_TOP="$(git -C "$CONTEXT_DIR" rev-parse --show-toplevel 2>/dev/null)" \
    && [ "$(cd "$CONTEXT_DIR" 2>/dev/null && pwd -P)" = "$(cd "$KEPT_TOP" 2>/dev/null && pwd -P)" ]; then
    KEPT_COMMIT="$(git -C "$CONTEXT_DIR" rev-parse HEAD 2>/dev/null)" || KEPT_COMMIT=""
  fi
  find "$CONTEXT_DIR" -name .git -prune -exec rm -rf {} + 2>/dev/null || true
  [ -z "$KEPT_COMMIT" ] || printf '%s\n' "$KEPT_COMMIT" > "$WORK_DIR/$CONTEXT_DIR.commit"
else
  mkdir -p -- "$CONTEXT_DIR"
fi

# Validate that the rubric file exists after cloning
if [ ! -f "$RUBRIC_FILE" ]; then
  echo "ERROR: Rubric file not found at $RUBRIC_FILE after bootstrap" >&2
  exit 1
fi

if [ -n "$TYPE_RUBRIC_PATH" ] && [ ! -f "$CONTEXT_DIR/$TYPE_RUBRIC_PATH" ]; then
  echo "ERROR: Rubric for type '$PIPELINE_TYPE' not found at $CONTEXT_DIR/$TYPE_RUBRIC_PATH after bootstrap" >&2
  echo "       $ASSESS_REPO${ASSESS_RFE_REF:+ @ $ASSESS_RFE_REF} provides no such skill." >&2
  echo "       Set ASSESS_RFE_REPO/ASSESS_RFE_REF to a checkout that has it." >&2
  exit 1
fi

# Copy all skills from the plugin, including their bundled scripts/ so the
# copied SKILL.md's ${CLAUDE_SKILL_DIR}/scripts/... references resolve at
# runtime (scripts are co-located with each SKILL.md as of assess-rfe#5).
VENDORED=("/.context/")
for skill_dir in "$CONTEXT_DIR"/skills/*/; do
  skill_name=$(basename "$skill_dir")
  target=".claude/skills/$skill_name"
  mkdir -p "$target"
  cp -r "$skill_dir". "$target/"
  VENDORED+=("/$target/")
done

# Install agent definitions
if [ -d "$CONTEXT_DIR/agents" ]; then
  mkdir -p .claude/agents
  cp "$CONTEXT_DIR"/agents/*.md .claude/agents/
  for agent_file in "$CONTEXT_DIR"/agents/*.md; do
    VENDORED+=("/.claude/agents/$(basename "$agent_file")")
  done
fi

if [ -n "$TYPE_SCORER_AGENT" ] && [ ! -f ".claude/agents/$TYPE_SCORER_AGENT.md" ]; then
  echo "ERROR: Agent definition .claude/agents/$TYPE_SCORER_AGENT.md not installed by bootstrap" >&2
  echo "       The $PIPELINE_TYPE assess agent launches with subagent_type: $TYPE_SCORER_AGENT;" >&2
  echo "       without it the ASSESS phase never completes." >&2
  exit 1
fi

# Export rubric to artifacts
python3 "$CONTEXT_DIR/skills/export-rubric/scripts/export_rubric.py" 2>/dev/null || true

note_excludes /scripts /types /tmp/ "${VENDORED[@]}"
