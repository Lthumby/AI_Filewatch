#!/usr/bin/env bash
# Sets up file-watch as an always-on background service on this Mac:
# Homebrew deps (Ollama, tesseract), the three local models, a Python venv,
# an interactively-generated config, and a launchd agent that starts it at
# login and restarts it if it ever crashes.
#
# Safe to re-run: every step skips work that's already done, and the last
# step (re)loads the service so a config change takes effect.
#
# macOS only -- this leans on launchd and Homebrew paths throughout.
#
# Non-interactive use (CI, scripting, or piped via `curl | bash` where
# stdin is the script itself, not a terminal): pass any of these to skip
# the corresponding prompt --
#   --watch-dir=PATH  --organize-root=PATH  --dry-run  --no-dry-run

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(dirname "$SCRIPT_DIR")"

FILE_WATCH_HOME="$HOME/.file-watch"
VENV_DIR="$FILE_WATCH_HOME/venv"
CONFIG_PATH="$FILE_WATCH_HOME/config.toml"
PLIST_LABEL="com.filewatch.agent"
PLIST_PATH="$HOME/Library/LaunchAgents/$PLIST_LABEL.plist"

CLASSIFIER_MODEL="qwen2.5"
EMBEDDING_MODEL="nomic-embed-text"
VISION_MODEL="moondream"

ARG_WATCH_DIR=""
ARG_ORGANIZE_ROOT=""
ARG_DRY_RUN=""
for arg in "$@"; do
  case "$arg" in
    --watch-dir=*)     ARG_WATCH_DIR="${arg#*=}" ;;
    --organize-root=*) ARG_ORGANIZE_ROOT="${arg#*=}" ;;
    --dry-run)         ARG_DRY_RUN="true" ;;
    --no-dry-run)      ARG_DRY_RUN="false" ;;
    *) echo "unknown argument: $arg" >&2; exit 1 ;;
  esac
done

info()  { printf '\033[1;34m==>\033[0m %s\n' "$1"; }
ok()    { printf '\033[1;32m  ok\033[0m %s\n' "$1"; }
warn()  { printf '\033[1;33m warn\033[0m %s\n' "$1"; }
die()   { printf '\033[1;31merror\033[0m %s\n' "$1" >&2; exit 1; }

# A normal `read -p` fails instantly when stdin isn't a terminal -- which
# is exactly the case for `curl -fsSL ... | bash`, since bash itself reads
# the *script* from that pipe, leaving nothing on stdin for the script's
# own prompts. Reading from /dev/tty instead (the standard fix; Homebrew's
# installer does the same) works correctly in the real one-liner use case,
# because a controlling terminal still exists even though fd 0 is the pipe.
prompt() {
  local __var="$1" __text="$2" __default="$3" __answer=""
  if [[ -r /dev/tty ]]; then
    read -r -p "$__text" __answer < /dev/tty || true
  fi
  printf -v "$__var" '%s' "${__answer:-$__default}"
}

if [[ "$(uname)" != "Darwin" ]]; then
  die "this installer is macOS-only (it relies on launchd and Homebrew)."
fi

# --- 1. Homebrew -------------------------------------------------------
info "Checking for Homebrew..."
if ! command -v brew >/dev/null 2>&1; then
  die "Homebrew is required but not installed. Install it yourself from https://brew.sh, then re-run this script."
fi
ok "Homebrew found."

# --- 2. Python ----------------------------------------------------------
info "Checking Python version..."
PYTHON_BIN="$(command -v python3 || true)"
[[ -n "$PYTHON_BIN" ]] || die "python3 not found. Install Python 3.11+ (e.g. 'brew install python@3.12') and re-run."
PY_OK=$("$PYTHON_BIN" -c 'import sys; print(1 if sys.version_info >= (3, 11) else 0)')
[[ "$PY_OK" == "1" ]] || die "Python 3.11+ required; found $("$PYTHON_BIN" --version). Try 'brew install python@3.12'."
ok "$("$PYTHON_BIN" --version) found."

# --- 3. Ollama ------------------------------------------------------------
# Checked by whether a server actually responds, not just whether a binary
# is on PATH -- Ollama might already be running via the GUI app, a manual
# 'ollama serve', or Homebrew from a previous run, and trying to manage it
# via 'brew services' when Homebrew never installed it fails outright.
info "Checking for Ollama..."
if curl -s --max-time 2 http://localhost:11434/api/tags >/dev/null 2>&1; then
  ok "Ollama is already running."
else
  if ! brew list ollama >/dev/null 2>&1; then
    info "Installing Ollama via Homebrew..."
    brew install ollama
  fi
  info "Starting the Ollama service (brew services, so it auto-starts at login)..."
  brew services start ollama >/dev/null
  for i in $(seq 1 15); do
    if curl -s --max-time 2 http://localhost:11434/api/tags >/dev/null 2>&1; then
      break
    fi
    [[ "$i" == 15 ]] && die "Ollama didn't respond after 15 tries -- check 'brew services list' and 'ollama serve' manually."
    sleep 1
  done
  ok "Ollama is running."
fi

# --- 4. tesseract (real OCR; without it, Analyzer degrades to vision-only) -
info "Checking for tesseract..."
if ! command -v tesseract >/dev/null 2>&1; then
  info "Installing tesseract via Homebrew..."
  brew install tesseract
fi
ok "tesseract installed."

# --- 5. Pull the local models --------------------------------------------
for model in "$CLASSIFIER_MODEL" "$EMBEDDING_MODEL" "$VISION_MODEL"; do
  if ollama list 2>/dev/null | awk '{print $1}' | grep -qx "${model}:latest\|${model}"; then
    ok "model '$model' already pulled."
  else
    info "Pulling model '$model' (this can take a few minutes)..."
    ollama pull "$model"
  fi
done

# --- 6. Python venv + package install -------------------------------------
info "Setting up the Python virtual environment at $VENV_DIR..."
if [[ ! -d "$VENV_DIR" ]]; then
  "$PYTHON_BIN" -m venv "$VENV_DIR"
fi
"$VENV_DIR/bin/pip" install --quiet --upgrade pip
info "Installing file-watch (this can take a minute)..."
"$VENV_DIR/bin/pip" install --quiet "$REPO_ROOT[intelligence,ocr]"
ok "file-watch installed into the venv."

# --- 7. Interactive configuration -----------------------------------------
mkdir -p "$FILE_WATCH_HOME"

echo
info "Configuration"

if [[ -n "$ARG_WATCH_DIR" ]]; then
  WATCH_DIR="$ARG_WATCH_DIR"
else
  prompt WATCH_DIR "Folder to watch [default: $HOME/Downloads]: " "$HOME/Downloads"
fi
WATCH_DIR="${WATCH_DIR/#\~/$HOME}"

if [[ -n "$ARG_ORGANIZE_ROOT" ]]; then
  ORGANIZE_ROOT="$ARG_ORGANIZE_ROOT"
else
  prompt ORGANIZE_ROOT "Where should organized files go? [default: $WATCH_DIR/Organized]: " "$WATCH_DIR/Organized"
fi
ORGANIZE_ROOT="${ORGANIZE_ROOT/#\~/$HOME}"

if [[ -n "$ARG_DRY_RUN" ]]; then
  DRY_RUN="$ARG_DRY_RUN"
else
  DRY_RUN_ANSWER=""
  prompt DRY_RUN_ANSWER "Start in dry-run mode (preview only, nothing actually moves)? [Y/n]: " ""
  DRY_RUN="true"
  case "$DRY_RUN_ANSWER" in
    [nN]|[nN][oO]) DRY_RUN="false" ;;
  esac
fi

if [[ -f "$CONFIG_PATH" ]]; then
  warn "$CONFIG_PATH already exists -- leaving it untouched. Delete it first if you want this script to regenerate it."
else
  cat > "$CONFIG_PATH" <<EOF
# file-watch background service config.
# Edit freely and restart the service to pick up changes:
#   launchctl kickstart -k gui/\$(id -u)/$PLIST_LABEL
watch_dirs = ["$WATCH_DIR"]

# Organized files land in subfolders here (Documents/, Images/, Archives/, ...).
organize_root = "$ORGANIZE_ROOT"

# $( [[ "$DRY_RUN" == "true" ]] && echo "Preview only -- nothing actually moves yet. Flip to false once you trust it." || echo "Live: moves actually happen. Still fully reversible via 'file-watch undo'." )
dry_run = $DRY_RUN

db_path = "$FILE_WATCH_HOME/file_watch.db"
log_path = "$FILE_WATCH_HOME/file_watch.log"

use_ai = true
classifier_model = "$CLASSIFIER_MODEL"
ollama_host = "http://localhost:11434"

use_search = true
embedding_model = "$EMBEDDING_MODEL"

use_vision = true
vision_model = "$VISION_MODEL"

# Since this runs unattended (no terminal to confirm a suggestion), it
# would otherwise always decline AI subfolder placement. This applies
# confident (>=0.75) suggestions automatically instead -- the top-level
# category is unaffected either way (always Rule Engine-only), and every
# accepted move stays a normal, reversible Executor proposal.
auto_accept_threshold = 0.75
EOF
  ok "wrote $CONFIG_PATH"
fi

mkdir -p "$WATCH_DIR" "$ORGANIZE_ROOT"

# --- 8. launchd service ----------------------------------------------------
info "Installing the background service..."
if launchctl print "gui/$(id -u)/$PLIST_LABEL" >/dev/null 2>&1; then
  launchctl bootout "gui/$(id -u)/$PLIST_LABEL" >/dev/null 2>&1 || true
fi

mkdir -p "$(dirname "$PLIST_PATH")"
cat > "$PLIST_PATH" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>$PLIST_LABEL</string>

    <key>ProgramArguments</key>
    <array>
        <string>$VENV_DIR/bin/file-watch</string>
        <string>watch</string>
        <string>--config</string>
        <string>$CONFIG_PATH</string>
    </array>

    <key>WorkingDirectory</key>
    <string>$FILE_WATCH_HOME</string>

    <key>EnvironmentVariables</key>
    <dict>
        <key>PATH</key>
        <string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
    </dict>

    <key>RunAtLoad</key>
    <true/>

    <key>KeepAlive</key>
    <true/>

    <key>StandardOutPath</key>
    <string>$FILE_WATCH_HOME/launchd.stdout.log</string>

    <key>StandardErrorPath</key>
    <string>$FILE_WATCH_HOME/launchd.stderr.log</string>
</dict>
</plist>
EOF

launchctl bootstrap "gui/$(id -u)" "$PLIST_PATH"
launchctl kickstart -k "gui/$(id -u)/$PLIST_LABEL"
sleep 2

if launchctl print "gui/$(id -u)/$PLIST_LABEL" 2>/dev/null | grep -q "state = running"; then
  ok "service is running."
else
  warn "service didn't report 'running' -- check $FILE_WATCH_HOME/launchd.stderr.log"
fi

echo
info "Done."
cat <<EOF

  Watching:    $WATCH_DIR
  Organizing:  $ORGANIZE_ROOT
  Dry run:     $DRY_RUN
  Config:      $CONFIG_PATH
  Logs:        $FILE_WATCH_HOME/file_watch.log

  Dashboard:   $VENV_DIR/bin/file-watch dashboard --organize-root "$ORGANIZE_ROOT" --db-path "$FILE_WATCH_HOME/file_watch.db" --log-path "$FILE_WATCH_HOME/file_watch.log"
  Status:      launchctl print gui/\$(id -u)/$PLIST_LABEL
  Undo a move: $VENV_DIR/bin/file-watch undo --last   (or --all)
  Uninstall:   $SCRIPT_DIR/uninstall.sh

EOF
if [[ "$DRY_RUN" == "true" ]]; then
  cat <<EOF
  Currently in dry-run mode -- nothing will actually move. Watch $FILE_WATCH_HOME/file_watch.log
  for a while, then edit "dry_run = false" in $CONFIG_PATH and run:
    launchctl kickstart -k gui/\$(id -u)/$PLIST_LABEL

EOF
fi
