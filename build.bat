@echo off
REM Dong goi ban chay duoc (khong can cai Python) vao dist\ImageSet\
cd /d "%~dp0"
".venv\Scripts\python.exe" -m pip install pyinstaller
".venv\Scripts\python.exe" -m PyInstaller --noconfirm --clean --windowed --name ImageSet --add-data "ui;ui" main.py
if errorlevel 1 (echo DONG GOI THAT BAI & pause & exit /b 1)
if not exist "dist\ImageSet\tools" mkdir "dist\ImageSet\tools"
copy /y tools\GeminiWatermarkTool* "dist\ImageSet\tools\" >nul 2>nul
echo Xong: dist\ImageSet\ImageSet.exe
