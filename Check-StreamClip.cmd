@echo off
setlocal
cd /d "%~dp0"
set "PYTHONUTF8=1"
if exist "resources\worker\streamclip-worker.exe" goto installed
if exist "build\media\ffmpeg.exe" set "STREAMCLIP_MEDIA=%~dp0build\media"
".venv\Scripts\python.exe" "scripts\check_subscription.py"
goto finished
:installed
set "STREAMCLIP_MEDIA=%~dp0resources\media"
"resources\worker\streamclip-worker.exe" --check-and-edit "resources\samples\jump.mp4"
:finished
set "RESULT=%ERRORLEVEL%"
pause
exit /b %RESULT%
