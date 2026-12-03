@echo off
setlocal
chcp 65001 >nul
set "PYTHONUTF8=1"
set "RIRI_ROOT=%~dp0.."
for %%I in ("%RIRI_ROOT%") do set "RIRI_ROOT=%%~fI"
set "PYTHONPATH=%RIRI_ROOT%\src;%PYTHONPATH%"

where py >nul 2>nul
if not errorlevel 1 goto use_py
where python >nul 2>nul
if errorlevel 1 goto missing_python
goto use_python

:use_py
py -3 -m riri_splitter.cli %*
set "RC=%ERRORLEVEL%"
goto finished

:use_python
python -m riri_splitter.cli %*
set "RC=%ERRORLEVEL%"
goto finished

:missing_python
echo [ERROR] Python 3.10 or newer was not found. Install Python and enable PATH.
set "RC=9009"

:finished
if "%~1"=="" pause
exit /b %RC%
