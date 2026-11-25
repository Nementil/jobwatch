@echo off
REM Double-click launcher for the paste inbox. It opens the page in your browser.
REM Close this window, or press Ctrl+C in it, to stop the inbox.
cd /d "%~dp0"
if not exist "config.yaml" copy /y "config.example.yaml" "config.yaml" >nul
".venv\Scripts\python.exe" -m jobwatch inbox
echo.
pause
