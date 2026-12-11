#!/usr/bin/env bash
# SonicShare launcher: one command, from any folder.
#
#   ./start.sh                 serve the web app locally (same files Vercel serves)
#   ./start.sh sim             run the simulator (add options, e.g. ./start.sh sim --plot)
#   ./start.sh send -m "Hi"    command-line sender
#   ./start.sh receive         command-line receiver
#   ./start.sh test            run the Python and JavaScript test suites
#
# The web app needs only Python itself. The other commands create .venv and
# install the libraries on first run (again only if requirements.txt changes).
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

case "${1:-app}" in
  -h|--help|help) sed -n '2,11p' "$SELF" | sed 's/^# \{0,1\}//'; exit 0 ;;
  app|-*)
    # The web app runs entirely in the browser; serving it needs no libraries.
    [ "${1:-}" = app ] && shift
    PY="$(find_python)" || die "Python 3.10 or newer is required (macOS: brew install python)."
    exec "$PY" "$ROOT/prototype/app.py" "$@" ;;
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
command="$1"
case "$command" in
  sim|simulate)   shift; exec "$PYTHON" simulate.py "$@" ;;
  send|sender)    shift; exec "$PYTHON" sender.py "$@" ;;
  receive|receiver) shift; exec "$PYTHON" receiver.py "$@" ;;
  test|tests)
    shift
    "$PYTHON" -m pytest -q "$@"
    if command -v node >/dev/null 2>&1; then
      say "JavaScript modem tests"
      exec node --test "$ROOT/tests-js/"
    else
      say "node not found: skipped the JavaScript tests"
    fi ;;
  *)              die "unknown command '$command' (try ./start.sh help)" ;;
esac
