# Launch Multiple MT5 Accounts Simultaneously (Isolated Terminals + Isolated Workers)
# Modes:
#   -Real : Default dual real accounts (#530316 + #649570)
#   -Demo : Dual demo accounts (#117191147 + #5060420966, or custom overrides)
#   -All  : Dual real accounts (#530316 + #649570) + all enabled entries in extra_accounts.json
#   -Add  : Launch ONE additional account (-ExtraLogin) without stopping running bots
param(
    [ValidateSet("Real", "Demo", "All", "Add")]
    [string]$Mode = "Real",
    [string]$Login10K = "",
    [string]$Login25K = "",
    [string]$Label10K = "",
    [string]$Label25K = "",
    [string]$ExtraLogin = "",
    [string]$ExtraLabel = "",
    [string]$ExtraTerminalDir = ""
)

$ErrorActionPreference = "Stop"
$RepoDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $RepoDir
Remove-Item -Path (Join-Path $RepoDir ".bots_paused_manual") -Force -ErrorAction SilentlyContinue

$VenvPy = Join-Path $RepoDir ".venv\Scripts\python.exe"
$VenvAlt = Join-Path $RepoDir "venv\Scripts\python.exe"
$PyExe = if (Test-Path $VenvPy) { $VenvPy } elseif (Test-Path $VenvAlt) { $VenvAlt } else { "python" }
$BaseTerm = if ($env:MT5_TERMINAL_10K) { $env:MT5_TERMINAL_10K } elseif ($env:MT5_TERMINAL_530316) { $env:MT5_TERMINAL_530316 } else { "C:\Program Files\MetaTrader 5\terminal64.exe" }

function Ensure-PortableTerminal {
    param(
        [string]$SourceExe,
        [string]$TargetDir
    )
    $targetExe = Join-Path $TargetDir "terminal64.exe"
    $srcDir = Split-Path -Parent $SourceExe
    if (-not (Test-Path $targetExe)) {
        if (-not (Test-Path $SourceExe)) {
            Write-Warning "Base MetaTrader 5 terminal not found at '$SourceExe'."
            return $null
        }
        Write-Host "Creating portable MT5 terminal at $TargetDir ..." -ForegroundColor Yellow
        New-Item -ItemType Directory -Force -Path $TargetDir | Out-Null
        $prevEap = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        robocopy $srcDir $TargetDir /E /XD Logs logs Tester Sounds /XF uninstall.exe MetaEditor64.exe metatester64.exe /NFL /NDL /NJH /NJS | Out-Null
        $ErrorActionPreference = $prevEap
    }

    $portCfgDir = Join-Path $TargetDir "config"
    $dstServers = Join-Path $portCfgDir "servers.dat"
    if (Test-Path $targetExe) {
        $candidates = @()
        $candidates += Get-ChildItem (Join-Path $env:APPDATA "MetaQuotes\Terminal") -Recurse -Filter "servers.dat" -ErrorAction SilentlyContinue
        $baseServers = Join-Path $srcDir "Config\servers.dat"
        if (Test-Path $baseServers) { $candidates += Get-Item $baseServers }
        $bestServers = $candidates | Sort-Object Length, LastWriteTimeUtc -Descending | Select-Object -First 1
        if ($bestServers) {
            $dstInfo = if (Test-Path $dstServers) { Get-Item $dstServers } else { $null }
            $needsCopy = (-not $dstInfo) -or ($bestServers.Length -gt $dstInfo.Length) -or ($bestServers.LastWriteTimeUtc -gt $dstInfo.LastWriteTimeUtc)
            if ($needsCopy) {
                New-Item -ItemType Directory -Force -Path $portCfgDir | Out-Null
                Copy-Item $bestServers.FullName $dstServers -Force
                Write-Host "Synced broker servers.dat ($($bestServers.Length) bytes) into $portCfgDir" -ForegroundColor DarkGray
            }
        }
    }
    return $targetExe
}

function Optimize-Mt5Ini {
    param([string]$CommonIniPath)
    if (-not $CommonIniPath) { return }
    try {
        $iniDir = Split-Path -Parent $CommonIniPath
        if (-not (Test-Path $iniDir)) { New-Item -ItemType Directory -Force -Path $iniDir | Out-Null }
        $lines = if (Test-Path $CommonIniPath) { @(Get-Content $CommonIniPath -ErrorAction SilentlyContinue) } else { @("[Common]") }
        if ($lines.Count -eq 0) { $lines = @("[Common]") }
        $hasMaxBars = $false
        $hasNews = $false
        $updated = foreach ($ln in $lines) {
            if ($ln -match '^\s*MaxBars\s*=') { $hasMaxBars = $true; "MaxBars=5000" }
            elseif ($ln -match '^\s*NewsEnable\s*=') { $hasNews = $true; "NewsEnable=0" }
            else { $ln }
        }
        $out = [System.Collections.Generic.List[string]]::new()
        $out.AddRange([string[]]$updated)
        if (-not $hasMaxBars) { $out.Add("MaxBars=5000") }
        if (-not $hasNews) { $out.Add("NewsEnable=0") }
        Set-Content -Path $CommonIniPath -Value $out -Encoding Unicode
    } catch { }
}

function Start-Mt5BotWorker {
    param(
        [string]$Login,
        [string]$TerminalExe,
        [string]$Label,
        [bool]$UsePortable,
        [string]$PythonExe,
        [string]$WorkDir
    )
    if (-not $Login -or -not (Test-Path $TerminalExe)) {
        Write-Warning "Skipping worker #$Login ($Label): terminal not found at '$TerminalExe'."
        return
    }
    $termDir = Split-Path -Parent $TerminalExe
    $running = Get-Process terminal64 -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $TerminalExe }
    if (-not $running) {
        if ($UsePortable) {
            foreach ($bloat in @("MetaEditor64.exe", "metatester64.exe", "uninstall.exe")) {
                $bp = Join-Path $termDir $bloat
                if (Test-Path $bp) { Remove-Item $bp -Force -ErrorAction SilentlyContinue }
            }
            $soundsDir = Join-Path $termDir "Sounds"
            if (Test-Path $soundsDir) { Remove-Item $soundsDir -Recurse -Force -ErrorAction SilentlyContinue }
            Optimize-Mt5Ini -CommonIniPath (Join-Path $termDir "Config\common.ini")
            Write-Host "Opening portable MT5 terminal ($TerminalExe /portable)..." -ForegroundColor Green
            Start-Process -FilePath $TerminalExe -ArgumentList "/portable" -WorkingDirectory $termDir
            Start-Sleep -Seconds 6
        } else {
            Get-ChildItem (Join-Path $env:APPDATA "MetaQuotes\Terminal") -Directory -ErrorAction SilentlyContinue | ForEach-Object {
                $orig = Join-Path $_.FullName "origin.txt"
                if (Test-Path $orig) {
                    $origVal = (Get-Content $orig -Raw -ErrorAction SilentlyContinue)
                    if ($origVal -and $origVal.Trim().ToLower().StartsWith($termDir.Trim().ToLower())) {
                        Optimize-Mt5Ini -CommonIniPath (Join-Path $_.FullName "config\common.ini")
                    }
                }
            }
            Write-Host "Opening base MT5 terminal ($TerminalExe)..." -ForegroundColor Cyan
            Start-Process -FilePath $TerminalExe -WorkingDirectory $termDir
            Start-Sleep -Seconds 4
        }
    }
    Write-Host "Starting Worker: $Label (#$Login) -> $TerminalExe" -ForegroundColor Cyan
    $cmd = "`$host.UI.RawUI.WindowTitle = '$Label (#$Login)'; Set-Location '$WorkDir'; & '$PythonExe' main.py --login $Login --terminal '$TerminalExe' --label '$Label'"
    Start-Process -FilePath "powershell.exe" -ArgumentList @("-NoProfile", "-NoExit", "-Command", $cmd) -WorkingDirectory $WorkDir
}

Write-Host "Using Python: $PyExe | Mode: $Mode" -ForegroundColor DarkGray

if ($Mode -eq "Add") {
    if (-not $ExtraLogin) { throw "Provide -ExtraLogin when running in Add mode." }
    $effLabel = if ($ExtraLabel) { $ExtraLabel } else { "MT5 #$ExtraLogin" }
    $effDir = if ($ExtraTerminalDir) { $ExtraTerminalDir } else { "C:\MT5_Accounts\MT5_$ExtraLogin" }
    $extraExe = Ensure-PortableTerminal -SourceExe $BaseTerm -TargetDir $effDir
    if ($extraExe) {
        Start-Mt5BotWorker -Login $ExtraLogin -TerminalExe $extraExe -Label $effLabel -UsePortable $true -PythonExe $PyExe -WorkDir $RepoDir
    }
    exit 0
}

if ($Mode -eq "Demo") {
    $EffLogin10K = if ($Login10K) { $Login10K } else { "117191147" }
    $EffLogin25K = if ($Login25K) { $Login25K } else { "5060420966" }
    $EffLabel10K = if ($Label10K) { $Label10K } else { "DEMO-10K CORE" }
    $EffLabel25K = if ($Label25K) { $Label25K } else { "DEMO-25K TITAN" }
} else {
    $EffLogin10K = if ($Login10K) { $Login10K } else { "530316" }
    $EffLogin25K = if ($Login25K) { $Login25K } else { "649570" }
    $EffLabel10K = if ($Label10K) { $Label10K } else { "BG-10K CORE" }
    $EffLabel25K = if ($Label25K) { $Label25K } else { "BG-25K TITAN" }
}

$Term25KDir = "C:\MT5_25K_Guardian"
$Term25K = if ($env:MT5_TERMINAL_25K) { $env:MT5_TERMINAL_25K } elseif ($env:MT5_TERMINAL_649570) { $env:MT5_TERMINAL_649570 } else { Ensure-PortableTerminal -SourceExe $BaseTerm -TargetDir $Term25KDir }

Start-Mt5BotWorker -Login $EffLogin10K -TerminalExe $BaseTerm -Label $EffLabel10K -UsePortable $false -PythonExe $PyExe -WorkDir $RepoDir
Start-Sleep -Seconds 3
if ($Term25K) {
    Start-Mt5BotWorker -Login $EffLogin25K -TerminalExe $Term25K -Label $EffLabel25K -UsePortable $true -PythonExe $PyExe -WorkDir $RepoDir
}

if ($Mode -eq "All") {
    $rosterPath = Join-Path $RepoDir "extra_accounts.json"
    if (Test-Path $rosterPath) {
        $rawRoster = (Get-Content $rosterPath -Raw)
        if ($rawRoster -and $rawRoster.Trim()) {
            $extras = $rawRoster | ConvertFrom-Json
            if ($extras -isnot [System.Array]) { $extras = @($extras) }
            foreach ($acct in $extras) {
                if ($null -eq $acct -or $acct.enabled -eq $false) { continue }
                $xLogin = [string]$acct.login
                if (-not $xLogin -or $xLogin -eq $EffLogin10K -or $xLogin -eq $EffLogin25K) { continue }
                $xLabel = if ($acct.label) { [string]$acct.label } else { "MT5 #$xLogin" }
                $xDir = if ($acct.terminal_dir) { [string]$acct.terminal_dir } else { "C:\MT5_Accounts\MT5_$xLogin" }
                $xExe = Ensure-PortableTerminal -SourceExe $BaseTerm -TargetDir $xDir
                if ($xExe) {
                    Start-Sleep -Seconds 3
                    Start-Mt5BotWorker -Login $xLogin -TerminalExe $xExe -Label $xLabel -UsePortable $true -PythonExe $PyExe -WorkDir $RepoDir
                }
            }
        }
    }
}
