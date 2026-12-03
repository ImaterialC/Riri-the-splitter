@echo off
setlocal
chcp 65001 >nul
set "PYTHONUTF8=1"

REM Explorer appends dropped paths as quoted arguments; forward them unchanged to the GUI.

where pyw >nul 2>nul
if not errorlevel 1 goto use_pyw
where pythonw >nul 2>nul
if not errorlevel 1 goto use_pythonw
echo [INFO] A windowed Python interpreter was not found. Starting with console output.
where py >nul 2>nul
if not errorlevel 1 goto use_py_console
goto use_python_console

:use_pyw
pyw -3 "%~dp0riri_gui.py" %*
set "RC=%ERRORLEVEL%"
goto finished

:use_pythonw
pythonw "%~dp0riri_gui.py" %*
set "RC=%ERRORLEVEL%"
goto finished

:use_py_console
py -3 "%~dp0riri_gui.py" %*
set "RC=%ERRORLEVEL%"
goto finished

:use_python_console
python "%~dp0riri_gui.py" %*
set "RC=%ERRORLEVEL%"

:finished
if not "%RC%"=="0" pause
exit /b %RC%
