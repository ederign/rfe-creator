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

# A symlinked .context would send the recursive replace through it, so refuse one before
# anything is deleted.
if [ -L ".context" ]; then
  echo "ERROR: .context is a symlink; refusing to replace the vendored tree through it" >&2
  exit 1
fi

# Sweep before the version lookup and the fetch: a run killed mid-export leaves its stage
# behind, and the next run may fail (or be refused) before reaching the staging step below.
remove_stale_stages "$CONTEXT_DIR"

# A legacy sparse clone keeps its .git, which a failed refresh below would otherwise leave
# for the upload to reject. A successful refresh replaces the tree anyway; a failed one
# keeps the content files without the metadata.
[ -d "$CONTEXT_DIR" ] && find "$CONTEXT_DIR" -name .git -prune -exec rm -rf {} +

LATEST=$(curl -sL https://api.github.com/repos/opendatahub-io/architecture-context/contents/architecture | python3 -c "import sys,json; entries=json.load(sys.stdin); names=sorted(e['name'] for e in entries if e['name'].startswith('rhoai-')); print(names[-1] if names else '')")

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
