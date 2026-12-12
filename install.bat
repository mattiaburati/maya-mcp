@echo off
setlocal
pushd "%~dp0" || exit /b 1
set "venv=.venv\Scripts\python.exe"
set "python=python"
if exist "%venv%" set "python=%venv%"

"%python%" -c "import sys; sys.exit(0 if sys.version_info >= (3, 10) else 'MayaMCP requires Python 3.10 or later.')" || goto failed
if not exist "%venv%" (
    python -m venv .venv || goto failed
)
"%venv%" -m pip install -r requirements.txt || goto failed
"%venv%" -m pip check || goto failed
"%venv%" src\maya_mcp_server.py --version || goto failed

echo.
echo MCP client command: "%CD%\%venv%"
echo MCP client argument: "%CD%\src\maya_mcp_server.py"
echo Maya Python path: "%CD%\src"
echo For first-time setup, follow steps 2 and 3 in README.md.
echo After an update, restart Maya and the MCP client.
popd
pause
exit /b 0

:failed
echo Installation failed. Check the error above, then run install.bat again.
popd
pause
exit /b 1
