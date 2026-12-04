@echo off
setlocal
set "ROOT=%~dp0"
if not exist "%ROOT%release\Zermo.exe" (
  echo release\Zermo.exe not found. Run app\zermo\setup.ps1 first.
  pause
  exit /b 1
)
start "" "%ROOT%release\Zermo.exe" %*
