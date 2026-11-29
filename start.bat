@echo off
cd /d "%~dp0"
if not exist ".env" (
    copy ".env.example" ".env" >nul
)
echo Starting AI Subtitle Studio at http://127.0.0.1:8000
echo AI Auto Editor: http://127.0.0.1:8000/auto-editor.html
if exist "venv\Scripts\python.exe" (
    "venv\Scripts\python.exe" -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
) else (
    python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
)
