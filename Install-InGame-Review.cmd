@echo off
setlocal
chcp 65001 >nul
set "PYTHONUTF8=1"
if defined SPIRE_REVIEW_PYTHON goto configured
py -3.11 -c "pass" >nul 2>&1
if not errorlevel 1 goto launcher
python -c "import sys; sys.exit(sys.version_info < (3, 11))" >nul 2>&1
if not errorlevel 1 goto path
echo Python 3.11 or later is required. Set SPIRE_REVIEW_PYTHON to your Python executable.
set "REVIEW_EXIT=1"
goto finish

:configured
"%SPIRE_REVIEW_PYTHON%" -B "%~dp0install.py"
goto result

:launcher
py -3.11 -B "%~dp0install.py"
goto result

:path
python -B "%~dp0install.py"

:result
set "REVIEW_EXIT=%ERRORLEVEL%"

:finish
pause
exit /b %REVIEW_EXIT%
