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
#      agents and skills into .claude/; exports the rubric. (The architecture context
#      is fetched by scripts/fetch-architecture-context.sh, SETUP's second command.)
#      The fetch goes into a private per-run temporary directory outside the working
#      tree and only plain files are copied into .context/ (fullsend >= 0.58.0 rejects
#      a checkout containing a nested .git, issue #334), so each run fetches; a full-SHA
#      pin already vendored is reused without the network.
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

# fullsend >= 0.58.0 rejects a target checkout containing a nested .git directory before
# upload (#334), so no Git checkout may live under the working directory. Each run fetches
# the rubric repository into a private temporary directory outside the tree, copies the
# pinned revision out as plain files, and deletes the temporary directory on exit: there is
# no persistent cache outside the workspace; a tree already vendored at a full-SHA pin is
# reused without the network. What the workspace keeps is the files in
# .context/assess-rfe and the revision beside them in .context/assess-rfe.commit, which the
# run report reads as provenance (AISDLC-193).
MARKER="$CONTEXT_DIR.commit"

# An inherited repository location would send every git command below (the temporary
# repository's init, remote, fetch and checkout, the legacy checkout's HEAD read) to the
# caller's repository instead, silently rewriting it. The closing note_excludes then finds
# the working directory's own repository from the cwd, which is the one it records into.
unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_OBJECT_DIRECTORY GIT_COMMON_DIR

pin_is_full_commit() {
  # Only a full 40-hex pin can be trusted from the marker alone: an abbreviated SHA, a
  # branch, a tag, and even a hex-named tag like `cafe` must be fetched to be resolved.
  case "$1" in '' | *[!0-9a-f]*) return 1 ;; esac
  [ "${#1}" -eq 40 ]
}

read_marker() {
  # The recorded revision, when it is a well-formed 40-hex commit; nothing otherwise.
  [ -f "$MARKER" ] || return 0
  local value
  value="$(cat "$MARKER" 2>/dev/null)" || return 0
  pin_is_full_commit "$value" || return 0
  printf '%s\n' "$value"
}

remove_stale_stages() {
  # A stage left by a run killed mid-export would otherwise be uploaded with the checkout.
  # Each stage is named after its run's pid: a live run's stage is left alone (kill -0
  # fails with EPERM for another user's live process, so ps is the fallback), and a suffix
  # that is not a pid is not ours to remove.
  local stage pid
  for stage in "$1".stage.*; do
    [ -e "$stage" ] || continue
    pid="${stage##*.stage.}"
    case "$pid" in '' | *[!0-9]*) continue ;; esac
    kill -0 "$pid" 2>/dev/null || ps -p "$pid" >/dev/null 2>&1 || rm -rf -- "$stage"
  done
}

pin_is_commit() {
  # A commit pin is all-hex, at least 7 characters, and resolves to a commit whose id starts
  # with it. Anything else — a branch, a tag, even a hex-named one like `cafe` — is a ref
  # name with nothing to compare HEAD against. $1 is the repository to resolve in.
  local repo="$1" ref="$2" id
  case "$ref" in *[!0-9a-f]*) return 1 ;; esac
  [ "${#ref}" -ge 7 ] || return 1
  id="$(git -C "$repo" rev-parse --verify -q "$ref^{commit}" 2>/dev/null)" || return 1
  case "$id" in "$ref"*) return 0 ;; *) return 1 ;; esac
}

# The read-only fast path below may look through a symlinked .context (an eval workspace
# that links the checkout's). Anything that replaces or removes the tree refuses one first,
# since the recursive replace would otherwise delete files outside the working directory.
if [ -L ".context" ]; then
  CONTEXT_IS_SYMLINK=1
else
  CONTEXT_IS_SYMLINK=""
fi

# Fast path, no network: a full-SHA pin already vendored is exactly what the marker says.
# Abbreviated SHAs, branches and tags always fetch (a hex-named tag must never match here).
# A nested .git that survived an offline strip forces the fetch-and-replace path instead.
if pin_is_full_commit "$ASSESS_REF" && [ -d "$CONTEXT_DIR" ] && [ ! -e "$CONTEXT_DIR/.git" ] \
  && [ "$(read_marker)" = "$ASSESS_REF" ]; then
  # Sweep here too: a run killed mid-export leaves its stage behind while the old marker
  # still matches the pin, so this fast path is the one the next run takes. Not through a
  # symlinked .context, where a delete would reach outside the working directory.
  [ -n "$CONTEXT_IS_SYMLINK" ] || remove_stale_stages "$CONTEXT_DIR"
  echo "assess-rfe at ${ASSESS_REF:0:12} ($REF_SOURCE, already vendored)"
else
  if [ -n "$CONTEXT_IS_SYMLINK" ]; then
    LINKED_CHECKOUT="$(cd .context 2>/dev/null && dirname "$(pwd -P)")" || LINKED_CHECKOUT="the checkout .context links to"
    if pin_is_full_commit "$ASSESS_REF"; then
      echo "ERROR: .context is a symlink; refusing to replace the vendored tree through it. Run 'bash scripts/bootstrap.sh --type $PIPELINE_TYPE' in $LINKED_CHECKOUT, then retry" >&2
    else
      # Only a full SHA can take the fast path, so re-bootstrapping the checkout cannot help.
      echo "ERROR: .context is a symlink and $ASSESS_REF ($REF_SOURCE) is a branch, tag or abbreviated pin, which cannot be served through a linked .context. Set ASSESS_RFE_REF to the full commit in $LINKED_CHECKOUT/.context/assess-rfe.commit, or run from $LINKED_CHECKOUT" >&2
    fi
    exit 1
  fi
  remove_stale_stages "$CONTEXT_DIR"
  TMP="$(mktemp -d "${TMPDIR:-/tmp}/rfe-creator-assess.XXXXXX")" || {
    echo "ERROR: could not create a temporary directory for the assess-rfe fetch" >&2
    exit 1
  }
  trap 'rm -rf -- "$TMP"' EXIT
  echo "fetching assess-rfe from $ASSESS_REPO ($REPO_SOURCE)"
  if ! git init -q "$TMP/src" || ! git -C "$TMP/src" remote add origin "$ASSESS_REPO"; then
    echo "ERROR: could not prepare the temporary assess-rfe repository in $TMP" >&2
    exit 1
  fi
  FETCH_FAILED=""
  # A shallow fetch serves a branch, tag or full SHA (GitHub serves reachable commits by
  # name) into FETCH_HEAD; an abbreviated SHA, or a server that refuses a SHA want, needs
  # the full fetch, after which the ref resolves locally. Neither is the network's failure.
  # --quiet does not silence a refused want's `fatal:` line, so git's errors are kept and
  # shown only when the full fetch fails too.
  if git -C "$TMP/src" fetch --quiet --depth 1 origin "$ASSESS_REF" 2>"$TMP/fetch.err"; then
    TARGET="FETCH_HEAD"
  elif git -C "$TMP/src" fetch --quiet origin 2>>"$TMP/fetch.err"; then
    TARGET="$ASSESS_REF"
  else
    FETCH_FAILED=1
    cat -- "$TMP/fetch.err" >&2
  fi
  if [ -z "$FETCH_FAILED" ]; then
    if ! CHECKOUT_ERR="$(git -C "$TMP/src" checkout --quiet --detach "$TARGET" 2>&1 >/dev/null)"; then
      echo "ERROR: could not check out assess-rfe at $ASSESS_REF ($REF_SOURCE) in the fetched repository: ${CHECKOUT_ERR:-no error text}" >&2
      exit 1
    fi
    HEAD_SHA="$(git -C "$TMP/src" rev-parse HEAD 2>/dev/null)" || HEAD_SHA=""
    if [ -z "$HEAD_SHA" ]; then
      echo "ERROR: could not read the fetched assess-rfe revision for $ASSESS_REF ($REF_SOURCE)" >&2
      exit 1
    fi
    if pin_is_commit "$TMP/src" "$ASSESS_REF"; then
      case "$HEAD_SHA" in
        "$ASSESS_REF"*) ;;
        *)
          echo "ERROR: assess-rfe checkout is at $HEAD_SHA, not the pinned $ASSESS_REF ($REF_SOURCE)" >&2
          exit 1
          ;;
      esac
    fi
    # Export into a staging sibling and swap it in only after the archive pipeline
    # succeeds: a failed export must not leave the workspace without the tree it had.
    # `git archive HEAD` carries no Git metadata, so the copy has no nested .git.
    STAGE="$CONTEXT_DIR.stage.$$"
    if ! rm -rf -- "$STAGE" || ! mkdir -p -- "$STAGE"; then
      echo "ERROR: could not prepare a staging directory for the vendored tree" >&2
      exit 1
    fi
    if ! ( set -o pipefail; git -C "$TMP/src" archive --format=tar HEAD | tar -xf - -C "$STAGE" ); then
      rm -rf -- "$STAGE"
      echo "ERROR: could not materialize assess-rfe from the fetched repository" >&2
      exit 1
    fi
    # Delete the old marker before the swap and write the new one after it, so a crash
    # leaves no marker (unknown provenance), never a stale one.
    if ! rm -f -- "$MARKER" || ! rm -rf -- "$CONTEXT_DIR" || ! mv -- "$STAGE" "$CONTEXT_DIR"; then
      rm -rf -- "$STAGE"
      echo "ERROR: could not replace $CONTEXT_DIR with the vendored tree" >&2
      exit 1
    fi
    if ! printf '%s\n' "$HEAD_SHA" > "$MARKER"; then
      echo "WARN: could not record the vendored assess-rfe revision in $MARKER; the run report's rubric commit will be null" >&2
    fi
    echo "assess-rfe at ${HEAD_SHA:0:12} ($REF_SOURCE)"
  else
    # Offline. A tree already vendored is kept. A legacy checkout's HEAD is read before its
    # .git is stripped (the upload rejects it), but only when git reports that checkout
    # itself as the top level — otherwise git would walk upward into the enclosing
    # repository and attribute its HEAD to the vendored files (the latent bug of #334).
    KEPT=""
    if [ -d "$CONTEXT_DIR" ]; then
      if KEPT_TOP="$(git -C "$CONTEXT_DIR" rev-parse --show-toplevel 2>/dev/null)" \
        && [ "$(cd "$CONTEXT_DIR" 2>/dev/null && pwd -P)" = "$(cd "$KEPT_TOP" 2>/dev/null && pwd -P)" ]; then
        KEPT="$(git -C "$CONTEXT_DIR" rev-parse HEAD 2>/dev/null)" || KEPT=""
      fi
      find "$CONTEXT_DIR" -name .git -prune -exec rm -rf {} + 2>/dev/null || true
      # Unlink first, as the success path does, so the write never follows a link there.
      [ -z "$KEPT" ] || { rm -f -- "$MARKER"; printf '%s\n' "$KEPT" > "$MARKER"; }
    fi
    # A full-SHA pin that the vendored tree demonstrably does not satisfy is the positive
    # mismatch main refused; an unknown provenance (no tree, no marker) stays a warning.
    # A marker with no tree beside it (update-deps removed the tree but not the marker)
    # names nothing, so it is not a mismatch.
    if pin_is_full_commit "$ASSESS_REF" && [ -d "$CONTEXT_DIR" ]; then
      VENDORED_COMMIT="$(read_marker)"
      if [ -n "$VENDORED_COMMIT" ] && [ "$VENDORED_COMMIT" != "$ASSESS_REF" ]; then
        echo "ERROR: assess-rfe pin $ASSESS_REF ($REF_SOURCE) is unreachable offline and the vendored tree is at $VENDORED_COMMIT" >&2
        exit 1
      fi
    fi
    echo "WARN: assess-rfe fetch failed; using the existing $CONTEXT_DIR (pin $ASSESS_REF ($REF_SOURCE) not verified)" >&2
  fi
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
