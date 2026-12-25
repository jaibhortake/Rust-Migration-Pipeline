#!/usr/bin/env bash
# The backend serves the built frontend on one port, reachable from this computer only.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../backend"
exec uv run --locked uvicorn app.main:app --host 127.0.0.1 --port "${PORT:-8280}"
