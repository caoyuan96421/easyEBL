@echo off
rem Install easyEBL in this folder, or repair / update it: double-click.
rem Finds Python, then tools\install.py does the rest (.venv, missing packages, easyebl.exe, Desktop shortcut).
setlocal
cd /d "%~dp0"
set "CHECK=import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)"
set "PY="
for %%P in ("py -3" "python" "python3") do if not defined PY (
  %%~P -c "%CHECK%" >nul 2>nul && set "PY=%%~P"
)
if not defined PY if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" -c "%CHECK%" >nul 2>nul && set "PY=.venv\Scripts\python.exe"
)
if not defined PY (
  echo easyEBL needs Python 3.10 or newer, 64-bit, and none was found.
  echo Install it from https://www.python.org/downloads/windows/ and run install.bat again.
  goto failed
)
%PY% tools\install.py
if errorlevel 1 goto failed
echo.
if not defined EASYEBL_NO_PAUSE pause
exit /b 0
:failed
echo.
echo easyEBL was NOT installed.
if not defined EASYEBL_NO_PAUSE pause
exit /b 1
