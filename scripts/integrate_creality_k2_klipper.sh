#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

CREALITY_REMOTE="https://github.com/CrealityOfficial/K2_Series_Klipper.git"
VENDOR_DIR="vendor/creality/K2_Series_Klipper"

echo "==> Repo: $REPO_ROOT"
echo "==> Vendoring Creality K2 Klipper into: $VENDOR_DIR"
echo

# Ensure we're in a git repo
git rev-parse --is-inside-work-tree >/dev/null

mkdir -p "$(dirname "$VENDOR_DIR")"

# Prefer git subtree (no submodule friction; works nicely for reproducible builds)
# If you prefer submodules, I included that option below.
if [ ! -d "$VENDOR_DIR/.git" ] && [ ! -d "$VENDOR_DIR" ]; then
  echo "==> Adding as git subtree..."
  git remote add creality_k2_klipper "$CREALITY_REMOTE" 2>/dev/null || true
  git fetch creality_k2_klipper --tags --prune
  git subtree add --prefix "$VENDOR_DIR" creality_k2_klipper master --squash
else
  echo "==> Vendor dir already exists. Updating subtree..."
  git remote add creality_k2_klipper "$CREALITY_REMOTE" 2>/dev/null || true
  git fetch creality_k2_klipper --tags --prune
  git subtree pull --prefix "$VENDOR_DIR" creality_k2_klipper master --squash
fi

echo
echo "==> Creating K2Mac overlay skeleton..."
mkdir -p k2_overlay/klipper
mkdir -p k2_overlay/systemd
mkdir -p k2_overlay/moonraker
mkdir -p patches/creality_klipper

cat > k2_overlay/README.md <<'EOF'
# K2 overlay

This directory holds **K2Mac-owned** overrides/patches for the vendored Creality K2 Klipper.

Principle:
- Never edit `vendor/creality/K2_Series_Klipper` directly.
- Put local changes in:
  - `patches/creality_klipper/*.patch` (for code changes)
  - `k2_overlay/*` (for service files, configs, helper scripts)
EOF

cat > scripts/update_vendor_creality_k2_klipper.sh <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
git remote add creality_k2_klipper https://github.com/CrealityOfficial/K2_Series_Klipper.git 2>/dev/null || true
git fetch creality_k2_klipper --tags --prune
git subtree pull --prefix vendor/creality/K2_Series_Klipper creality_k2_klipper master --squash
EOF
chmod +x scripts/update_vendor_creality_k2_klipper.sh

echo
echo "==> Done."
echo "Next:"
echo "  1) Commit the subtree import + overlay skeleton"
echo "  2) Add a deploy script that installs Klipper onto the printer and restarts services"
