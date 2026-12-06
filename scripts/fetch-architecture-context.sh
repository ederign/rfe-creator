#!/bin/bash
# Fetches the latest RHOAI architecture context via sparse checkout.
# Safe to run multiple times — pulls updates if already cloned.
#
# The checkout is kept in a cache OUTSIDE the working directory; only the selected
# sparse paths are copied into .context/architecture-context, without Git metadata.
# fullsend >= 0.58.0 rejects a target checkout containing a nested .git directory
# before upload, and a shallow partial clone cannot ride along as a submodule either
# (issue #334). The cache persists between runs, so repeated runs clone once.
# RFEC_CONTEXT_CACHE overrides the location (tests, CI).

if [ -n "${RFE_SKIP_BOOTSTRAP:-}" ]; then
  echo "RFE_SKIP_BOOTSTRAP set - skipping dependency bootstrapping step"
  exit 0
fi

CONTEXT_DIR=".context/architecture-context"
if [ -n "${RFEC_CONTEXT_CACHE:-}" ]; then
  CACHE_ROOT="$RFEC_CONTEXT_CACHE"
elif [ -n "${XDG_CACHE_HOME:-}" ]; then
  CACHE_ROOT="$XDG_CACHE_HOME/rfe-creator"
elif [ -n "${HOME:-}" ]; then
  CACHE_ROOT="$HOME/.cache/rfe-creator"
else
  CACHE_ROOT="${TMPDIR:-/tmp}/rfe-creator-cache"
fi
SOURCE_DIR="$CACHE_ROOT/architecture-context"
REPO_URL="https://github.com/opendatahub-io/architecture-context"

# A checkout is what git accepts AND whose top level is SOURCE_DIR itself. Without the
# containment check, a plain SOURCE_DIR makes git discover the enclosing repository
# upward — the working checkout, or a cache parent — and operate on that instead.
is_own_checkout() {
  local top
  top="$(git -C "$SOURCE_DIR" rev-parse --show-toplevel 2>/dev/null)" || return 1
  [ "$(cd "$SOURCE_DIR" 2>/dev/null && pwd -P)" = "$(cd "$top" 2>/dev/null && pwd -P)" ]
}

LATEST=$(curl -sL https://api.github.com/repos/opendatahub-io/architecture-context/contents/architecture | python3 -c "import sys,json; entries=json.load(sys.stdin); names=sorted(e['name'] for e in entries if e['name'].startswith('rhoai-')); print(names[-1] if names else '')")

if [ -z "$LATEST" ] || [ "$LATEST" = "null" ]; then
  echo "Could not detect latest architecture version"
  exit 1
fi

if [ -d "$SOURCE_DIR" ] && is_own_checkout; then
  git -C "$SOURCE_DIR" sparse-checkout set "architecture/$LATEST" "overlays"
  git -C "$SOURCE_DIR" pull --quiet
elif [ -d "$SOURCE_DIR" ]; then
  echo "WARN: $SOURCE_DIR is not a git checkout; using it as found" >&2
else
  mkdir -p "$CACHE_ROOT"
  git clone --depth 1 --filter=blob:none --sparse "$REPO_URL" "$SOURCE_DIR"
  git -C "$SOURCE_DIR" sparse-checkout set "architecture/$LATEST" "overlays"
fi

if [ ! -d "$SOURCE_DIR/architecture/$LATEST" ]; then
  echo "Architecture $LATEST not found in $SOURCE_DIR" >&2
  exit 1
fi

# Replace the vendored copy wholesale so a nested checkout (or stale version) left by an
# older run cannot survive into the upload.
rm -rf -- "$CONTEXT_DIR"
mkdir -p -- "$CONTEXT_DIR/architecture"
cp -R "$SOURCE_DIR/architecture/$LATEST" "$CONTEXT_DIR/architecture/"
if [ -d "$SOURCE_DIR/overlays" ]; then
  cp -R "$SOURCE_DIR/overlays" "$CONTEXT_DIR/overlays"
fi

echo "$LATEST" > "$CONTEXT_DIR/LATEST_VERSION"
echo "Architecture context ready: $CONTEXT_DIR/architecture/$LATEST"
