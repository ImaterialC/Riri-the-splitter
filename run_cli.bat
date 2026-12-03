@echo off
setlocal
chcp 65001 >nul
set "PYTHONUTF8=1"

where py >nul 2>nul
if not errorlevel 1 (
    py -3 "%~dp0riri_cli.py" %*
    set "RC=%ERRORLEVEL%"
) else (
    where python >nul 2>nul
    if errorlevel 1 (
        echo [ERROR] Python 3.10+ tidak ditemukan. Install Python dan aktifkan PATH.
        set "RC=9009"
    ) else (
        python "%~dp0riri_cli.py" %*
        set "RC=%ERRORLEVEL%"
    )
)

if "%~1"=="" pause
exit /b %RC%
