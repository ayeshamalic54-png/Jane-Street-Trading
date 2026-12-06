# Launch Both Blue Guardian Nano Step-2 Accounts Simultaneously (No Cross-Contamination)
# Automatically detects .venv\Scripts\python.exe, clones C:\MT5_25K_Guardian if missing,
# and launches #530316 (BG-10K CORE) + #649570 (BG-25K TITAN) side-by-side.

$ErrorActionPreference = "Stop"
$RepoDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $RepoDir

$VenvPy = Join-Path $RepoDir ".venv\Scripts\python.exe"
$PyExe = if (Test-Path $VenvPy) { $VenvPy } else { "python" }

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
        if (Test-Path $Term25K) {
            Write-Host "Launching 2nd MT5 terminal in /portable mode..." -ForegroundColor Green
            Start-Process -FilePath $Term25K -ArgumentList "/portable" -WorkingDirectory $Term25KDir
            Start-Sleep -Seconds 6
            Write-Host "IMPORTANT: Please click 'Algo Trading' button (Green ON) inside the 2nd MT5 window for #649570!" -ForegroundColor Yellow
        }
    }
} else {
    # Ensure 2nd portable MT5 terminal is open with /portable
    $running25 = Get-Process terminal64 -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $Term25K }
    if (-not $running25) {
        Write-Host "Opening 2nd portable MT5 terminal ($Term25K)..." -ForegroundColor Green
        Start-Process -FilePath $Term25K -ArgumentList "/portable" -WorkingDirectory $Term25KDir
        Start-Sleep -Seconds 5
    }
}

Write-Host "Starting Worker 1: BG-10K CORE (#530316) -> $Term10K" -ForegroundColor Cyan
Start-Process -FilePath $PyExe -ArgumentList @("main.py", "--login", "530316", "--terminal", $Term10K, "--label", "BG-10K CORE") -WorkingDirectory $RepoDir

if (Test-Path $Term25K) {
    Write-Host "Starting Worker 2: BG-25K TITAN (#649570) -> $Term25K" -ForegroundColor Green
    Start-Process -FilePath $PyExe -ArgumentList @("main.py", "--login", "649570", "--terminal", $Term25K, "--label", "BG-25K TITAN") -WorkingDirectory $RepoDir
} else {
    Write-Warning "2nd portable MT5 terminal not found at '$Term25K'."
}
