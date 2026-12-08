@echo off
cd /d "%~dp0"
echo Re-running the rest of the demo (coordination, batch, compare, tests, database failure, regression).
echo Docker Desktop must be running. Do not close this window.
echo.
docker compose up -d --wait db
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0run_demo.ps1" -From 3
echo.
echo DONE. Scroll up to take screenshots. Press any key to close.
pause > nul
