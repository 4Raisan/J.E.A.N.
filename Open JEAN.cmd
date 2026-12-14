@echo off
setlocal
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0tools\install\bootstrap.ps1"
if errorlevel 1 exit /b 1
set "PATH=%LOCALAPPDATA%\JEAN\bin;%PATH%"
set "JEAN="
if exist "jean.exe" set "JEAN=jean.exe"
if not defined JEAN if exist "target\release\jean.exe" set "JEAN=target\release\jean.exe"
if not defined JEAN if exist "target\debug\jean.exe" set "JEAN=target\debug\jean.exe"
if not defined JEAN (
    echo J.E.A.N. could not repair a required dependency.
    echo.
    echo jean.exe
    echo   Check still failing: jean.exe is not in this folder.
    echo   What to do: On Windows, from an x64 Visual Studio developer shell, run cargo build --release --locked --bin jean and copy jean.exe next to this file. Then start J.E.A.N. again.
    pause
    exit /b 1
)
echo JEAN local console
echo Type /help for commands, /status for session state, or /quit to exit.
echo Voice and model-backed replies require a configured backend.
echo.
"%JEAN%" interact --tty
if errorlevel 1 pause
