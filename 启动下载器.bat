@echo off
chcp 65001 >nul
cd /d "%~dp0"
if not exist "bilibili_gui.pyw" (
    echo [ERROR] bilibili_gui.pyw not found.
    pause
    exit /b 1
)
where pyw >nul 2>nul
if %errorlevel%==0 (
    start "" pyw "%~dp0bilibili_gui.pyw"
    exit /b 0
)
where pythonw >nul 2>nul
if %errorlevel%==0 (
    start "" pythonw "%~dp0bilibili_gui.pyw"
    exit /b 0
)
where py >nul 2>nul
if %errorlevel%==0 (
    py "%~dp0bilibili_gui.pyw"
    if errorlevel 1 pause
    exit /b
)
where python >nul 2>nul
if %errorlevel%==0 (
    python "%~dp0bilibili_gui.pyw"
    if errorlevel 1 pause
    exit /b
)
echo [ERROR] Python was not found. Install Python 3.10 or newer.
pause
exit /b 1
