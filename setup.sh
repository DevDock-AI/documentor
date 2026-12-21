#!/bin/sh
# Prepares this machine: Python packages, then whatever `documentor doctor` finds missing. It asks before it installs a program.
# Arguments go to doctor, for example: ./setup.sh --repo ../my-service   or   ./setup.sh --yes
set -e
cd "$(dirname "$0")"
if ! command -v uv >/dev/null 2>&1; then
  echo "uv is missing. Install it, then run this script again:"
  if command -v brew >/dev/null 2>&1; then echo "  brew install uv"; else echo "  https://docs.astral.sh/uv/getting-started/installation/"; fi
  echo "Or without uv, with Python 3.12 or newer:"
  echo "  python3 -m venv .venv && .venv/bin/pip install -r requirements.txt && .venv/bin/documentor doctor --install"
  exit 1
fi
uv sync --quiet
exec uv run documentor doctor --install "$@"
