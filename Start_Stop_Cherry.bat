@echo off
setlocal
cd /d "%~dp0"

if exist "%~dp0.venv\Scripts\python.exe" (
    "%~dp0.venv\Scripts\python.exe" "%~dp0toggle_cherry.py"
) else (
    python "%~dp0toggle_cherry.py"
)

endlocal
