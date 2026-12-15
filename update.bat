@echo off
REM Double-click to get the latest version. Your laps, sheets and .venv are never touched.
REM Runs from a temporary copy, because the update may replace this very file.
if not "%~1"=="--from-temp" (
  copy /y "%~f0" "%TEMP%\aaira_update.bat" >nul
  "%TEMP%\aaira_update.bat" --from-temp "%~dp0"
  exit /b
)
cd /d "%~2"
where git >nul 2>&1
if errorlevel 1 (
  echo Git is not installed. Install Git for Windows from git-scm.com, then run this again.
  pause
  exit /b 1
)
for /f %%h in ('git rev-parse HEAD') do set OLD=%%h
echo Getting the latest version...
REM --autostash keeps any edits you made (for example to app\checklist.json).
git pull --rebase --autostash
if errorlevel 1 (
  echo.
  echo *** Update failed. Nothing was lost. Send this window's text to Claude. ***
  pause
  exit /b 1
)
for /f %%h in ('git rev-parse HEAD') do set NEW=%%h
if "%OLD%"=="%NEW%" (
  echo Already up to date.
  pause
  exit /b 0
)
echo.
echo What changed:
git log --oneline %OLD%..%NEW%
git diff --quiet %OLD% %NEW% -- setup.bat app/requirements.txt app/requirements-ibt.txt requirements.txt requirements-ibt.txt
if errorlevel 1 (
  echo.
  echo Packages changed: running setup...
  call setup.bat
) else (
  if not exist .venv\Scripts\python.exe call setup.bat
)
echo.
echo Update done. Double-click start_logger.bat to record.
pause
