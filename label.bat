@echo off
REM Opens the labeling screen in your browser. Close this window to stop it.
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  echo No .venv here. Double-click setup.bat first, then run this again.
  pause
  exit /b 1
)
.venv\Scripts\python app\label_app.py %*
if errorlevel 1 pause
