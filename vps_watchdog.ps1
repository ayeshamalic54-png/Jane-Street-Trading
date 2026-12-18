param(
    [switch]$AtLogon
)

$ErrorActionPreference = "SilentlyContinue"
$RepoDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $RepoDir

$LogFile = Join-Path $RepoDir "vps_watchdog.log"
function Write-WatchdogLog([string]$Msg) {
    try {
        if ((Test-Path $LogFile) -and ((Get-Item $LogFile).Length -gt 262144)) {
            $tail = Get-Content $LogFile -Tail 200
            Set-Content -Path $LogFile -Value $tail -Encoding UTF8
        }
        $ts = (Get-Date).ToUniversalTime().ToString("yyyy-MM-dd HH:mm:ss")
        Add-Content -Path $LogFile -Value "$ts UTC - $Msg" -Encoding UTF8
    } catch {}
}

$StopFile = Join-Path $RepoDir ".stop_all_bots"
$PauseMarker = Join-Path $RepoDir ".bots_paused_manual"
if ((Test-Path $StopFile) -or (Test-Path $PauseMarker)) {
    exit 0
}

# Skip if launcher or graceful-stop helper is currently running
$busyProcs = @(
    Get-CimInstance Win32_Process | Where-Object {
        $_.ProcessId -ne $PID -and (
            $_.CommandLine -like "*DEPLOY_DUAL_BOT_VPS*" -or
            $_.CommandLine -like "*DEPLOY_DUAL_DEMO_VPS*" -or
            $_.CommandLine -like "*run_multi_accounts.ps1*" -or
            $_.CommandLine -like "*stop_bots_gracefully.ps1*"
        )
    }
)
if ($busyProcs.Count -gt 0) {
    exit 0
}

$runningBots = @(
    Get-CimInstance Win32_Process -Filter "Name LIKE 'python%'" |
        Where-Object { $_.CommandLine -like "*main.py*" }
)

function Test-TierRunning([string[]]$Logins) {
    foreach ($p in $runningBots) {
        foreach ($lg in $Logins) {
            if ($p.CommandLine -match "--login\s+$lg\b") {
                return $true
            }
        }
    }
    return $false
}

# Cold boot / logon: if zero workers are alive, launch full Real stack in active session
if ($runningBots.Count -eq 0) {
    Write-WatchdogLog "Recovery trigger (AtLogon=$AtLogon): 0 python workers alive -> launching Real stack (-Mode All)"
    powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $RepoDir "run_multi_accounts.ps1") -Mode "All"
    exit 0
}

# Partial crash recovery: restart only missing tier workers without touching live workers
$has10k = Test-TierRunning @("530316", "117191147")
$has25k = Test-TierRunning @("649570", "5060420966")

if (-not $has10k) {
    Write-WatchdogLog "10K worker missing -> recovering BG-10K CORE (#530316)"
    $baseTerm = if ($env:MT5_TERMINAL_10K) { $env:MT5_TERMINAL_10K } else { "C:\Program Files\MetaTrader 5\terminal64.exe" }
    $VenvPy = Join-Path $RepoDir ".venv\Scripts\python.exe"
    $PyExe = if (Test-Path $VenvPy) { $VenvPy } else { "python" }
    if (Test-Path $baseTerm) {
        $runTerm = Get-Process terminal64 -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $baseTerm }
        if (-not $runTerm) {
            Start-Process -FilePath $baseTerm -WorkingDirectory (Split-Path -Parent $baseTerm)
            Start-Sleep -Seconds 5
        }
        $cmd10k = "`$host.UI.RawUI.WindowTitle = 'BG-10K CORE (#530316)'; Set-Location '$RepoDir'; & '$PyExe' main.py --login 530316 --terminal '$baseTerm' --label 'BG-10K CORE'"
        Start-Process -FilePath "powershell.exe" -ArgumentList @("-NoProfile", "-NoExit", "-Command", $cmd10k) -WorkingDirectory $RepoDir
    }
}

if (-not $has25k) {
    Write-WatchdogLog "25K worker missing -> recovering BG-25K TITAN (#649570)"
    powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $RepoDir "run_multi_accounts.ps1") -Mode "Add" -ExtraLogin "649570" -ExtraLabel "BG-25K TITAN" -ExtraTerminalDir "C:\MT5_25K_Guardian"
}

$rosterPath = Join-Path $RepoDir "extra_accounts.json"
if (Test-Path $rosterPath) {
    $rawRoster = (Get-Content $rosterPath -Raw)
    if ($rawRoster -and $rawRoster.Trim()) {
        $extras = $rawRoster | ConvertFrom-Json
        if ($extras -isnot [System.Array]) { $extras = @($extras) }
        foreach ($acct in $extras) {
            if ($null -eq $acct -or $acct.enabled -eq $false) { continue }
            $xLogin = [string]$acct.login
            if (-not $xLogin -or $xLogin -in @("530316", "117191147", "649570", "5060420966")) { continue }
            if (-not (Test-TierRunning @($xLogin))) {
                $xLabel = if ($acct.label) { [string]$acct.label } else { "MT5 #$xLogin" }
                $xDir = if ($acct.terminal_dir) { [string]$acct.terminal_dir } else { "C:\MT5_Accounts\MT5_$xLogin" }
                powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $RepoDir "run_multi_accounts.ps1") -Mode "Add" -ExtraLogin $xLogin -ExtraLabel $xLabel -ExtraTerminalDir $xDir
            }
        }
    }
}
