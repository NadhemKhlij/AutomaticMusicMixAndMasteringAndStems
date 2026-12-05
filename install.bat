@echo off
setlocal
rem One-time setup on Windows: creates a .venv folder here with mixmaster and Demucs.
rem Needs Python 3.9-3.12 and FFmpeg. Set PYTHON=C:\path\to\python.exe to pick a specific Python.
cd /d "%~dp0"

if defined PYTHON goto :found
for %%P in ("%LOCALAPPDATA%\Programs\python312-nuget\tools\python.exe" "%LOCALAPPDATA%\Programs\python312-nuget\python.exe" "%LOCALAPPDATA%\Programs\Python\Python312\python.exe") do (
  if exist %%P ( set PYTHON="%%~P" & goto :found )
)
where py >nul 2>nul && ( set "PYTHON=py -3.12" & goto :found )
where python >nul 2>nul && ( set "PYTHON=python" & goto :found )
echo Python was not found. Install Python 3.12 with: winget install -e --id Python.Python.3.12
echo If winget fails with error 1618 (another installer is stuck), restart the PC, or download the
echo "python" package 3.12 from https://www.nuget.org/packages/python , unzip it, and run:
echo   set PYTHON=C:\path\to\tools\python.exe
echo   install.bat
pause & exit /b 1

:found
where ffmpeg >nul 2>nul || echo NOTE: ffmpeg is not on PATH. If you just installed it with winget, mixmaster finds it anyway. Otherwise run: winget install -e --id Gyan.FFmpeg
echo Using Python: %PYTHON%
%PYTHON% -m venv .venv || ( echo Could not create the virtual environment. & pause & exit /b 1 )
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install -e ".[stems]" || ( echo Install failed. & pause & exit /b 1 )
echo.
echo Done. Double-click "mixmaster-app.bat" to open the window, or drag a song onto "drop-song-here.bat".
pause
