@echo off
setlocal
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0tools\install\bootstrap.ps1"
if errorlevel 1 exit /b 1
set "PATH=%LOCALAPPDATA%\JEAN\bin;%PATH%"
if exist "%LOCALAPPDATA%\JEAN\runtime\Scripts\python.exe" (
    "%LOCALAPPDATA%\JEAN\runtime\Scripts\python.exe" "%~dp0tools\jean-desktop\jean-desktop.py"
) else (
    "%SystemRoot%\py.exe" -3 "%~dp0tools\jean-desktop\jean-desktop.py"
)
if errorlevel 1 pause
