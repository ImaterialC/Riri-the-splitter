@echo off
setlocal
chcp 65001 >nul
set "PYTHONUTF8=1"

REM Use a windowed interpreter and detach immediately so Explorer's cmd host closes.
REM Explorer-dropped paths are forwarded unchanged.

where pyw >nul 2>nul
if not errorlevel 1 goto use_pyw
where pythonw >nul 2>nul
if not errorlevel 1 goto use_pythonw

REM Never fall back to console python.exe; keep the app single-window.
powershell -NoProfile -WindowStyle Hidden -Command "Add-Type -AssemblyName PresentationFramework; [System.Windows.MessageBox]::Show('Riri needs pyw.exe or pythonw.exe to launch without a console. Repair or reinstall Python with the windowed interpreter.', 'Riri Splitter') | Out-Null" >nul 2>nul
exit /b 1

:use_pyw
start "" /b pyw -3 "%~dp0riri_gui.py" %*
exit /b 0

:use_pythonw
start "" /b pythonw "%~dp0riri_gui.py" %*
exit /b 0
