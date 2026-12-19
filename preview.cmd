@echo off
setlocal
cd /d "%~dp0"
call npm run build --prefix frontend
if errorlevel 1 goto failed
set "PYTHON=python"
if exist ".venv\Scripts\python.exe" set "PYTHON=.venv\Scripts\python.exe"
echo http://127.0.0.1:8717/
"%PYTHON%" scripts\preview.py
if not errorlevel 1 exit /b 0
:failed
pause
exit /b 1
