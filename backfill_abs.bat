@echo off
REM One time: adds ABS (from iRacing .ibt files) to your older sessions. Safe to run again.
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  echo No .venv here. Double-click setup.bat first, then run this again.
  pause
  exit /b 1
)
.venv\Scripts\python app\add_gps_from_ibt.py --all laps
pause
