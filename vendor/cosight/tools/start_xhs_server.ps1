# Start Xiaohongshu FastAPI backend (reuse saved cookies; keep this window open)
# Usage (from Co-Sight-master):
#   powershell -ExecutionPolicy Bypass -File tools/start_xhs_server.ps1

$ErrorActionPreference = "Stop"
Set-Location (Split-Path $PSScriptRoot -Parent)

# Avoid Windows GBK crash on emoji in xhs-server license print
$env:PYTHONIOENCODING = "utf-8"
$env:PYTHONUTF8 = "1"
try { chcp 65001 | Out-Null } catch {}

$uvx = Get-Command uvx -ErrorAction SilentlyContinue
if (-not $uvx) {
    Write-Host "[xhs] uvx not found, installing uv ..."
    python -m pip install -U uv
    $py = (Get-Command python).Source
    $scripts = Join-Path (Split-Path $py -Parent) "Scripts"
    $env:Path = "$scripts;" + $env:Path
}

Write-Host "[xhs] starting xhs-server at http://127.0.0.1:8000 ..."
Write-Host "[xhs] cookies under .\cookies will be reused if valid."
Write-Host "[xhs] after boot, restore accounts:"
Write-Host "      powershell -File tools/restore_xhs_accounts.ps1"
Write-Host "[xhs] keep this window running."
Write-Host ""

& uvx --from xiaohongshu-automation xhs-server
