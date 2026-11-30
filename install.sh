#!/usr/bin/env bash
# install.sh - link the google-ads skill from this clone into the agent skill folders.
#   ./install.sh              install
#   ./install.sh --uninstall  remove the links this script made
set -euo pipefail

SKILL_NAME="google-ads"
REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SKILL_SRC="$REPO_DIR/skills/$SKILL_NAME"

usage() {
  echo "usage: install.sh [--uninstall]"
}

check_python() {
  if ! command -v python3 >/dev/null 2>&1; then
    echo "warning: python3 not found; the skill scripts need Python 3.11 or newer." >&2
    return 0
  fi
  if ! python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)'; then
    echo "warning: $(python3 --version 2>&1) is older than 3.11; the skill scripts need 3.11 or newer." >&2
  fi
}

link_skill() {
  local target="$1"
  if [ -L "$target" ]; then
    ln -sfn "$SKILL_SRC" "$target"
    echo "  linked   $target"
  elif [ -e "$target" ]; then
    echo "  skipped  $target (exists and is not a symlink; remove it yourself if you want the link)" >&2
  else
    mkdir -p "$(dirname "$target")"
    ln -s "$SKILL_SRC" "$target"
    echo "  linked   $target"
  fi
}

unlink_skill() {
  local target="$1"
  if [ -L "$target" ]; then
    local dest
    dest="$(readlink "$target")"
    case "$dest" in
      "$REPO_DIR"/*)
        rm "$target"
        echo "  removed  $target"
        ;;
      *)
        echo "  skipped  $target (points outside this repo)" >&2
        ;;
    esac
  fi
}

targets() {
  if [ -d "$HOME/.claude" ]; then
    echo "$HOME/.claude/skills/$SKILL_NAME"
  fi
  echo "$HOME/.agents/skills/$SKILL_NAME"
}

main() {
  local mode="install"
  case "${1:-}" in
    "") ;;
    --uninstall) mode="uninstall" ;;
    -h | --help)
      usage
      return 0
      ;;
    *)
      usage >&2
      return 2
      ;;
  esac

  if [ "$mode" = "uninstall" ]; then
    echo "Removing $SKILL_NAME links that point into $REPO_DIR"
    # Check both locations on uninstall, even if ~/.claude has since gone.
    unlink_skill "$HOME/.claude/skills/$SKILL_NAME"
    unlink_skill "$HOME/.agents/skills/$SKILL_NAME"
    return 0
  fi

  check_python
  echo "Linking $SKILL_SRC"
  local t
  while IFS= read -r t; do
    link_skill "$t"
  done < <(targets)
  echo "Done. Next: python3 \"$SKILL_SRC/scripts/gads.py\" onboarding"
}

main "$@"
