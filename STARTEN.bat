@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
 echo Bitte zuerst INSTALLIEREN.bat ausfuehren.
 pause
 exit /b 1
)
".venv\Scripts\python.exe" app.py
if errorlevel 1 pause
