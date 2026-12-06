# Launch Both Blue Guardian Nano Step-2 Accounts Simultaneously (No Cross-Contamination)
# Uses PowerShell -NoExit per worker so paths with spaces never split in PS 5.1 and logs remain visible.

$ErrorActionPreference = "Stop"
$RepoDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $RepoDir

$VenvPy = Join-Path $RepoDir ".venv\Scripts\python.exe"
$VenvAlt = Join-Path $RepoDir "venv\Scripts\python.exe"
$PyExe = if (Test-Path $VenvPy) { $VenvPy } elseif (Test-Path $VenvAlt) { $VenvAlt } else { "python" }

$Term10K = if ($env:MT5_TERMINAL_530316) { $env:MT5_TERMINAL_530316 } else { "C:\Program Files\MetaTrader 5\terminal64.exe" }
$Term25KDir = "C:\MT5_25K_Guardian"
$Term25K = if ($env:MT5_TERMINAL_649570) { $env:MT5_TERMINAL_649570 } else { Join-Path $Term25KDir "terminal64.exe" }

Write-Host "Using Python: $PyExe" -ForegroundColor DarkGray

# Auto-create 2nd portable MT5 copy if missing
if (-not (Test-Path $Term25K)) {
    $SrcDir = Split-Path -Parent $Term10K
    if (Test-Path $Term10K) {
        Write-Host "Creating 2nd portable MT5 terminal at $Term25KDir ..." -ForegroundColor Yellow
        New-Item -ItemType Directory -Force -Path $Term25KDir | Out-Null
        $prevEap = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        robocopy $SrcDir $Term25KDir /E /XD Logs logs Tester /NFL /NDL /NJH /NJS | Out-Null
        $ErrorActionPreference = $prevEap
    }
}

# Ensure broker server config (servers.dat) exists inside C:\MT5_25K_Guardian\config so BlueGuardian-Server connects immediately
$PortCfgDir = Join-Path $Term25KDir "config"
if ((Test-Path $Term25K) -and (-not (Test-Path (Join-Path $PortCfgDir "servers.dat")))) {
    $SrcServers = Get-ChildItem (Join-Path $env:APPDATA "MetaQuotes\Terminal") -Recurse -Filter "servers.dat" -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($SrcServers) {
        New-Item -ItemType Directory -Force -Path $PortCfgDir | Out-Null
        Copy-Item $SrcServers.FullName (Join-Path $PortCfgDir "servers.dat") -Force
        Write-Host "Copied broker servers.dat into $PortCfgDir" -ForegroundColor DarkGray
    }
}

# Launch 2nd portable MT5 terminal if not running
if (Test-Path $Term25K) {
    $running25 = Get-Process terminal64 -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $Term25K }
    if (-not $running25) {
        Write-Host "Opening 2nd portable MT5 terminal ($Term25K /portable)..." -ForegroundColor Green
        Start-Process -FilePath $Term25K -ArgumentList "/portable" -WorkingDirectory $Term25KDir
        Start-Sleep -Seconds 6
    }
}

Write-Host "Starting Worker 1: BG-10K CORE (#530316) -> $Term10K" -ForegroundColor Cyan
$Cmd10K = "`$host.UI.RawUI.WindowTitle = 'BG-10K CORE (#530316)'; Set-Location '$RepoDir'; & '$PyExe' main.py --login 530316 --terminal '$Term10K' --label 'BG-10K CORE'"
Start-Process -FilePath "powershell.exe" -ArgumentList @("-NoProfile", "-NoExit", "-Command", $Cmd10K) -WorkingDirectory $RepoDir

if (Test-Path $Term25K) {
    Write-Host "Starting Worker 2: BG-25K TITAN (#649570) -> $Term25K" -ForegroundColor Green
    $Cmd25K = "`$host.UI.RawUI.WindowTitle = 'BG-25K TITAN (#649570)'; Set-Location '$RepoDir'; & '$PyExe' main.py --login 649570 --terminal '$Term25K' --label 'BG-25K TITAN'"
    Start-Process -FilePath "powershell.exe" -ArgumentList @("-NoProfile", "-NoExit", "-Command", $Cmd25K) -WorkingDirectory $RepoDir
} else {
    Write-Warning "2nd portable MT5 terminal not found at '$Term25K'."
}
