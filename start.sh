#!/usr/bin/env bash
# SonicShare launcher: one command, from any folder.
#
#   ./start.sh                 start the app (opens in your browser)
#   ./start.sh sim             run the simulator (add options, e.g. ./start.sh sim --plot)
#   ./start.sh send -m "Hi"    command-line sender
#   ./start.sh receive         command-line receiver
#   ./start.sh test            run the test suite
#
# First run: creates a virtual environment in .venv and installs the libraries.
# Later runs: reinstalls only if prototype/requirements.txt has changed.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV="$ROOT/.venv"
REQS="$ROOT/prototype/requirements.txt"
STAMP="$VENV/.requirements.sha256"

SELF="$ROOT/$(basename "${BASH_SOURCE[0]}")"

say() { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
die() { printf '\033[1;31merror:\033[0m %s\n' "$*" >&2; exit 1; }

find_python() {
  # Prefer versions with prebuilt NumPy/SciPy wheels; fall back to plain python3.
  for candidate in python3.14 python3.13 python3.12 python3.11 python3.10 python3; do
    if command -v "$candidate" >/dev/null 2>&1 &&
       "$candidate" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null; then
      echo "$candidate"; return 0
    fi
  done
  return 1
}

case "${1:-}" in
  -h|--help|help) sed -n '2,11p' "$SELF" | sed 's/^# \{0,1\}//'; exit 0 ;;
esac

if [ ! -x "$VENV/bin/python" ]; then
  PY="$(find_python)" || die "Python 3.10 or newer is required (macOS: brew install python)."
  say "Creating virtual environment with $("$PY" --version)…"
  "$PY" -m venv "$VENV" || die "could not create $VENV"
fi

current_hash="$(shasum -a 256 "$REQS" | cut -d' ' -f1)"
if [ ! -f "$STAMP" ] || [ "$(cat "$STAMP")" != "$current_hash" ]; then
  say "Installing libraries (first run or requirements changed; this takes a minute)…"
  "$VENV/bin/python" -m pip install --quiet --upgrade pip
  "$VENV/bin/python" -m pip install --quiet -r "$REQS" || die "library installation failed (see messages above)"
  echo "$current_hash" > "$STAMP"
fi

cd "$ROOT/prototype"
PYTHON="$VENV/bin/python"
command="${1:-app}"
case "$command" in
  app)            shift $(( $# > 0 ? 1 : 0 )); exec "$PYTHON" app.py "$@" ;;
  sim|simulate)   shift; exec "$PYTHON" simulate.py "$@" ;;
  send|sender)    shift; exec "$PYTHON" sender.py "$@" ;;
  receive|receiver) shift; exec "$PYTHON" receiver.py "$@" ;;
  test|tests)     shift; exec "$PYTHON" -m pytest -q "$@" ;;
  -*)             exec "$PYTHON" app.py "$@" ;;   # e.g. ./start.sh --port 9000
  *)              die "unknown command '$command' (try ./start.sh help)" ;;
esac
