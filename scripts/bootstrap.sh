#!/usr/bin/env bash
# One-liner entry point:
#   curl -fsSL https://raw.githubusercontent.com/Lthumby/AI_Filewatch/main/scripts/bootstrap.sh | bash
#
# The only job here is getting a local copy of the repo onto disk, then
# handing off to the real installer (install.sh), which does everything
# else (Homebrew deps, models, venv, config, the launchd service). Kept
# deliberately tiny and dependency-free (just git + bash) since this is
# the one script whose content nobody reviews before piping it into bash.
#
# Safe to re-run: an existing checkout is updated in place (git pull),
# not re-cloned, and install.sh itself is safe to re-run too.

set -euo pipefail

REPO_URL="https://github.com/Lthumby/AI_Filewatch.git"
SRC_DIR="$HOME/.file-watch/src"

if [[ "$(uname)" != "Darwin" ]]; then
  echo "error: this installer is macOS-only (it relies on launchd and Homebrew)." >&2
  exit 1
fi

if ! command -v git >/dev/null 2>&1; then
  echo "error: git is required. Install the Xcode Command Line Tools first:" >&2
  echo "  xcode-select --install" >&2
  exit 1
fi

if [[ -d "$SRC_DIR/.git" ]]; then
  echo "==> Updating existing checkout at $SRC_DIR..."
  git -C "$SRC_DIR" pull --ff-only
else
  echo "==> Cloning file-watch to $SRC_DIR..."
  git clone --depth 1 "$REPO_URL" "$SRC_DIR"
fi

exec "$SRC_DIR/scripts/install.sh" "$@"
