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
  echo "       Set RFEC_CONTEXT_CACHE to a writable directory outside the repository." >&2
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
  echo "       Set RFEC_CONTEXT_CACHE to a writable directory outside the repository." >&2
  exit 2
fi
# Restrict only a directory this run created: an override may name an existing shared
# directory (a CI temp dir, a team cache) whose mode is not ours to change.
[ "${#MISSING_DIRS[@]}" -eq 0 ] || chmod 700 "$CACHE_ROOT" 2>/dev/null || true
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
# the sparse checkout and the materialization. The lock is a symlink whose target names
# its holder (host:pid): `ln -s` creates the lock and records the holder in one atomic
# step, so a held lock never looks ownerless. A lock whose holder is gone (a killed run)
# is reclaimed under a second symlink mutex that re-reads the holder before removing it.
CACHE_LOCK="$SOURCE_DIR.lock"
CACHE_LOCK_HELD=0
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

clone_source() {
  if git clone --depth 1 --filter=blob:none --sparse "$REPO_URL" "$SOURCE_DIR" \
    && git -C "$SOURCE_DIR" sparse-checkout set "architecture/$LATEST" "overlays"; then
    : > "$CACHE_OK"
  fi
}

LATEST=$(curl -sL "https://api.github.com/repos/$REPO_SLUG/contents/architecture" | python3 -c "import sys,json; entries=json.load(sys.stdin); names=sorted(e['name'] for e in entries if e['name'].startswith('rhoai-')); print(names[-1] if names else '')")

if [ -z "$LATEST" ] || [ "$LATEST" = "null" ]; then
  echo "Could not detect latest architecture version"
  exit 1
fi

acquire_cache_lock
trap release_cache_lock EXIT

# A cache entry is trusted only once its completion marker ($SOURCE_DIR.ok) exists: the
# marker is written after a clone succeeds and removed before an entry is deleted, so an
# entry without it is an interrupted clone or refresh, and is removed and cloned again.
CACHE_OK="$SOURCE_DIR.ok"
CLONED=0
if [ -n "${RFEC_CONTEXT_REFRESH:-}" ] && [ -e "$SOURCE_DIR" ]; then
  echo "refreshing architecture-context cache at $SOURCE_DIR"
  rm -f -- "$CACHE_OK"
  remove_cache_entry "$SOURCE_DIR"
elif [ -e "$SOURCE_DIR" ] && [ ! -e "$CACHE_OK" ] && [ -O "$SOURCE_DIR" ]; then
  echo "WARN: incomplete architecture-context cache entry at $SOURCE_DIR (interrupted clone or refresh); cloning again" >&2
  remove_cache_entry "$SOURCE_DIR"
fi

if [ -d "$SOURCE_DIR" ] && is_own_checkout; then
  git -C "$SOURCE_DIR" sparse-checkout set "architecture/$LATEST" "overlays"
  git -C "$SOURCE_DIR" pull --quiet
elif [ -d "$SOURCE_DIR" ]; then
  echo "WARN: $SOURCE_DIR is not a git checkout; using it as found" >&2
else
  clone_source
  CLONED=1
fi

# A cache entry that cannot provide the detected version (a newer release than an entry
# that no longer updates) is ours to repair: clone it again once rather than failing every
# run from here on.
if [ ! -d "$SOURCE_DIR/architecture/$LATEST" ] && [ "$CLONED" -eq 0 ] \
  && [ -e "$SOURCE_DIR" ] && [ -O "$SOURCE_DIR" ]; then
  echo "WARN: $SOURCE_DIR lacks architecture/$LATEST; cloning it again" >&2
  rm -f -- "$CACHE_OK"
  remove_cache_entry "$SOURCE_DIR"
  clone_source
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

# Export the selected paths in one pass with .git excluded (a reused cache may hold an
# untracked nested checkout under them) into a staging sibling, and swap it in only after
# the export and the version marker succeed: a failed export keeps the tree that was there.
remove_stale_stages "$WORK_DIR/$CONTEXT_DIR"
STAGE="$WORK_DIR/$CONTEXT_DIR.stage.$LOCK_TOKEN"
copy_paths=("architecture/$LATEST")
[ -d "$SOURCE_DIR/overlays" ] && copy_paths+=("overlays")
if ! rm -rf -- "$STAGE" \
  || ! mkdir -p -- "$STAGE" \
  || ! ( set -o pipefail; tar -C "$SOURCE_DIR" -cf - --exclude=.git "${copy_paths[@]}" | tar -xf - -C "$STAGE" ) \
  || ! echo "$LATEST" > "$STAGE/LATEST_VERSION"; then
  rm -rf -- "$STAGE"
  echo "ERROR: could not materialize the architecture context into $CONTEXT_DIR" >&2
  exit 1
fi
if ! rm -rf -- "$CONTEXT_DIR" || ! mv -- "$STAGE" "$CONTEXT_DIR"; then
  rm -rf -- "$STAGE"
  echo "ERROR: could not replace $CONTEXT_DIR with the architecture context" >&2
  exit 1
fi

echo "Architecture context ready: $CONTEXT_DIR/architecture/$LATEST"
