@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\pythonw.exe" (
    echo First run: creating the Python environment, please wait...
    py -3.13 -m venv .venv
    if errorlevel 1 goto error
    .venv\Scripts\python.exe -m pip install -r requirements.txt
    if errorlevel 1 goto error
)
start "" ".venv\Scripts\pythonw.exe" -m merodita
exit /b 0
:error
echo.
echo Startup failed. Please send the messages above to the developer.
pause
exit /b 1
