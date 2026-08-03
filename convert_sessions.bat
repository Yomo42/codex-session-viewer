@echo off
setlocal
if "%~1"=="" (
  echo Drag Sessions.zip, a JSONL file, or a session folder onto this BAT file.
  echo.
  pause
  exit /b 1
)

python "%~dp0codex_sessions_to_html.py" %*

echo.
pause
endlocal
