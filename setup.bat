@echo off
REM One-time setup. Safe to run again. No activation needed.
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  py -m venv .venv 2>nul || python -m venv .venv
)
if not exist .venv\Scripts\python.exe (
  echo Could not create .venv. Install Python from python.org, then run this again.
  pause
  exit /b 1
)
set PY=.venv\Scripts\python
%PY% -m pip install --upgrade pip
REM Each package on its own, so one failure cannot block the rest.
for %%p in (pandas numpy openpyxl matplotlib pyirsdk) do (
  %PY% -m pip install %%p || echo *** %%p failed to install ***
)
REM Optional faster .ibt reader. Prebuilt wheel only; skipped if none exists for this Python.
%PY% -m pip install --only-binary=:all: -r requirements-ibt.txt >nul 2>&1 && echo libibt installed. || echo libibt skipped: .ibt files will be read with pyirsdk instead. That is fine.
echo.
echo Checking...
%PY% -c "import pandas, numpy, openpyxl, matplotlib, irsdk; print('Packages OK')" || echo *** Some packages are missing. Send this window's text to Claude. ***
%PY% -c "import tkinter; print('Windows OK')" || echo *** No tkinter: the logger will run in the terminal only. Reinstall Python with Tcl/Tk for the windows. ***
echo.
echo Setup done. Double-click start_logger.bat to record.
pause
