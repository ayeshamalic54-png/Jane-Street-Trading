@echo off
setlocal
cd /d "%~dp0"

echo ========================================================
echo   JANE STREET - ADD ^& RUN EXTRA MT5 ACCOUNT
echo   Runs cleanly alongside currently active bots!
echo ========================================================
echo.

set "PY_EXE=python"
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -c "import psycopg2" >nul 2>nul && set "PY_EXE=.venv\Scripts\python.exe"
)

"%PY_EXE%" register_extra_account.py --interactive --launch
if errorlevel 1 (
    echo.
    echo ERROR: Could not add/start extra account.
    pause
    exit /b 1
)

echo.
echo ========================================================
echo   DONE! New MT5 terminal ^& bot window opened separately!
echo   - Next time DEPLOY_DUAL_BOT_VPS.bat will launch all saved accounts together.
echo ========================================================
pause
