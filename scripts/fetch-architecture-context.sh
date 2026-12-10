#!/bin/bash
# Fetches architecture context via a sparse clone: the latest RHOAI context by default, or a
# type's own source with --repo/--path/--dest (pipeline.context_sources).
#
# fullsend >= 0.58.0 rejects a target checkout containing a nested .git directory before
# upload (#334), so the clone lives in a private per-run temporary directory outside the
# working tree and only the selected sparse paths are copied into .context/, without Git
# metadata. The temporary directory is deleted on exit; there is no persistent cache.

if [ -n "${RFE_SKIP_BOOTSTRAP:-}" ]; then
  echo "RFE_SKIP_BOOTSTRAP set - skipping dependency bootstrapping step"
  exit 0
fi

# Per-type source: a work-item type whose architecture context lives in its application's
# own repository names it in its descriptor's pipeline.context_sources args
# (--repo <url> --path <dir in that repo> --dest <dir under .context/>); the type's feasibility
# prompt reads <dest>/<path>. With no arguments the RHOAI default below applies, unchanged.
REPO=""
SUBPATH=""
DEST=""
while [ $# -gt 0 ]; do
  case "$1" in
    --repo|--path|--dest)
      if [ $# -lt 2 ]; then
        echo "ERROR: $1 needs a value" >&2
        exit 2
      fi
      case "$1" in
        --repo) REPO="$2" ;;
        --path) SUBPATH="$2" ;;
        --dest) DEST="$2" ;;
      esac
      shift 2
      ;;
    *) echo "ERROR: unknown argument '$1' (expected --repo, --path, --dest)" >&2; exit 2 ;;
  esac
done

if [ -n "$REPO$SUBPATH$DEST" ]; then
  if [ -z "$REPO" ] || [ -z "$SUBPATH" ] || [ -z "$DEST" ]; then
    echo "ERROR: --repo, --path and --dest go together" >&2
    exit 2
  fi
  case "$DEST" in
    *..*) echo "ERROR: --dest must not contain '..' (got '$DEST')" >&2; exit 2 ;;
    .context/?*) ;;
    *) echo "ERROR: --dest must be under .context/ (got '$DEST')" >&2; exit 2 ;;
  esac
  case "$SUBPATH" in
    *..*|/*) echo "ERROR: --path must be relative, without '..' (got '$SUBPATH')" >&2; exit 2 ;;
  esac
  for value in "$REPO" "$SUBPATH" "$DEST"; do
    case "$value" in
      -*) echo "ERROR: an argument value must not start with '-' (got '$value')" >&2; exit 2 ;;
    esac
  done
  # Only a source a registered type declares (its pipeline.context_sources architecture-context
  # entry, rendered as the ARCH_FETCH launch var) may be fetched: the allowlist entry for this
  # script with arguments must not let an agent clone an arbitrary repository.
  requested="bash scripts/fetch-architecture-context.sh --repo $REPO --path $SUBPATH --dest $DEST"
  types="$(python3 scripts/type_registry.py list)" || exit 2
  registered=""
  for t in $types; do
    declared="$(python3 scripts/type_registry.py launch-vars "$t" review | sed -n 's/^ARCH_FETCH=//p')"
    if [ "$declared" = "$requested" ]; then
      registered="$t"
      break
    fi
  done
  if [ -z "$registered" ]; then
    echo "ERROR: no registered type declares this architecture source (--repo $REPO --path $SUBPATH --dest $DEST)" >&2
    exit 2
  fi
  CONTEXT_DIR="${DEST%/}"
else
  REPO="https://github.com/opendatahub-io/architecture-context"
  CONTEXT_DIR=".context/architecture-context"
fi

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

# A symlinked .context (every local eval case workspace links the checkout's) would send the
# recursive replace through it, so nothing is deleted or refreshed through one: a tree the
# checkout already holds is kept with a warning, and a missing one is an error. Either way
# the message names the checkout to refresh.
if [ -L ".context" ]; then
  LINKED_CHECKOUT="$(cd .context 2>/dev/null && dirname "$(pwd -P)")" || LINKED_CHECKOUT="the checkout .context links to"
  if [ -n "$SUBPATH" ]; then
    REFRESH="Refresh it with 'bash scripts/fetch-architecture-context.sh --repo $REPO --path $SUBPATH --dest $DEST' in $LINKED_CHECKOUT"
    if [ -d "$CONTEXT_DIR/$SUBPATH" ]; then
      echo "WARN: .context links $LINKED_CHECKOUT/.context; keeping its $CONTEXT_DIR/$SUBPATH. $REFRESH" >&2
      exit 0
    fi
  else
    REFRESH="Refresh it with 'bash scripts/fetch-architecture-context.sh' in $LINKED_CHECKOUT"
    if KEPT_VERSION="$(cat "$CONTEXT_DIR/LATEST_VERSION" 2>/dev/null)" && [ -n "$KEPT_VERSION" ]; then
      echo "WARN: .context links $LINKED_CHECKOUT/.context; keeping its architecture context ($KEPT_VERSION). $REFRESH" >&2
      exit 0
    fi
  fi
  echo "ERROR: .context links $LINKED_CHECKOUT/.context, which holds no architecture context. $REFRESH" >&2
  exit 1
fi

# An inherited repository location would send the clone's sparse-checkout and every other
# git command below to the caller's repository instead.
unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_OBJECT_DIRECTORY GIT_COMMON_DIR

# Sweep before the version lookup and the fetch: a run killed mid-export leaves its stage
# behind, and the next run may fail (or be refused) before reaching the staging step below.
remove_stale_stages "$CONTEXT_DIR"

# A legacy sparse clone keeps its .git, which a failed refresh below would otherwise leave
# for the upload to reject. A successful refresh replaces the tree anyway; a failed one
# keeps the content files without the metadata.
[ -d "$CONTEXT_DIR" ] && find "$CONTEXT_DIR" -name .git -prune -exec rm -rf {} +

if [ -n "$SUBPATH" ]; then
  # A type's own source: the one directory it names, no version lookup.
  LATEST=""
  REQUIRED="$SUBPATH"
  SPARSE=("$SUBPATH")
else
  LATEST=$(curl -sL https://api.github.com/repos/opendatahub-io/architecture-context/contents/architecture | python3 -c "import sys,json; entries=json.load(sys.stdin); names=sorted(e['name'] for e in entries if e['name'].startswith('rhoai-')); print(names[-1] if names else '')")

  if [ -z "$LATEST" ] || [ "$LATEST" = "null" ]; then
    echo "Could not detect latest architecture version"
    exit 1
  fi
  REQUIRED="architecture/$LATEST"
  SPARSE=("architecture/$LATEST" "overlays")
fi

TMP="$(mktemp -d "${TMPDIR:-/tmp}/rfe-creator-arch.XXXXXX")" || {
  echo "ERROR: could not create a temporary directory for the architecture-context fetch" >&2
  exit 1
}
trap 'rm -rf -- "$TMP"' EXIT

if ! git clone --depth 1 --filter=blob:none --sparse -- "$REPO" "$TMP/src" \
  || ! git -C "$TMP/src" sparse-checkout set "${SPARSE[@]}" \
  || [ ! -d "$TMP/src/$REQUIRED" ]; then
  echo "ERROR: could not fetch $REQUIRED from $REPO; keeping the existing $CONTEXT_DIR" >&2
  exit 1
fi

# Vendor only the selected paths; --exclude=.git keeps the copy free of Git metadata
# whatever the source holds.
PATHS=("$REQUIRED")
[ -z "$SUBPATH" ] && [ -d "$TMP/src/overlays" ] && PATHS+=("overlays")
STAGE="$CONTEXT_DIR.stage.$$"
if ! rm -rf -- "$STAGE" || ! mkdir -p -- "$STAGE"; then
  echo "ERROR: could not prepare a staging directory for the architecture context" >&2
  exit 1
fi
if ! ( set -o pipefail; tar -C "$TMP/src" -cf - --exclude=.git "${PATHS[@]}" | tar -xf - -C "$STAGE" ); then
  rm -rf -- "$STAGE"
  echo "ERROR: could not copy $REQUIRED into $CONTEXT_DIR" >&2
  exit 1
fi
if [ -n "$LATEST" ] && ! printf '%s\n' "$LATEST" > "$STAGE/LATEST_VERSION"; then
  rm -rf -- "$STAGE"
  echo "ERROR: could not record the architecture version in $CONTEXT_DIR" >&2
  exit 1
fi
# Swap the new tree in only after the export succeeded, so a failed fetch or export keeps
# the tree the previous run left.
if ! rm -rf -- "$CONTEXT_DIR" || ! mv -- "$STAGE" "$CONTEXT_DIR"; then
  rm -rf -- "$STAGE"
  echo "ERROR: could not replace $CONTEXT_DIR with the fetched tree" >&2
  exit 1
fi

echo "Architecture context ready: $CONTEXT_DIR/$REQUIRED"
