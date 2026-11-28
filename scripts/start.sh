#!/usr/bin/env bash
set -euo pipefail
repo_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo_dir"
venv_dir="${GEOFIND_VENV:-$repo_dir/.venv}"
exec "$venv_dir/bin/python" scripts/serve.py --server.address "${GEOFIND_BIND_ADDRESS:-0.0.0.0}" --browser.serverAddress "${GEOFIND_BROWSER_ADDRESS:-localhost}" --server.port "${PORT:-8501}"
