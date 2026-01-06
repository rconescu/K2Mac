#!/usr/bin/env bash
#
# generate_fw_mac.sh — Native macOS firmware analysis script
# Equivalent of the Docker-based generate_fw.sh from K2Rebuild
# Works with Binwalk, QEMU, and Python on macOS (via setup_k2mac.sh)
#

set -e
set -o pipefail

# ------------------------------------------------------------------------------
#  CONFIGURATION
# ------------------------------------------------------------------------------
FW_INPUT="$1"
WORKDIR="${2:-$HOME/K2Rebuild/work}"
OUTDIR="${3:-$HOME/K2Rebuild/output}"
LOGFILE="$OUTDIR/fw_analysis_$(date +%Y%m%d_%H%M%S).log"

mkdir -p "$WORKDIR" "$OUTDIR"

# ------------------------------------------------------------------------------
#  VALIDATION
# ------------------------------------------------------------------------------
if [[ -z "$FW_INPUT" ]]; then
  echo "❌ Usage: $0 <firmware_file> [work_dir] [output_dir]"
  exit 1
fi
if [[ ! -f "$FW_INPUT" ]]; then
  echo "❌ Firmware file not found: $FW_INPUT"
  exit 1
fi

echo "🔧 [K2Mac] Starting firmware analysis"
echo "📦 Input:  $FW_INPUT"
echo "📂 Work:   $WORKDIR"
echo "📤 Output: $OUTDIR"
echo "🕒 Log:    $LOGFILE"
echo

# ------------------------------------------------------------------------------
#  ENVIRONMENT CHECK
# ------------------------------------------------------------------------------
command -v binwalk >/dev/null || { echo "❌ binwalk not found. Run setup_k2mac.sh first."; exit 1; }
command -v qemu-system-arm >/dev/null || { echo "⚠️ QEMU not found — emulation disabled."; QEMU_MISSING=1; }

# ------------------------------------------------------------------------------
#  STEP 1 — COPY INPUT & PREP
# ------------------------------------------------------------------------------
FW_BASENAME="$(basename "$FW_INPUT")"
cp "$FW_INPUT" "$WORKDIR/$FW_BASENAME"
cd "$WORKDIR"

# ------------------------------------------------------------------------------
#  STEP 2 — BINWALK EXTRACTION
# ------------------------------------------------------------------------------
echo "🧩 Running binwalk extraction..."
echo "----------------------------------------" | tee -a "$LOGFILE"
binwalk --extract --verbose --matryoshka "$FW_BASENAME" 2>&1 | tee -a "$LOGFILE"

# Locate the deepest extraction directory (Binwalk's _<filename>.extracted)
EXTRACT_DIR=$(find "$WORKDIR" -type d -name "_${FW_BASENAME%.*}.extracted" | head -n 1)
if [[ -d "$EXTRACT_DIR" ]]; then
  echo "✅ Extraction complete: $EXTRACT_DIR"
else
  echo "⚠️ No extraction directory found. Continuing anyway."
fi

# ------------------------------------------------------------------------------
#  STEP 3 — STRINGS & FILETYPE SCAN
# ------------------------------------------------------------------------------
echo
echo "🔍 Scanning extracted files for readable strings..."
find "$EXTRACT_DIR" -type f -size -1M -exec strings {} + > "$OUTDIR/strings_$(basename "$FW_BASENAME").txt" || true

echo "🔍 Classifying extracted binaries..."
find "$EXTRACT_DIR" -type f -exec file {} + > "$OUTDIR/filetypes_$(basename "$FW_BASENAME").txt" || true

# ------------------------------------------------------------------------------
#  STEP 4 — EMULATION (if possible)
# ------------------------------------------------------------------------------
if [[ -z "$QEMU_MISSING" ]]; then
  echo
  echo "🧠 Checking for emulatable binaries (ARM/MIPS)..."
  ARM_BIN=$(grep -i "ARM" "$OUTDIR/filetypes_$(basename "$FW_BASENAME").txt" | head -n 1 | cut -d: -f1)
  if [[ -n "$ARM_BIN" ]]; then
    echo "⚙️  Attempting to emulate: $ARM_BIN"
    qemu-arm "$ARM_BIN" || echo "⚠️ Emulation attempt failed (expected for many binaries)"
  else
    echo "ℹ️  No ARM binaries detected for QEMU emulation."
  fi
fi

# ------------------------------------------------------------------------------
#  STEP 5 — GENERATE SUMMARY REPORT
# ------------------------------------------------------------------------------
echo
echo "🧾 Generating firmware summary..."
REPORT="$OUTDIR/report_$(basename "$FW_BASENAME" .bin)_$(date +%Y%m%d).txt"

{
  echo "========== Firmware Summary =========="
  echo "File: $(realpath "$FW_INPUT")"
  echo "Date: $(date)"
  echo "Extract dir: ${EXTRACT_DIR:-N/A}"
  echo
  echo "Detected file types:"
  echo "----------------------------------------"
  head -n 20 "$OUTDIR/filetypes_$(basename "$FW_BASENAME").txt" 2>/dev/null || echo "No filetypes data"
  echo
  echo "Sample strings:"
  echo "----------------------------------------"
  head -n 20 "$OUTDIR/strings_$(basename "$FW_BASENAME").txt" 2>/dev/null || echo "No strings data"
} > "$REPORT"

echo "✅ Report generated: $REPORT"
echo
echo "🏁 [K2Mac] Firmware analysis complete."
