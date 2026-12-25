#!/usr/bin/env bash
# Removes everything installed or built for this project: virtualenv, node_modules, builds, job data and the sandbox image.
# Source code and .env are kept. Docker's build cache is shared by all your projects, so it is left alone.
set -euo pipefail
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
for p in backend/.venv backend/data backend/.pytest_cache backend/.ruff_cache frontend/node_modules frontend/dist workspace; do
  if [ -e "$root/$p" ]; then rm -rf "${root:?}/$p"; echo "removed $p"; fi
done
find "$root/backend" -type d -name __pycache__ -prune -exec rm -rf {} +
if command -v docker >/dev/null && docker info >/dev/null 2>&1; then
  docker ps -aq --filter label=rust-migrator=1 | while read -r id; do docker rm -f "$id" >/dev/null; done
  docker images -q rust-migrator-sandbox | sort -u | while read -r id; do docker image rm -f "$id" >/dev/null; done
  echo "removed the sandbox image"
fi
