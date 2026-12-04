@echo off
title AI SANTA - 3D Workshop Web UI
cd /d "%~dp0"

echo ===================================================
echo   Starting AI SANTA 3D Workshop Web UI...
echo   URL: http://127.0.0.1:8001
echo ===================================================

set PYTHONIOENCODING=utf-8
start "" http://127.0.0.1:8001

if exist ".venv\Scripts\python.exe" (
    .venv\Scripts\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port 8001
) else (
    python -m uvicorn backend.main:app --host 127.0.0.1 --port 8001
)
