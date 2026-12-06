@echo off
cd /d "%~dp0"
REM Thieu thu vien thi tu cai
".venv\Scripts\python.exe" -c "import numpy, PIL, webview" >nul 2>&1 || call install_deps.bat
".venv\Scripts\python.exe" main.py
if errorlevel 1 pause
