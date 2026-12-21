@echo off
setlocal
cd /d "%~dp0"
where node >nul 2>&1
if errorlevel 1 (
  echo Install Node.js 22 or newer and add it to PATH.
  pause
  exit /b 1
)
if not defined RECORDER_DATA set "RECORDER_DATA=%LOCALAPPDATA%\RobonautsFieldRecorder\Footage"
node recorder.mjs --open
if errorlevel 1 pause
