@echo off
cd /d "%~dp0"
echo Starting the Project 16 demo. Docker Desktop must be running.
echo This takes a few minutes. Do not close this window.
echo.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0run_demo.ps1"
echo.
echo DONE. Scroll up to take screenshots. Press any key to close.
pause > nul
