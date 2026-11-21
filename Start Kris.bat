@echo off
rem Starts KRIS in the background (no console window) and opens it in your browser.
rem Running it again while KRIS is already running just opens the browser.
cd /d "%~dp0"
start "" "%~dp0venv\Scripts\pythonw.exe" -m app.web
