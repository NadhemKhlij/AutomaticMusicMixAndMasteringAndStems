@echo off
setlocal
rem One-time setup on Windows: creates a .venv folder here with mixmaster and Demucs.
rem Needs Python 3.9-3.12 and FFmpeg. Set PYTHON=C:\path\to\python.exe to pick a specific Python.
cd /d "%~dp0"

if defined PYTHON goto :found
for %%P in ("%LOCALAPPDATA%\Programs\python312-nuget\tools\python.exe" "%LOCALAPPDATA%\Programs\python312-nuget\python.exe" "%LOCALAPPDATA%\Programs\Python\Python312\python.exe") do (
  if exist %%P ( set PYTHON="%%~P" & goto :found )
)
where py >nul 2>nul && ( set "PYTHON=py -3" & goto :found )
where python >nul 2>nul && ( set "PYTHON=python" & goto :found )
echo Python was not found. Install Python 3.12 from https://www.python.org/downloads/ and run this again.
pause & exit /b 1

:found
where ffmpeg >nul 2>nul || echo WARNING: ffmpeg is not on PATH. Install it with: winget install -e --id Gyan.FFmpeg
echo Using Python: %PYTHON%
%PYTHON% -m venv .venv || ( echo Could not create the virtual environment. & pause & exit /b 1 )
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install -e ".[stems]" || ( echo Install failed. & pause & exit /b 1 )
echo.
echo Done. Drag a song onto "drop-song-here.bat" to process it.
pause
