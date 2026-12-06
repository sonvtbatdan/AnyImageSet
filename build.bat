@echo off
REM Dong goi ban chay duoc (khong can cai Python) vao dist\AnyImageSet\
cd /d "%~dp0"
".venv\Scripts\python.exe" -m pip install -r requirements.txt pyinstaller
".venv\Scripts\python.exe" -m PyInstaller --noconfirm --clean AnyImageSet.spec
if errorlevel 1 (echo DONG GOI THAT BAI & pause & exit /b 1)
if not exist "dist\AnyImageSet\tools" mkdir "dist\AnyImageSet\tools"
copy /y tools\* "dist\AnyImageSet\tools\" >nul 2>nul
echo Xong: dist\AnyImageSet\AnyImageSet.exe
