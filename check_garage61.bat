@echo off
REM Shows which old laps Garage 61 has and how detailed they are. Changes none of your laps.
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  echo No .venv here. Double-click setup.bat first, then run this again.
  pause
  exit /b 1
)
.venv\Scripts\python app\check_garage61_history.py %*
pause
