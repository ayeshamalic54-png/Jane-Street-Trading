@echo off
setlocal
cd /d "%~dp0"

echo ========================================================
echo   JANE STREET DUAL-ACCOUNT DEMO VPS DEPLOY + LAUNCHER
echo   Demo 1: #5055596269 (DEMO-10K CORE)  - $10K / $52 MaxRisk
echo   Demo 2: #5059973150 (DEMO-25K TITAN) - $25K / $130 MaxRisk
echo ========================================================
echo.

echo [1/3] Stopping previous Python bot processes...
powershell -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { $_.Name -like 'python*' -and $_.CommandLine -like '*main.py*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"

echo [2/3] Pulling latest code from GitHub (origin/main)...
git checkout -- shared_config.json >nul 2>nul
git pull origin main
if errorlevel 1 (
    echo WARNING: git pull returned non-zero. Continuing with local files...
)

echo [3/3] Starting BOTH 10K Demo and 25K Demo bots simultaneously...
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0run_multi_accounts.ps1" -Mode Demo -Login10K 5055596269 -Login25K 5059973150

echo.
echo ========================================================
echo   DONE! BOTH 10K Demo and 25K Demo windows launched!
echo   - Make sure "Algo Trading" button is GREEN (ON) in both MT5 windows!
echo ========================================================
pause
