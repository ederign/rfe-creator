#!/bin/bash
# Fetches the RHOAI architecture context via sparse checkout.
# Safe to run multiple times — pulls updates if already cloned.
#
# Version choice (scripts/architecture_release.py), first match wins:
#   RFE_CREATOR_ARCHITECTURE_VERSION  explicit version directory, e.g. rhoai-3.6;
#                                     an unknown name fails before anything is cloned
#   RFE_CREATOR_ARCHITECTURE_POINTER  upstream pointer symlink to follow (default
#                                     early-access; set it empty to skip the pointer)
#   otherwise                         the newest numbered rhoai-* release

if [ -n "${RFE_SKIP_BOOTSTRAP:-}" ]; then
  echo "RFE_SKIP_BOOTSTRAP set - skipping dependency bootstrapping step"
  exit 0
fi

CONTEXT_DIR=".context/architecture-context"
SCRIPT_DIR="$(dirname "$0")"
API="https://api.github.com/repos/opendatahub-io/architecture-context/contents/architecture"
OVERRIDE="${RFE_CREATOR_ARCHITECTURE_VERSION:-}"
POINTER="${RFE_CREATOR_ARCHITECTURE_POINTER-early-access}"

case "$POINTER" in
  *[!A-Za-z0-9._-]*)
    echo "Invalid RFE_CREATOR_ARCHITECTURE_POINTER: $POINTER"
    exit 1
    ;;
esac

LISTING=$(curl -sL "$API")

POINTER_TARGET=""
if [ -z "$OVERRIDE" ] && [ -n "$POINTER" ]; then
  POINTER_TARGET=$(curl -sfL "$API/$POINTER" | python3 "$SCRIPT_DIR/architecture_release.py" target)
fi

SELECTION=$(printf '%s' "$LISTING" | python3 "$SCRIPT_DIR/architecture_release.py" select \
  --override "$OVERRIDE" --pointer "$POINTER" --pointer-target "$POINTER_TARGET")
read -r VERSION SOURCE <<< "$SELECTION"

if [ -z "$VERSION" ] || [ -z "$SOURCE" ]; then
  echo "Could not detect architecture version"
  exit 1
fi

if [ -d "$CONTEXT_DIR" ]; then
  git -C "$CONTEXT_DIR" sparse-checkout set "architecture/$VERSION" "overlays"
  git -C "$CONTEXT_DIR" pull --quiet
else
  git clone --depth 1 --filter=blob:none --sparse https://github.com/opendatahub-io/architecture-context "$CONTEXT_DIR"
  git -C "$CONTEXT_DIR" sparse-checkout set "architecture/$VERSION" "overlays"
fi

echo "$VERSION" > "$CONTEXT_DIR/LATEST_VERSION"
echo "Architecture context ready: $CONTEXT_DIR/architecture/$VERSION (version $VERSION, source $SOURCE)"
