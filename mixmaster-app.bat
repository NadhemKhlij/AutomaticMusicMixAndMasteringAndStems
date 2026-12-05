@echo off
rem Opens the mixmaster window. Run install.bat once first.
set "HERE=%~dp0"
if not exist "%HERE%.venv\Scripts\pythonw.exe" (
  echo Run install.bat first.
  pause
  exit /b 1
)
start "" "%HERE%.venv\Scripts\pythonw.exe" -m mixmaster.gui
