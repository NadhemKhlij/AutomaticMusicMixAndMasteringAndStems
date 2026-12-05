@echo off
setlocal
rem Drag one or more songs onto this file. For each song it makes, in "<song> - mixmaster" next to it:
rem a report, masters at -14 and -10 LUFS, the 4 stems, a new mix from the stems, and A/B clips.
rem Your original files are never changed.
set "HERE=%~dp0"
if not exist "%HERE%.venv\Scripts\python.exe" (
  echo Run install.bat first.
  pause & exit /b 1
)
if "%~1"=="" (
  echo Drag a song file onto this .bat file.
  pause & exit /b 1
)
set "ARTIST=%MIXMASTER_ARTIST%"
if "%ARTIST%"=="" set "ARTIST=dictature"
:next
if "%~1"=="" goto :end
echo.
echo ===== %~nx1 =====
"%HERE%.venv\Scripts\python.exe" -m mixmaster all "%~1" --artist "%ARTIST%"
shift
goto :next
:end
echo.
echo All done.
pause
