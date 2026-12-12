@echo off
setlocal
pushd "%~dp0" || exit /b 1
set "python=python"
if exist ".venv\Scripts\python.exe" set "python=.venv\Scripts\python.exe"

rem Read the entire block before Git can replace this batch file.
(
    "%python%" scripts\update.py
    if errorlevel 1 goto failed
    popd
    "%~dp0install.bat"
)

:failed
popd
pause
exit /b 1
