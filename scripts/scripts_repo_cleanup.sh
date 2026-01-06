#!/usr/bin/env bash
set -euo pipefail
shopt -s nullglob

# --- helpers ---
say() { printf "\n==> %s\n" "$*"; }
move() {
  local src="$1" dst="$2"
  if [ -e "$src" ]; then
    mkdir -p "$(dirname "$dst")"
    say "git mv $src -> $dst"
    git mv "$src" "$dst" 2>/dev/null || mv "$src" "$dst"
  fi
}

# --- structure ---
say "Creating standard directories"
mkdir -p \
  scripts \
  docs \
  tools \
  vendor \
  patches \
  artifacts \
  artifacts/extracted \
  artifacts/images \
  artifacts/logs \
  deprecated/scripts \
  deprecated/notes \
  deprecated/tools \
  config/templates

# --- .gitignore for generated/big stuff ---
say "Ensuring .gitignore covers generated artifacts"
touch .gitignore
grep -q '^artifacts/' .gitignore 2>/dev/null || cat >> .gitignore <<'GITIGNORE'

# Generated / extracted firmware artifacts
artifacts/
output/
**/*.img
**/*.bin
**/*.dtb
**/*.dtbo
**/*.cpio
**/*.cpio.gz
**/*.zimg
**/*.zImage
**/*.uimage
**/*.itb
**/*.map
**/*.sym
**/*.srec
**/*.o
**/*.a

# Build dirs
build/
out/
dist/
.tmp/
.DS_Store
GITIGNORE

# --- move common top-level clutter into places ---
say "Moving obvious folders if present"
# If you currently use output/extracted, move it under artifacts/
if [ -d output ]; then
  say "Moving ./output -> artifacts/output (and keeping ignored)"
  mkdir -p artifacts
  git mv output artifacts/output 2>/dev/null || mv output artifacts/output
fi

# If you already have artifacts in output/extracted style
if [ -d output/extracted ]; then
  mkdir -p artifacts
  git mv output/extracted artifacts/extracted 2>/dev/null || mv output/extracted artifacts/extracted
fi

# --- scripts organization ---
say "Collecting scripts into ./scripts"
# Move common script file types into scripts/ (only if they're at repo root)
for f in *.sh *.bash *.zsh; do
  [ -e "$f" ] || continue
  move "$f" "scripts/$f"
done

# If you have misc helper scripts in nested dirs you want centralized, add patterns here:
for f in **/*.sh; do
  # Skip vendor/deprecated/tools/artifacts to avoid moving third-party or generated content
  [[ "$f" == vendor/* || "$f" == deprecated/* || "$f" == tools/* || "$f" == artifacts/* ]] && continue
  # Skip already in scripts/
  [[ "$f" == scripts/* ]] && continue
  # Heuristic: only move if it's a "standalone" helper script (contains shebang)
  if head -n 1 "$f" | grep -qE '^#!'; then
    base="$(basename "$f")"
    move "$f" "scripts/$base"
  fi
done

# --- deprecate older scripts (no deletion) ---
say "Archiving clearly old/experimental scripts into deprecated/scripts"
# Heuristics: names containing old, tmp, test, scratch, attempt, broken
for f in scripts/*; do
  [ -e "$f" ] || continue
  bn="$(basename "$f")"
  if echo "$bn" | grep -qiE '(old|tmp|temp|test|scratch|attempt|broken|bak|backup)'; then
    move "$f" "deprecated/scripts/$bn"
  fi
done

# --- docs organization ---
say "Moving markdown docs into ./docs (except README.md at repo root)"
for f in *.md; do
  [ -e "$f" ] || continue
  [ "$f" = "README.md" ] && continue
  move "$f" "docs/$f"
done

# --- create stub README structure if missing ---
if [ ! -f docs/README.md ]; then
  say "Creating docs/README.md"
  cat > docs/README.md <<'DOC'
# Docs

- `architecture/` – high-level system notes (boot chain, partitions, services)
- `reverse-engineering/` – findings from extracted firmware
- `recovery/` – rollback / restore procedures
DOC
  git add docs/README.md 2>/dev/null || true
fi

# --- add deprecated README ---
if [ ! -f deprecated/README.md ]; then
  say "Creating deprecated/README.md"
  cat > deprecated/README.md <<'DEP'
# Deprecated

This folder contains scripts/tools kept for reference but not used by the current workflow.

Rule:
- Do not delete without confirming a replacement exists.
- Prefer leaving a short note at the top of each script explaining why it was deprecated.
DEP
  git add deprecated/README.md 2>/dev/null || true
fi

say "Done. Review changes:"
git status
