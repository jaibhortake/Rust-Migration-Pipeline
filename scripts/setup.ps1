# One-time setup on Windows: Python deps, frontend build, sandbox image.
# Requires: uv, Node.js 20+, Docker Desktop (running).
$ErrorActionPreference = "Stop"
$PSNativeCommandUseErrorActionPreference = $true   # PowerShell 7.4+: stop when uv, npm or docker fails
$root = Split-Path -Parent $PSScriptRoot
$env:UV_NATIVE_TLS = "1"   # use the Windows certificate store (works behind TLS-scanning antivirus/proxies)

if (-not (Test-Path "$root\.env")) { Copy-Item "$root\.env.example" "$root\.env"; Write-Host "Created .env: fill in the key of at least one language model provider" }

Push-Location "$root\backend"; uv sync --locked; Pop-Location
Push-Location "$root\frontend"; npm ci --no-audit --no-fund; npm run build; Pop-Location

# Networks that re-sign TLS (e.g. antivirus web shields) need their root CA inside the image build.
# Put such a CA as sandbox\certs\*.crt (git-ignored) before running this script.
docker build -t rust-migrator-sandbox:4 "$root\sandbox"
if ($LASTEXITCODE -ne 0) { throw "the sandbox image could not be built" }
Write-Host "Setup done. Start with: scripts\start.ps1  (then open http://127.0.0.1:8280)"
