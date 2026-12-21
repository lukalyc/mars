@echo off
setlocal
cd /d "%~dp0"
set "NODE_BIN="
if exist "%~dp0..\bin\node.exe" (
  set "NODE_BIN=%~dp0..\bin\node.exe"
) else (
  where node >nul 2>&1
  if errorlevel 1 (
    echo Install Node.js 22 or newer and add it to PATH, or install via MARS install.ps1 -Role FieldRecorder.
    pause
    exit /b 1
  )
  set "NODE_BIN=node"
)
if not defined RECORDER_DATA set "RECORDER_DATA=%LOCALAPPDATA%\RobonautsFieldRecorder\Footage"
"%NODE_BIN%" recorder.mjs --open
if errorlevel 1 pause
