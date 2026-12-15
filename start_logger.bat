@echo off
REM Starts the data logger. Keep this file in the kit folder, next to the app folder.
cd /d "%~dp0"
if not exist app\record_laps.py (
  echo This file must sit in the kit folder, next to the app folder.
  echo Now it is in: %CD%
  pause
  exit /b 1
)
if not exist .venv\Scripts\python.exe (
  echo No .venv in %CD%
  echo Double-click setup.bat in this folder first, then run this again.
  pause
  exit /b 1
)
.venv\Scripts\python -c "import numpy, pandas, irsdk" >nul 2>&1
if errorlevel 1 (
  echo Packages are missing. Run setup.bat again and paste any *** lines to Claude.
  pause
  exit /b 1
)
.venv\Scripts\python -c "import tkinter" >nul 2>&1
if errorlevel 1 (
  echo No tkinter in this Python: running in the terminal only. Laps go to a new folder in laps.
  .venv\Scripts\python app\record_laps.py --no-window --out laps --auto-name %*
) else (
  .venv\Scripts\python app\record_laps.py %*
)
if errorlevel 1 pause
