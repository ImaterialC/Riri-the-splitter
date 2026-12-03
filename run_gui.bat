@echo off
setlocal
chcp 65001 >nul
set "PYTHONUTF8=1"

where pyw >nul 2>nul
if not errorlevel 1 (
    pyw -3 "%~dp0riri_gui.py" %*
    exit /b %ERRORLEVEL%
)

where pythonw >nul 2>nul
if not errorlevel 1 (
    pythonw "%~dp0riri_gui.py" %*
    exit /b %ERRORLEVEL%
)

echo [INFO] pythonw tidak tersedia; menjalankan GUI dengan console untuk diagnostik.
where py >nul 2>nul
if not errorlevel 1 (
    py -3 "%~dp0riri_gui.py" %*
) else (
    python "%~dp0riri_gui.py" %*
)
set "RC=%ERRORLEVEL%"
if not "%RC%"=="0" pause
exit /b %RC%
