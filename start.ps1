#!/usr/bin/env pwsh
# start.ps1 - Activate the venv and start the dev server (accessible on LAN/Wi-Fi for mobile PWA)
# Usage: .\start.ps1

$root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $root

if (-not (Test-Path "$root\.env")) {
    Copy-Item "$root\.env.example" "$root\.env"
    Write-Host "[!] Created .env from .env.example - add your OPENAI_API_KEY before testing AI features."
}

$lanIp = $null
try {
    $lanIp = (Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
        Where-Object {
            $_.IPAddress -notmatch '^(127\.|169\.254\.)' -and
            $_.InterfaceAlias -notmatch 'vEthernet|WSL|Loopback|VirtualBox|VMware'
        } |
        Sort-Object -Property InterfaceMetric |
        Select-Object -First 1 -ExpandProperty IPAddress)
} catch {}

Write-Host ""
Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "  AI Subtitle Studio" -ForegroundColor White
Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "  Laptop : http://127.0.0.1:8000"
if ($lanIp) {
    Write-Host "  Phone  : http://${lanIp}:8000" -ForegroundColor Green
    Write-Host "  Editor : http://${lanIp}:8000/auto-editor.html" -ForegroundColor Green
} else {
    Write-Host "  Phone  : http://<your-laptop-ip>:8000 (check ipconfig)" -ForegroundColor Yellow
}
Write-Host "  Tip    : Open the Phone URL in Chrome on Android and tap"
Write-Host "           'Add to Home screen' / 'Install app' for PWA mode."
Write-Host "============================================================" -ForegroundColor Cyan
Write-Host ""

& "$root\venv\Scripts\uvicorn.exe" backend.main:app --host 0.0.0.0 --port 8000 --reload
