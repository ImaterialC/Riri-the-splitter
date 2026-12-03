@echo off
setlocal
chcp 65001 >nul
set "PYTHONUTF8=1"

where py >nul 2>nul
if not errorlevel 1 goto use_py
where python >nul 2>nul
if errorlevel 1 goto missing_python
goto use_python

:use_py
py -3 "%~dp0riri_cli.py" %*
set "RC=%ERRORLEVEL%"
goto finished

:use_python
python "%~dp0riri_cli.py" %*
set "RC=%ERRORLEVEL%"
goto finished

:missing_python
echo [ERROR] Python 3.10 or newer was not found. Install Python and enable PATH.
set "RC=9009"

:finished
if "%~1"=="" pause
exit /b %RC%
