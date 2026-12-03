@echo off
cd /d "%~dp0"
if not exist ".env" (
    copy ".env.example" ".env" >nul
)
echo.
echo ============================================================
echo   AI Subtitle Studio (Laptop + Phone Wi-Fi PWA)
echo ============================================================
echo   Laptop : http://127.0.0.1:8000
for /f "usebackq delims=" %%i in (`powershell -NoProfile -Command "(Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue | Where-Object { $_.IPAddress -notmatch '^(127\.|169\.254\.)' -and $_.InterfaceAlias -notmatch 'vEthernet|WSL|Loopback|VirtualBox|VMware' } | Sort-Object InterfaceMetric | Select-Object -First 1 -ExpandProperty IPAddress)"`) do (
    echo   Phone  : http://%%i:8000
    echo   Editor : http://%%i:8000/auto-editor.html
)
echo   Tip    : Open the Phone URL on Android Chrome and tap
echo            "Add to Home screen" / "Install app".
echo ============================================================
echo.
if exist "venv\Scripts\python.exe" (
    "venv\Scripts\python.exe" -m uvicorn backend.main:app --host 0.0.0.0 --port 8000
) else (
    python -m uvicorn backend.main:app --host 0.0.0.0 --port 8000
)
