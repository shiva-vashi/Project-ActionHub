#!/usr/bin/env sh
# Starts the worker, the API or the web UI from the repository root: the start-*.ps1 scripts for Linux and macOS.
#   sh scripts/start.sh worker|api|web [--host H] [--port P]     APP_ENV picks the environment (default dev)
set -eu
case "${1:-}" in
  worker | api | web) ;;
  *) echo "usage: sh scripts/start.sh worker|api|web [options]" >&2; exit 2 ;;
esac
cd "$(dirname "$0")/.."
export APP_ENV="${APP_ENV:-dev}"
exec uv run --no-sync python -m project_action_hub "$@"
