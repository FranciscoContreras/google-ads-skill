#!/usr/bin/env bash
# install.sh — Install Ad Ex Machina into Claude Code, Antigravity/Gemini, and Codex.
set -euo pipefail

SKILL_NAME="ad-ex-machina"
REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

chmod +x "$REPO_DIR"/scripts/*.py "$REPO_DIR"/scripts/install.sh

link_skill() {
  local target_dir="$1"
  mkdir -p "$(dirname "$target_dir")"
  ln -sfn "$REPO_DIR" "$target_dir"
  echo "  ✓ Linked -> $target_dir"
}

echo "Installing $SKILL_NAME from $REPO_DIR..."
link_skill "$HOME/.claude/skills/$SKILL_NAME"
link_skill "$HOME/.gemini/skills/$SKILL_NAME"
link_skill "$HOME/.codex/skills/$SKILL_NAME"

echo ""
echo "Done. Next step — review API onboarding & verify zero credential leaks:"
echo "  python3 \"$REPO_DIR/scripts/gads.py\" onboarding"
echo "  python3 \"$REPO_DIR/scripts/secret_guard.py\" \"$REPO_DIR\""
