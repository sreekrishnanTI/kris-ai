@echo off
rem Set (or change) the password your phone uses to open Kris. Typed here, never in the chat.
cd /d "%~dp0"
"%~dp0venv\Scripts\python.exe" -m app.web.phone set-password
echo.
pause
