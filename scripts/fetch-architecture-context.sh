#!/bin/bash
# Fetches the latest RHOAI architecture context via a sparse clone.
#
# fullsend >= 0.58.0 rejects a target checkout containing a nested .git directory before
# upload (#334), so the clone lives in a private per-run temporary directory outside the
# working tree and only the selected sparse paths are copied into .context/, without Git
# metadata. The temporary directory is deleted on exit; there is no persistent cache.

if [ -n "${RFE_SKIP_BOOTSTRAP:-}" ]; then
  echo "RFE_SKIP_BOOTSTRAP set - skipping dependency bootstrapping step"
  exit 0
fi

CONTEXT_DIR=".context/architecture-context"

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
  REFRESH="Refresh it with 'bash scripts/fetch-architecture-context.sh' in $LINKED_CHECKOUT"
  if KEPT_VERSION="$(cat "$CONTEXT_DIR/LATEST_VERSION" 2>/dev/null)" && [ -n "$KEPT_VERSION" ]; then
    echo "WARN: .context links $LINKED_CHECKOUT/.context; keeping its architecture context ($KEPT_VERSION). $REFRESH" >&2
    exit 0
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

LATEST=$(curl -sL https://api.github.com/repos/opendatahub-io/architecture-context/contents/architecture | python3 -c "
import json, re, sys
entries = json.load(sys.stdin)
pattern = re.compile(r'rhoai-([0-9]+(?:\.[0-9]+)*)(?:-([A-Za-z0-9._-]+))?$')
def key(name):
    match = pattern.fullmatch(name)
    numbers = tuple(int(part) for part in match.group(1).split('.'))
    suffix = match.group(2)
    if suffix is None:
        # A bare rhoai-X.Y directory (a GA corpus) outranks its own
        # suffixed (-ea.N) early-access siblings at the same version.
        return (numbers, 1, ())
    suffix_key = tuple((1, int(part)) if part.isdigit() else (0, part)
                       for part in re.split(r'([0-9]+)', suffix) if part)
    return (numbers, 0, suffix_key)
names = [entry['name'] for entry in entries
         if isinstance(entry, dict) and isinstance(entry.get('name'), str)
         and entry.get('type', 'dir') == 'dir'
         and pattern.fullmatch(entry['name'])]
print(max(names, key=key) if names else '')
")

if [ -z "$LATEST" ] || [ "$LATEST" = "null" ]; then
  echo "Could not detect latest architecture version"
  exit 1
fi

TMP="$(mktemp -d "${TMPDIR:-/tmp}/rfe-creator-arch.XXXXXX")" || {
  echo "ERROR: could not create a temporary directory for the architecture-context fetch" >&2
  exit 1
}
trap 'rm -rf -- "$TMP"' EXIT

if ! git clone --depth 1 --filter=blob:none --sparse https://github.com/opendatahub-io/architecture-context "$TMP/src" \
  || ! git -C "$TMP/src" sparse-checkout set "architecture/$LATEST" "overlays" \
  || [ ! -d "$TMP/src/architecture/$LATEST" ]; then
  echo "ERROR: could not fetch architecture/$LATEST; keeping the existing $CONTEXT_DIR" >&2
  exit 1
fi

# Vendor only the selected paths; --exclude=.git keeps the copy free of Git metadata
# whatever the source holds.
PATHS=("architecture/$LATEST")
[ -d "$TMP/src/overlays" ] && PATHS+=("overlays")
STAGE="$CONTEXT_DIR.stage.$$"
if ! rm -rf -- "$STAGE" || ! mkdir -p -- "$STAGE"; then
  echo "ERROR: could not prepare a staging directory for the architecture context" >&2
  exit 1
fi
if ! ( set -o pipefail; tar -C "$TMP/src" -cf - --exclude=.git "${PATHS[@]}" | tar -xf - -C "$STAGE" ); then
  rm -rf -- "$STAGE"
  echo "ERROR: could not copy architecture/$LATEST into $CONTEXT_DIR" >&2
  exit 1
fi
if ! printf '%s\n' "$LATEST" > "$STAGE/LATEST_VERSION"; then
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

echo "Architecture context ready: $CONTEXT_DIR/architecture/$LATEST"
