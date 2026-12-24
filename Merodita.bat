@echo off
setlocal
cd /d "%~dp0"
rem Prefer the locally installed, signed Python runtime. This avoids the
rem unsigned Merodita.exe SmartScreen prompt on this machine.
if exist ".venv\Scripts\pythonw.exe" (
    start "" ".venv\Scripts\pythonw.exe" -m merodita
    exit /b 0
)
if exist "dist\Merodita\Merodita.exe" (
    start "" "dist\Merodita\Merodita.exe"
    exit /b 0
)
echo Cannot find a Merodita launcher.
echo Run run.bat to create the Python environment or rebuild the package.
pause
exit /b 1
