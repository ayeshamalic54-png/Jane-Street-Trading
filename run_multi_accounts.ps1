# Launch Both 10K & 25K Accounts Simultaneously (No Cross-Contamination)
# Supports -Mode Real (default: #530316 + #649570) or -Mode Demo (#5056986261 + #5059973150) plus custom overrides.
param(
    [ValidateSet("Real", "Demo")]
    [string]$Mode = "Real",
    [string]$Login10K = "",
    [string]$Login25K = "",
    [string]$Label10K = "",
    [string]$Label25K = ""
)

$ErrorActionPreference = "Stop"
$RepoDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $RepoDir

$VenvPy = Join-Path $RepoDir ".venv\Scripts\python.exe"
$VenvAlt = Join-Path $RepoDir "venv\Scripts\python.exe"
$PyExe = if (Test-Path $VenvPy) { $VenvPy } elseif (Test-Path $VenvAlt) { $VenvAlt } else { "python" }

if ($Mode -eq "Demo") {
    $EffLogin10K = if ($Login10K) { $Login10K } else { "5056986261" }
    $EffLogin25K = if ($Login25K) { $Login25K } else { "5059973150" }
    $EffLabel10K = if ($Label10K) { $Label10K } else { "DEMO-10K CORE" }
    $EffLabel25K = if ($Label25K) { $Label25K } else { "DEMO-25K TITAN" }
} else {
    $EffLogin10K = if ($Login10K) { $Login10K } else { "530316" }
    $EffLogin25K = if ($Login25K) { $Login25K } else { "649570" }
    $EffLabel10K = if ($Label10K) { $Label10K } else { "BG-10K CORE" }
    $EffLabel25K = if ($Label25K) { $Label25K } else { "BG-25K TITAN" }
}

$Term10K = if ($env:MT5_TERMINAL_10K) { $env:MT5_TERMINAL_10K } elseif ($env:MT5_TERMINAL_530316) { $env:MT5_TERMINAL_530316 } else { "C:\Program Files\MetaTrader 5\terminal64.exe" }
$Term25KDir = "C:\MT5_25K_Guardian"
$Term25K = if ($env:MT5_TERMINAL_25K) { $env:MT5_TERMINAL_25K } elseif ($env:MT5_TERMINAL_649570) { $env:MT5_TERMINAL_649570 } else { Join-Path $Term25KDir "terminal64.exe" }

Write-Host "Using Python: $PyExe | Mode: $Mode" -ForegroundColor DarkGray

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

# Ensure broker server config (servers.dat) exists inside C:\MT5_25K_Guardian\config
$PortCfgDir = Join-Path $Term25KDir "config"
if ((Test-Path $Term25K) -and (-not (Test-Path (Join-Path $PortCfgDir "servers.dat")))) {
    $SrcServers = Get-ChildItem (Join-Path $env:APPDATA "MetaQuotes\Terminal") -Recurse -Filter "servers.dat" -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($SrcServers) {
        New-Item -ItemType Directory -Force -Path $PortCfgDir | Out-Null
        Copy-Item $SrcServers.FullName (Join-Path $PortCfgDir "servers.dat") -Force
        Write-Host "Copied broker servers.dat into $PortCfgDir" -ForegroundColor DarkGray
    }
}

# Ensure 1st MT5 terminal is open
if (Test-Path $Term10K) {
    $running10 = Get-Process terminal64 -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $Term10K }
    if (-not $running10) {
        Write-Host "Opening 1st MT5 terminal ($Term10K)..." -ForegroundColor Cyan
        Start-Process -FilePath $Term10K -WorkingDirectory (Split-Path -Parent $Term10K)
        Start-Sleep -Seconds 4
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

Write-Host "Starting Worker 1: $EffLabel10K (#$EffLogin10K) -> $Term10K" -ForegroundColor Cyan
$Cmd10K = "`$host.UI.RawUI.WindowTitle = '$EffLabel10K (#$EffLogin10K)'; Set-Location '$RepoDir'; & '$PyExe' main.py --login $EffLogin10K --terminal '$Term10K' --label '$EffLabel10K'"
Start-Process -FilePath "powershell.exe" -ArgumentList @("-NoProfile", "-NoExit", "-Command", $Cmd10K) -WorkingDirectory $RepoDir

# Stagger Worker 2 launch slightly to eliminate simultaneous Postgres startup DDL contention
Start-Sleep -Seconds 3

if (Test-Path $Term25K) {
    Write-Host "Starting Worker 2: $EffLabel25K (#$EffLogin25K) -> $Term25K" -ForegroundColor Green
    $Cmd25K = "`$host.UI.RawUI.WindowTitle = '$EffLabel25K (#$EffLogin25K)'; Set-Location '$RepoDir'; & '$PyExe' main.py --login $EffLogin25K --terminal '$Term25K' --label '$EffLabel25K'"
    Start-Process -FilePath "powershell.exe" -ArgumentList @("-NoProfile", "-NoExit", "-Command", $Cmd25K) -WorkingDirectory $RepoDir
} else {
    Write-Warning "2nd portable MT5 terminal not found at '$Term25K'."
}
