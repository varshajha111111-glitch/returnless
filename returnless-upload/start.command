#!/bin/bash
# Double-click to start ReturnLess. Keep this window open while you use it; close it (or press Ctrl+C) to stop.
cd "$(dirname "$0")/backend" || exit 1
fail() { echo; echo "$1"; read -r -p "Press Enter to close."; exit 1; }
export PATH="$PATH:/opt/homebrew/bin:/usr/local/bin:$HOME/.npm-global/bin:$HOME/.local/bin"
export PORT="${PORT:-8765}"
URL="http://127.0.0.1:$PORT"
if curl -s "$URL/healthz" | grep -q returnless; then echo "ReturnLess is already running."; open "$URL"; exit 0; fi
command -v python3 >/dev/null || fail "Python 3 is missing. Install it from python.org, then try again."
if [ ! -f .venv/ready ]; then
  echo "First start: installing (needs internet, about a minute)..."
  python3 -m venv .venv && .venv/bin/pip install -q -r requirements.txt && touch .venv/ready || fail "Installation failed. Check your internet connection and try again."
fi
if [ -f .env ]; then set -a; . ./.env; set +a; fi
export DEMO_INBOX="${DEMO_INBOX:-1}"
# No API key? Use the Claude Code login on this computer for live agents.
export RETURNLESS_USE_CLAUDE_CLI="${RETURNLESS_USE_CLAUDE_CLI:-1}"
(for _ in $(seq 60); do curl -s "$URL/healthz" >/dev/null && { [ -n "$NO_OPEN" ] || open "$URL"; break; }; sleep 0.5; done) &
echo "Starting ReturnLess at $URL"
exec .venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port "$PORT"
