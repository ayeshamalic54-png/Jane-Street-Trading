@echo off
setlocal
cd /d "%~dp0"

if /i "%~1"=="--yes" goto :CONFIRMED
echo ========================================================
echo   WARNING: THIS LAUNCHES DEMO ACCOUNTS (#117191147 / #5060420966)
echo   Real accounts (#530316 / #649570) will be STOPPED!
echo   For REAL accounts, close this window and run:
echo     1 - DEPLOY ALL BOTS (REAL) / DEPLOY_DUAL_BOT_VPS.bat
echo ========================================================
set "CONFIRM_DEMO="
set /p "CONFIRM_DEMO=Type DEMO to confirm Demo launch (or press Enter to cancel): "
if /i not "%CONFIRM_DEMO%"=="DEMO" (
    echo Cancelled. Real accounts untouched.
    pause
    exit /b 1
)
:CONFIRMED

echo ========================================================
echo   JANE STREET DUAL-ACCOUNT DEMO VPS DEPLOY + LAUNCHER
echo   Demo 1: #117191147  (DEMO-10K CORE)  - $10K / $52 MaxRisk
echo   Demo 2: #5060420966 (DEMO-25K TITAN) - $25K / $130 MaxRisk
echo ========================================================
echo.

echo [1/3] Stopping previous Python bot processes gracefully...
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0stop_bots_gracefully.ps1"

echo [2/3] Pulling latest code from GitHub (origin/main)...
git checkout -- shared_config.json >nul 2>nul
git pull origin main
if errorlevel 1 (
    echo WARNING: git pull returned non-zero. Continuing with local files...
)

echo [3/3] Starting BOTH 10K Demo and 25K Demo bots simultaneously...
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0run_multi_accounts.ps1" -Mode Demo -Login10K 117191147 -Login25K 5060420966

echo.
echo ========================================================
echo   DONE! BOTH 10K Demo and 25K Demo windows launched!
echo   - Make sure "Algo Trading" button is GREEN (ON) in both MT5 windows!
echo.
echo   [BOT CONTROL] Keep this window open while bots are running.
echo   Press any key to GRACEFULLY STOP bots and open terminal for git pull!
echo ========================================================
pause

echo.
echo Gracefully stopping running bots...
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0stop_bots_gracefully.ps1" -CheckStayOpen
if "%ERRORLEVEL%"=="42" (
    echo.
    echo ========================================================
    echo   BOTS STOPPED GRACEFULLY! Terminal ready for commands:
    echo     git pull origin main
    echo     DEPLOY_DUAL_DEMO_VPS.bat
    echo ========================================================
    endlocal
    cmd /k cd /d "%~dp0"
) else (
    echo.
    echo ========================================================
    echo   BOTS STOPPED GRACEFULLY! Ready for: git pull origin main
    echo ========================================================
)
