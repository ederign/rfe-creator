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
# The cache persists between runs, so repeated runs clone once. RFEC_CONTEXT_CACHE overrides
# the location (tests, CI). No shared /tmp fallback: a predictable path another user can plant
# would be copied into the workspace.
if [ -n "${RFEC_CONTEXT_CACHE:-}" ]; then
  CACHE_ROOT="$RFEC_CONTEXT_CACHE"
elif [ -n "${XDG_CACHE_HOME:-}" ]; then
  CACHE_ROOT="$XDG_CACHE_HOME/rfe-creator"
elif [ -n "${HOME:-}" ]; then
  CACHE_ROOT="$HOME/.cache/rfe-creator"
else
  echo "ERROR: cannot locate a user cache directory (HOME and XDG_CACHE_HOME are unset)" >&2
  echo "       Set RFEC_CONTEXT_CACHE to a path outside the working directory." >&2
  exit 2
fi
# The cache must stay outside the upload target: the fullsend target when the host sets
# one, and the enclosing repository. A local run in a plain directory has no upload.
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
  exit 2
fi
CACHE_REAL="$(cd "$CACHE_ROOT" && pwd -P)"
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
REPO_SLUG="opendatahub-io/architecture-context"
SOURCE_DIR="$CACHE_ROOT/architecture-context"
REPO_URL="https://github.com/$REPO_SLUG"

# Serialize the shared cache: concurrent runs on this host otherwise race on the clone,
# the sparse checkout and the materialization. mkdir is atomic and portable where flock is
# not. Reclamation runs under a second mutex and re-reads the holder there, so two waiters
# cannot delete a replacement lock.
CACHE_LOCK="$CACHE_ROOT/.lock.architecture-context"
CACHE_LOCK_HELD=0
acquire_cache_lock() {
  local waited=0 holder="" reclaimer=""
  chmod 700 "$CACHE_ROOT" 2>/dev/null || true
  while ! mkdir "$CACHE_LOCK" 2>/dev/null; do
    waited=$((waited + 1))
    if [ "$waited" -ge "${RFEC_CONTEXT_LOCK_TIMEOUT:-600}" ]; then
      echo "ERROR: timed out waiting for the dependency cache lock $CACHE_LOCK" >&2
      exit 1
    fi
    if mkdir "$CACHE_LOCK.reclaim" 2>/dev/null; then
      # Record the reclaim holder's pid, so a reclaimer killed mid-window is reclaimed.
      printf '%s\n' "$$" > "$CACHE_LOCK.reclaim/pid" 2>/dev/null || true
      holder=""
      [ -s "$CACHE_LOCK/pid" ] && holder="$(cat "$CACHE_LOCK/pid" 2>/dev/null)"
      if { [ -n "$holder" ] && ! kill -0 "$holder" 2>/dev/null; } \
        || { [ -z "$holder" ] && [ "$waited" -ge 5 ]; }; then
        echo "WARN: removing stale dependency cache lock $CACHE_LOCK (pid ${holder:-none})" >&2
        rm -rf -- "$CACHE_LOCK"
        rm -rf -- "$CACHE_LOCK.reclaim"
        continue
      fi
      rm -rf -- "$CACHE_LOCK.reclaim"
    else
      # Another reclaimer holds (or died holding) the reclaim mutex.
      reclaimer=""
      [ -s "$CACHE_LOCK.reclaim/pid" ] \
        && reclaimer="$(cat "$CACHE_LOCK.reclaim/pid" 2>/dev/null)"
      if { [ -n "$reclaimer" ] && ! kill -0 "$reclaimer" 2>/dev/null; } \
        || { [ -z "$reclaimer" ] && [ "$waited" -ge 5 ]; }; then
        echo "WARN: removing stale dependency cache reclaim lock (pid ${reclaimer:-none})" >&2
        rm -rf -- "$CACHE_LOCK.reclaim"
        continue
      fi
    fi
    sleep 1
  done
  if ! printf '%s\n' "$$" > "$CACHE_LOCK/pid" 2>/dev/null; then
    rm -rf -- "$CACHE_LOCK"
    echo "ERROR: could not record the dependency cache lock pid in $CACHE_LOCK" >&2
    exit 1
  fi
  CACHE_LOCK_HELD=1
}
release_cache_lock() {
  # Delete only our own lock: a reclaimer may have replaced it while we held it.
  if [ "${CACHE_LOCK_HELD:-0}" = 1 ] \
    && [ "$(cat "$CACHE_LOCK/pid" 2>/dev/null)" = "$$" ]; then
    rm -rf -- "$CACHE_LOCK"
  fi
  return 0
}

# A checkout is what git accepts AND whose top level is SOURCE_DIR itself. Without the
# containment check, a plain SOURCE_DIR makes git discover the enclosing repository
# upward — the working checkout, or a cache parent — and operate on that instead.
is_own_checkout() {
  local top
  top="$(git -C "$SOURCE_DIR" rev-parse --show-toplevel 2>/dev/null)" || return 1
  [ "$(cd "$SOURCE_DIR" 2>/dev/null && pwd -P)" = "$(cd "$top" 2>/dev/null && pwd -P)" ]
}

LATEST=$(curl -sL "https://api.github.com/repos/$REPO_SLUG/contents/architecture" | python3 -c "import sys,json; entries=json.load(sys.stdin); names=sorted(e['name'] for e in entries if e['name'].startswith('rhoai-')); print(names[-1] if names else '')")

if [ -z "$LATEST" ] || [ "$LATEST" = "null" ]; then
  echo "Could not detect latest architecture version"
  exit 1
fi

acquire_cache_lock
trap release_cache_lock EXIT
if [ -n "${RFEC_CONTEXT_REFRESH:-}" ] && [ -d "$SOURCE_DIR" ]; then
  echo "refreshing architecture-context cache at $SOURCE_DIR"
  rm -rf -- "$SOURCE_DIR"
fi

if [ -d "$SOURCE_DIR" ] && is_own_checkout; then
  git -C "$SOURCE_DIR" sparse-checkout set "architecture/$LATEST" "overlays"
  git -C "$SOURCE_DIR" pull --quiet
elif [ -d "$SOURCE_DIR" ]; then
  echo "WARN: $SOURCE_DIR is not a git checkout; using it as found" >&2
else
  git clone --depth 1 --filter=blob:none --sparse "$REPO_URL" "$SOURCE_DIR"
  git -C "$SOURCE_DIR" sparse-checkout set "architecture/$LATEST" "overlays"
fi

# A symlinked .context would send the recursive replace through it, so refuse one first.
if [ -L ".context" ]; then
  echo "ERROR: .context is a symlink; refusing to replace the vendored tree through it" >&2
  exit 1
fi

if [ ! -d "$SOURCE_DIR/architecture/$LATEST" ]; then
  # No source (the clone failed, an offline run): keep a tree already vendored for this
  # version rather than leaving the caller without context.
  if [ -d "$CONTEXT_DIR/architecture/$LATEST" ]; then
    echo "WARN: no cached architecture context at $SOURCE_DIR; keeping the existing $CONTEXT_DIR as is" >&2
    find "$CONTEXT_DIR" -name .git -prune -exec rm -rf {} + 2>/dev/null || true
    echo "$LATEST" > "$CONTEXT_DIR/LATEST_VERSION" || {
      echo "ERROR: could not write $CONTEXT_DIR/LATEST_VERSION" >&2
      exit 1
    }
    echo "Architecture context ready: $CONTEXT_DIR/architecture/$LATEST"
    exit 0
  fi
  echo "ERROR: Architecture $LATEST not found in $SOURCE_DIR" >&2
  exit 1
fi

# Replace the vendored copy wholesale so a nested checkout (or stale version) left by an
# older run cannot survive into the upload, and export the selected paths in one pass with
# .git excluded (a reused cache may hold an untracked nested checkout under them).
copy_paths=("architecture/$LATEST")
[ -d "$SOURCE_DIR/overlays" ] && copy_paths+=("overlays")
if ! rm -rf -- "$CONTEXT_DIR" \
  || ! mkdir -p -- "$CONTEXT_DIR" \
  || ! ( set -o pipefail; tar -C "$SOURCE_DIR" -cf - --exclude=.git "${copy_paths[@]}" | tar -xf - -C "$WORK_DIR/$CONTEXT_DIR" ); then
  echo "ERROR: could not materialize the architecture context into $CONTEXT_DIR" >&2
  exit 1
fi

echo "$LATEST" > "$CONTEXT_DIR/LATEST_VERSION" || {
  echo "ERROR: could not write $CONTEXT_DIR/LATEST_VERSION" >&2
  exit 1
}
echo "Architecture context ready: $CONTEXT_DIR/architecture/$LATEST"
