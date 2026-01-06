#!/usr/bin/env bash
#
# setup_k2mac.sh
# One-command environment bootstrapper for the K2Mac firmware reconstruction system.
# Runs on macOS (Apple Silicon or Intel).
# ------------------------------------------------------------------------------
set -e
set -o pipefail

echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
echo " 🧰  K2Mac Environment Bootstrap — macOS Universal Installer"
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"

# ------------------------------------------------------------------------------
# 0. Ensure we’re running as a normal user (not root)
# ------------------------------------------------------------------------------
if [[ "$EUID" -eq 0 ]]; then
  echo "❌ Do not run this as root — Homebrew must install under your user."
  exit 1
fi

# ------------------------------------------------------------------------------
# 1. Ensure Homebrew exists
# ------------------------------------------------------------------------------
if ! command -v brew &>/dev/null; then
  echo "🍺 Homebrew not found — installing..."
  /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
  echo 'eval "$(/opt/homebrew/bin/brew shellenv)"' >> ~/.zprofile
  eval "$(/opt/homebrew/bin/brew shellenv)"
else
  echo "✅ Homebrew already installed."
fi

# Make sure Homebrew is up-to-date
brew update --quiet

# ------------------------------------------------------------------------------
# 2. Function: ensure_core_brew_package
# ------------------------------------------------------------------------------
ensure_core_brew_package() {
  local pkg="$1"
  echo "🔍 Checking $pkg..."

  if brew list "$pkg" &>/dev/null; then
    local tap
    tap=$(brew info "$pkg" 2>/dev/null | grep -Eo 'From: [^ ]+' | awk '{print $2}' | head -n1)
    if [[ -n "$tap" && "$tap" != *"homebrew/core"* && "$tap" != *"homebrew/cask"* ]]; then
      echo "⚠️  $pkg installed from nonstandard tap ($tap). Removing..."
      brew uninstall --force "$pkg" || true
    else
      echo "✅ $pkg is clean ($tap)"
    fi
  fi

  if ! brew list "$pkg" &>/dev/null; then
    echo "📦 Installing $pkg..."
    brew install "$pkg" || {
      echo "❌ Failed to install $pkg — continuing anyway."
    }
  fi
}

# ------------------------------------------------------------------------------
# 3. Core brew dependencies
# ------------------------------------------------------------------------------
CORE_PACKAGES=(
  python@3.14
  wget
  git
  binwalk
  squashfs
  sshpass
  qemu
  coreutils
  findutils
)

echo "📦 Installing and validating core dependencies..."
for pkg in "${CORE_PACKAGES[@]}"; do
  ensure_core_brew_package "$pkg"
done

echo "✅ Core package installation completed."

# ------------------------------------------------------------------------------
# 4. Python environment setup
# ------------------------------------------------------------------------------
PYTHON_BIN=$(brew --prefix)/bin/python3
PIP_BIN=$(brew --prefix)/bin/pip3

if ! command -v "$PYTHON_BIN" &>/dev/null; then
  echo "❌ Python not found. Something went wrong with the Homebrew install."
  exit 1
fi

echo "🐍 Python environment detected at: $PYTHON_BIN"

# Ensure pip is upgraded
"$PYTHON_BIN" -m ensurepip --upgrade || true
"$PYTHON_BIN" -m pip install --upgrade pip setuptools wheel --break-system-packages || true

# ------------------------------------------------------------------------------
# 5. Python packages
# ------------------------------------------------------------------------------
PY_PACKAGES=(
  requests
  beautifulsoup4
  colorama
  lxml
  gitpython
  paramiko
)

echo "📦 Installing Python dependencies..."
for pkg in "${PY_PACKAGES[@]}"; do
  "$PIP_BIN" install --no-cache-dir --break-system-packages "$pkg"
done

echo "✅ Python dependency installation completed."

# ------------------------------------------------------------------------------
# 6. Verify key binaries
# ------------------------------------------------------------------------------
echo "🔎 Verifying toolchain integrity..."

check_tool() {
  local tool="$1"
  local version_cmd="$2"
  if command -v "$tool" &>/dev/null; then
    echo "✅ $tool installed — $($version_cmd 2>/dev/null || echo 'version check failed')"
  else
    echo "❌ $tool missing!"
  fi
}

check_tool python3 "python3 --version"
check_tool binwalk "binwalk --version"
check_tool unsquashfs "unsquashfs -version"
check_tool sshpass "sshpass -V"
check_tool qemu-system-arm "qemu-system-arm --version"
check_tool wget "wget --version | head -n 1"
check_tool git "git --version"

# ------------------------------------------------------------------------------
# 7. Summary
# ------------------------------------------------------------------------------
echo ""
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
echo " ✅ K2Mac environment setup complete!"
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
echo "Run your main script with:"
echo ""
echo "    python3 k2mac.py full --printer <ip> --user root"
echo ""
echo "All tools installed under: $(brew --prefix)"
echo "Python binary: $PYTHON_BIN"
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
