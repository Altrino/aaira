@echo off
REM Shares which days you drove with your iPhone widget. Run once: after that the logger does it by itself.
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  echo No .venv here. Double-click setup.bat first, then run this again.
  pause
  exit /b 1
)
.venv\Scripts\python app\share_activity.py %*
pause
