@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Bitte zuerst INSTALLIEREN.bat ausfuehren.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" -m tools.gui_smoke
set "result=%errorlevel%"
if not "%result%"=="0" echo GUI-Test fehlgeschlagen.
pause
exit /b %result%
