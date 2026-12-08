@echo off
cd /d "%~dp0"
echo Re-running the rest of the demo (task graph, parallel run, policies, synchronization, aggregation, matrix, evaluation, regression).
echo Docker Desktop must be running. Do not close this window.
echo.
docker compose up -d --wait db
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0run_demo.ps1" -From 1
echo.
echo DONE. Scroll up to take screenshots. Press any key to close.
pause > nul
