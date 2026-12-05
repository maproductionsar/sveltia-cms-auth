#!/usr/bin/env bash
# StreamClipper installer for macOS (Apple Silicon or Intel).
#
#   ./mac/install.sh                               # data stored in streamclipper/data
#   ./mac/install.sh /Volumes/MyRAID/streamclipper # store recordings + clips on your RAID
#   ./mac/install.sh --phone                       # also reachable from your phone on the same Wi-Fi
#   ./mac/install.sh --local                       # back to this Mac only (the default)
#   ./mac/install.sh --uninstall                   # stop it and remove the login item
#
# Choices (data folder, phone access) are saved in .env, so re-running with no arguments keeps them.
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

UNINSTALL=0; ACCESS=""; DATA_ARG=""
for arg in "$@"; do
  case "$arg" in
    --uninstall) UNINSTALL=1 ;;
    --phone) ACCESS="phone" ;;
    --local) ACCESS="local" ;;
    -*) echo "Unknown option: $arg" >&2; exit 1 ;;
    *) DATA_ARG="$arg" ;;
  esac
done

if [[ $UNINSTALL == 1 ]]; then
  launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
  rm -f "$PLIST"
  echo "StreamClipper stopped and removed from login items. Your data and settings were left in place."
  exit 0
fi

env_get() { grep -E "^$1=" "$APP_DIR/.env" 2>/dev/null | tail -1 | cut -d= -f2- || true; }
env_set() {
  if grep -qE "^$1=" "$APP_DIR/.env"; then
    KEY="$1" VAL="$2" perl -i -pe 's/^\Q$ENV{KEY}\E=.*/$ENV{KEY}=$ENV{VAL}/' "$APP_DIR/.env"
  else
    printf '%s=%s\n' "$1" "$2" >> "$APP_DIR/.env"
  fi
}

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

# 3. Config + data folder (a path argument wins; otherwise keep what .env already says)
[[ -f .env ]] || cp .env.example .env
DATA_DIR="${DATA_ARG:-$(env_get DATA_DIR)}"
[[ -z "$DATA_DIR" || "$DATA_DIR" == "./data" ]] && DATA_DIR="$APP_DIR/data"
mkdir -p "$DATA_DIR"
DATA_DIR="$(cd "$DATA_DIR" && pwd)"
env_set DATA_DIR "$DATA_DIR"
echo "==> Recordings and clips will be stored in $DATA_DIR"

# Phone access: listen on the network (password required) or on this Mac only
[[ "$ACCESS" == "phone" ]] && env_set LISTEN_HOST 0.0.0.0
[[ "$ACCESS" == "local" ]] && env_set LISTEN_HOST 127.0.0.1
HOST="$(env_get LISTEN_HOST)"; HOST="${HOST:-127.0.0.1}"
NEW_PASSWORD=""
if [[ "$HOST" != "127.0.0.1" && -z "$(env_get DASHBOARD_PASSWORD)" ]]; then
  NEW_PASSWORD="$(LC_ALL=C tr -dc 'a-zA-Z0-9' < /dev/urandom | head -c 16)"
  env_set DASHBOARD_PASSWORD "$NEW_PASSWORD"
fi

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
    <string>clipper.main:app</string><string>--host</string><string>$HOST</string>
    <string>--port</string><string>$PORT</string>
  </array>
  <key>EnvironmentVariables</key>
  <dict><key>PATH</key><string>$APP_DIR/.venv/bin:$(brew --prefix)/bin:/usr/bin:/bin:/usr/sbin:/sbin</string></dict>
  <key>ProcessType</key><string>Interactive</string>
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

PW="$(env_get DASHBOARD_PASSWORD)"
check() { curl -fs ${PW:+-u "admin:$PW"} "http://127.0.0.1:$PORT/api/status" >/dev/null 2>&1; }
for _ in $(seq 1 20); do
  check && break
  sleep 1
done
if ! check; then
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
if [[ "$HOST" != "127.0.0.1" ]]; then
  IP="$(ipconfig getifaddr en0 2>/dev/null || ipconfig getifaddr en1 2>/dev/null || true)"
  echo
  echo "Phone access is ON (same Wi-Fi). On your phone open:"
  echo "  http://$(scutil --get LocalHostName 2>/dev/null || hostname -s).local:$PORT"
  [[ -n "$IP" ]] && echo "  or http://$IP:$PORT"
  echo "  Username: anything (e.g. admin)   Password: the DASHBOARD_PASSWORD in .env"
  [[ -n "$NEW_PASSWORD" ]] && echo "  A password was just created for you: $NEW_PASSWORD"
  echo "  If macOS asks whether python may accept incoming connections, click Allow."
  echo "  Turn it off again with: ./mac/install.sh --local"
fi
