@echo off
setlocal
cd /d "%~dp0"
rem Prefer the locally installed, signed Python runtime. This avoids the
rem unsigned Sonnet.exe SmartScreen prompt on this machine.
if exist ".venv\Scripts\pythonw.exe" (
    start "" ".venv\Scripts\pythonw.exe" -m sonnet
    exit /b 0
)
if exist "dist\Sonnet\Sonnet.exe" (
    start "" "dist\Sonnet\Sonnet.exe"
    exit /b 0
)
echo Cannot find a Sonnet launcher.
echo Run run.bat to create the Python environment or rebuild the package.
pause
exit /b 1
