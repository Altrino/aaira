@echo off
REM Brings your old Garage 61 laps into laps\, a few at a time. Safe to stop and run again.
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  echo No .venv here. Double-click setup.bat first, then run this again.
  pause
  exit /b 1
)
.venv\Scripts\python app\import_garage61_history.py %*
pause
