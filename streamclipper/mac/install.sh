#!/usr/bin/env bash
# StreamClipper installer for macOS (Apple Silicon or Intel).
#
#   ./mac/install.sh                               # data stored in streamclipper/data
#   ./mac/install.sh /Volumes/MyRAID/streamclipper # store recordings + clips on your RAID
#   ./mac/install.sh --uninstall                   # stop it and remove the login item
#
# Installs ffmpeg + Python via Homebrew, creates a virtualenv, and registers a LaunchAgent so the
# dashboard starts when you log in, restarts if it crashes, and keeps the Mac from idle-sleeping.
set -euo pipefail

APP_DIR="$(cd "$(dirname "$0")/.." && pwd)"
LABEL="com.streamclipper.app"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
PORT="${PORT:-8000}"
LOG_DIR="$HOME/Library/Logs/StreamClipper"

if [[ "$(uname)" != "Darwin" ]]; then
  echo "This script is for macOS." >&2
  exit 1
fi

if [[ "${1:-}" == "--uninstall" ]]; then
  launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
  rm -f "$PLIST"
  echo "StreamClipper stopped and removed from login items. Your data and settings were left in place."
  exit 0
fi

DATA_DIR="${1:-$APP_DIR/data}"

# 1. Homebrew packages
if ! command -v brew >/dev/null 2>&1; then
  echo "Homebrew is required. Install it from https://brew.sh, then run this script again." >&2
  exit 1
fi
echo "==> Installing ffmpeg and Python (Homebrew)"
brew list ffmpeg >/dev/null 2>&1 || brew install ffmpeg
brew list python@3.12 >/dev/null 2>&1 || brew install python@3.12
PY="$(brew --prefix python@3.12)/bin/python3.12"

# 2. Python environment
echo "==> Creating virtualenv and installing Python packages"
cd "$APP_DIR"
[[ -d .venv ]] || "$PY" -m venv .venv
# "python -m pip" (not .venv/bin/pip): pip's launcher breaks when the path contains spaces
.venv/bin/python -m pip install --upgrade pip >/dev/null
.venv/bin/python -m pip install -r requirements.txt

# 3. Config + data folder
[[ -f .env ]] || cp .env.example .env
mkdir -p "$DATA_DIR"
DATA_DIR="$(cd "$DATA_DIR" && pwd)"
if grep -q '^DATA_DIR=' .env; then
  sed -i '' "s|^DATA_DIR=.*|DATA_DIR=$DATA_DIR|" .env
else
  echo "DATA_DIR=$DATA_DIR" >> .env
fi
echo "==> Recordings and clips will be stored in $DATA_DIR"

# 4. LaunchAgent: start at login, restart on crash, prevent idle sleep while running
mkdir -p "$HOME/Library/LaunchAgents" "$LOG_DIR"
cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>WorkingDirectory</key><string>$APP_DIR</string>
  <key>ProgramArguments</key>
  <array>
    <string>/usr/bin/caffeinate</string><string>-i</string>
    <string>$APP_DIR/.venv/bin/python</string><string>-m</string><string>uvicorn</string>
    <string>clipper.main:app</string><string>--host</string><string>127.0.0.1</string>
    <string>--port</string><string>$PORT</string>
  </array>
  <key>EnvironmentVariables</key>
  <dict><key>PATH</key><string>$APP_DIR/.venv/bin:$(brew --prefix)/bin:/usr/bin:/bin:/usr/sbin:/sbin</string></dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>30</integer>
  <key>StandardOutPath</key><string>$LOG_DIR/streamclipper.log</string>
  <key>StandardErrorPath</key><string>$LOG_DIR/streamclipper.log</string>
</dict>
</plist>
EOF
plutil -lint "$PLIST" >/dev/null
DOMAIN="gui/$(id -u)"
# bootout returns before the old instance is fully gone; bootstrapping too early fails with
# "Bootstrap failed: 5: Input/output error", so wait for it to disappear first.
launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
for _ in $(seq 1 20); do
  launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1 || break
  sleep 0.5
done
if ! launchctl bootstrap "$DOMAIN" "$PLIST" 2>/dev/null; then
  sleep 2
  if ! launchctl bootstrap "$DOMAIN" "$PLIST"; then
    if launchctl print "$DOMAIN/$LABEL" >/dev/null 2>&1; then
      launchctl kickstart -k "$DOMAIN/$LABEL"   # already loaded: just restart it
    else
      echo
      echo "macOS refused to start StreamClipper in the background. Open System Settings > General >"
      echo "Login Items & Extensions, make sure 'python' / StreamClipper is allowed under"
      echo "'Allow in the Background', then run ./mac/install.sh again." >&2
      exit 1
    fi
  fi
fi

for _ in $(seq 1 20); do
  curl -fs "http://127.0.0.1:$PORT/api/status" >/dev/null 2>&1 && break
  sleep 1
done
if ! curl -fs "http://127.0.0.1:$PORT/api/status" >/dev/null 2>&1; then
  echo "StreamClipper was registered but isn't answering yet. Last log lines:" >&2
  tail -n 20 "$LOG_DIR/streamclipper.log" >&2 || true
  exit 1
fi

echo
echo "StreamClipper is running and will start automatically when you log in."
echo "  Dashboard: http://127.0.0.1:$PORT"
echo "  Logs:      $LOG_DIR/streamclipper.log"
echo "  Settings:  $APP_DIR/.env  (add your API keys, then run this script again to restart)"
echo "  Remove:    ./mac/install.sh --uninstall"
