@echo off
setlocal
cd /d "%~dp0"
where py >nul 2>nul
if errorlevel 1 (
  python -m venv .venv
) else (
  py -3 -m venv .venv
)
if errorlevel 1 goto fail
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto fail
".venv\Scripts\python.exe" -m tools.community_check
if errorlevel 1 goto fail
".venv\Scripts\python.exe" -c "import jobcockpit.ui.app"
if errorlevel 1 goto fail
echo Installation erfolgreich. STARTEN.bat verwenden.
pause
exit /b 0
:fail
echo Installation fehlgeschlagen. Python 3.11 oder 3.12 und Internetzugang pruefen.
pause
exit /b 1
