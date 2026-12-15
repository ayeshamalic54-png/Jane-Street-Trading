@echo off
setlocal
cd /d "%~dp0"
set "LAUNCH_MODE=%~1"
if "%LAUNCH_MODE%"=="" set "LAUNCH_MODE=All"

echo ========================================================
echo   JANE STREET MULTI-ACCOUNT VPS DEPLOY + LAUNCHER (%LAUNCH_MODE%)
echo   Account 1: #530316 (BG-10K CORE)  - $10K / $52 MaxRisk
echo   Account 2: #649570 (BG-25K TITAN) - $25K / $130 MaxRisk
echo ========================================================
echo.

echo [1/4] Stopping old Python bot processes gracefully...
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0stop_bots_gracefully.ps1"

echo [2/4] Pulling latest code from GitHub (origin/main)...
git checkout -- shared_config.json >nul 2>nul
git pull origin main
if errorlevel 1 (
    echo WARNING: git pull returned non-zero. Continuing with local files...
)

echo [3/4] Restarting Dashboard / API server (if PM2 or Node server active)...
where pm2 >nul 2>nul
if %errorlevel%==0 (
    call pm2 restart all
) else (
    echo Checking local Node server processes...
    powershell -NoProfile -Command "Get-CimInstance Win32_Process -Filter \"Name = 'node.exe'\" | Where-Object { $_.CommandLine -like '*index.mjs*' } | Select-Object ProcessId"
)

echo [4/4] Setting up portable MT5 terminals and starting bots (Mode: %LAUNCH_MODE%)...
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0run_multi_accounts.ps1" -Mode "%LAUNCH_MODE%"

echo.
echo ========================================================
echo   DONE! Check BOTH PowerShell windows + BOTH MT5 windows:
echo   - Make sure "Algo Trading" button is GREEN (ON) in both MT5 windows!
echo   - Dashboard: Switch freely between BG-10K CORE and BG-25K TITAN!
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
    echo     DEPLOY_DUAL_BOT_VPS.bat
    echo ========================================================
    endlocal
    cmd /k cd /d "%~dp0"
) else (
    echo.
    echo ========================================================
    echo   BOTS STOPPED GRACEFULLY! Ready for: git pull origin main
    echo ========================================================
)
