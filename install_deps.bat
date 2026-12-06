@echo off
REM Cai thu vien con thieu vao .venv, ghi nhat ky ra install_deps.log
cd /d "%~dp0"
".venv\Scripts\python.exe" -m pip install -r requirements.txt > install_deps.log 2>&1
".venv\Scripts\python.exe" -c "import numpy, PIL, webview; print('OK numpy', numpy.__version__)" >> install_deps.log 2>&1
type install_deps.log
timeout /t 8 >nul
