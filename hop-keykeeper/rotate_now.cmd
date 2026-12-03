@echo off
REM Manual TokenHarbor key rotation for opencode-hop. Double-click to run.
cd /d "%~dp0"
echo Rotating chat key now...
python "%~dp0rotate_now.py"
echo.
pause
