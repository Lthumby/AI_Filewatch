#!/usr/bin/env bash
# Stops and removes the file-watch background service. Conservative by
# default: your organized files, the database (undo journal, search index,
# learned corrections), and logs are left in place -- only the service
# registration goes away. Pass --purge to also delete ~/.file-watch entirely
# (the venv, database, and logs -- NOT your organized files, which live
# wherever you pointed organize_root).

set -euo pipefail

PLIST_LABEL="com.filewatch.agent"
PLIST_PATH="$HOME/Library/LaunchAgents/$PLIST_LABEL.plist"
FILE_WATCH_HOME="$HOME/.file-watch"

info() { printf '\033[1;34m==>\033[0m %s\n' "$1"; }
ok()   { printf '\033[1;32m  ok\033[0m %s\n' "$1"; }

info "Stopping the background service..."
if launchctl print "gui/$(id -u)/$PLIST_LABEL" >/dev/null 2>&1; then
  launchctl bootout "gui/$(id -u)/$PLIST_LABEL"
  ok "service stopped."
else
  ok "service wasn't running."
fi

if [[ -f "$PLIST_PATH" ]]; then
  rm "$PLIST_PATH"
  ok "removed $PLIST_PATH"
fi

if [[ "${1:-}" == "--purge" ]]; then
  if [[ -d "$FILE_WATCH_HOME" ]]; then
    rm -rf "$FILE_WATCH_HOME"
    ok "removed $FILE_WATCH_HOME (venv, database, logs)."
  fi
  echo
  echo "Note: your organized files themselves were left untouched -- they live"
  echo "wherever you pointed organize_root, not inside ~/.file-watch."
else
  echo
  echo "Left in place: $FILE_WATCH_HOME (database, logs, venv) and your organized"
  echo "files. Re-run install.sh any time to pick up where you left off, or run"
  echo "'$0 --purge' to also remove ~/.file-watch."
fi

echo
echo "Not touched by this script: Ollama, the pulled models (qwen2.5,"
echo "nomic-embed-text, moondream), and Homebrew/tesseract -- remove those"
echo "yourself with 'brew services stop ollama', 'ollama rm <model>', and"
echo "'brew uninstall ollama tesseract' if you no longer want them."
