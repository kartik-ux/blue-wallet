#!/usr/bin/env bash
# Blue Wallet — convenience launcher
set -e
cd "$(dirname "$0")"

if [ ! -d ".venv" ]; then
  echo "→ Creating virtual environment in .venv"
  python3 -m venv .venv
fi

# shellcheck disable=SC1091
source .venv/bin/activate

echo "→ Installing dependencies"
pip install -q -r requirements.txt

if [ -z "$GEMINI_API_KEY" ]; then
  echo "ℹ  GEMINI_API_KEY not set — the AI assistant will be disabled."
  echo "   Set it with: export GEMINI_API_KEY='your-key'"
fi

echo "→ Starting Blue Wallet on http://localhost:5000"
exec python backend/app.py
