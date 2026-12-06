# Launch Both Blue Guardian Nano Step-2 Accounts Simultaneously (No Cross-Contamination)
# Prereq on Singapore VPS for Account #2 (#649570 BG-25K TITAN):
#   1. Copy C:\Program Files\MetaTrader 5  -->  C:\MT5_25K_Guardian
#   2. Create shortcut or launch C:\MT5_25K_Guardian\terminal64.exe /portable
#   3. Log in once to 649570 on BlueGuardian-Server and enable "Algo Trading" toolbar button.
#
# Credentials stay inside .env / PostgreSQL mt5_accounts (never hardcoded in scripts).

$ErrorActionPreference = "Stop"
$RepoDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $RepoDir

$Term10K = if ($env:MT5_TERMINAL_530316) { $env:MT5_TERMINAL_530316 } else { "C:\Program Files\MetaTrader 5\terminal64.exe" }
$Term25K = if ($env:MT5_TERMINAL_649570) { $env:MT5_TERMINAL_649570 } else { "C:\MT5_25K_Guardian\terminal64.exe" }

Write-Host "Starting Worker 1: BG-10K CORE (#530316) -> $Term10K" -ForegroundColor Cyan
Start-Process -FilePath "python" -ArgumentList @("main.py", "--login", "530316", "--terminal", $Term10K, "--label", "BG-10K CORE") -WorkingDirectory $RepoDir

if (Test-Path $Term25K) {
    Write-Host "Starting Worker 2: BG-25K TITAN (#649570) -> $Term25K" -ForegroundColor Green
    Start-Process -FilePath "python" -ArgumentList @("main.py", "--login", "649570", "--terminal", $Term25K, "--label", "BG-25K TITAN") -WorkingDirectory $RepoDir
} else {
    Write-Warning "2nd portable MT5 terminal not found at '$Term25K'. Copy MT5 folder to '$Term25K' and run this script again to start BG-25K TITAN."
}
