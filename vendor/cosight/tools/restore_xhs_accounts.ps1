# Restore Xiaohongshu accounts from .\cookies\*_xiaohongshu_cookies.json
# Run AFTER xhs-server is up:
#   powershell -ExecutionPolicy Bypass -File tools/restore_xhs_accounts.ps1

$ErrorActionPreference = "Stop"
$base = "http://127.0.0.1:8000"
Set-Location (Split-Path $PSScriptRoot -Parent)

try {
    Invoke-WebRequest "$base/docs" -UseBasicParsing -TimeoutSec 5 | Out-Null
} catch {
    Write-Host "[xhs] server not running at $base"
    Write-Host "[xhs] start first: powershell -File tools/start_xhs_server.ps1"
    exit 1
}

$files = Get-ChildItem ".\cookies\*_xiaohongshu_cookies.json" -ErrorAction SilentlyContinue
if (-not $files) {
    Write-Host "[xhs] no cookie files under .\cookies"
    exit 1
}

foreach ($f in $files) {
    if ($f.Name -match "^(\d+)_xiaohongshu_cookies\.json$") {
        $phone = $Matches[1]
        Write-Host "[xhs] restoring $phone ..."
        try {
            $r = Invoke-RestMethod -Method Post -Uri "$base/account/add_from_cookies?phone_number=$phone" -TimeoutSec 120
            Write-Host "[xhs] $phone => $($r.message)"
        } catch {
            Write-Host "[xhs] $phone failed: $($_.Exception.Message)"
        }
    }
}

Write-Host ""
Write-Host "[xhs] status:"
(Invoke-RestMethod "$base/account/status" -TimeoutSec 15) | ConvertTo-Json -Depth 4
