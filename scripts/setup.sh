#!/usr/bin/env bash
# One-time setup on Linux and macOS: Python deps, frontend build, sandbox image.
# Requires: uv, Node.js 20+, Docker (running).
set -euo pipefail
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

for tool in uv npm docker; do
  command -v "$tool" >/dev/null || { echo "$tool is not installed" >&2; exit 1; }
done
docker info >/dev/null 2>&1 || { echo "Docker is not running" >&2; exit 1; }

if [ ! -f "$root/.env" ]; then
  (umask 077 && cp "$root/.env.example" "$root/.env")  # it will hold keys: readable by you only
  echo "Created .env: fill in the key of at least one language model provider"
fi

(cd "$root/backend" && uv sync --locked)
(cd "$root/frontend" && npm ci --no-audit --no-fund && npm run build)

# Networks that re-sign TLS need their root CA inside the image build: put it in sandbox/certs/*.crt (git-ignored) first.
docker build -t rust-migrator-sandbox:4 "$root/sandbox"
echo "Setup done. Start with: scripts/start.sh  (then open http://127.0.0.1:8280)"
