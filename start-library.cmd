@echo off
if not exist "%~dp0.venv\Scripts\litgraph.exe" (
    powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0deploy.ps1"
    if errorlevel 3 goto failed
    if errorlevel 2 goto launch
    if errorlevel 1 goto failed
)
:launch
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0start-library.ps1"
if not errorlevel 1 exit /b 0
:failed
pause
exit /b 1
