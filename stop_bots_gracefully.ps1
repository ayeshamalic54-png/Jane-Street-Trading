param(
    [int]$WaitSeconds = 10,
    [switch]$CheckStayOpen
)

$ErrorActionPreference = "SilentlyContinue"
$RepoDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$StopFile = Join-Path $RepoDir ".stop_all_bots"

$botProcs = @(
    Get-CimInstance Win32_Process -Filter "Name LIKE 'python%'" |
        Where-Object { $_.CommandLine -like "*main.py*" }
)

if ($botProcs.Count -gt 0) {
    Set-Content -Path $StopFile -Value "STOP" -Encoding Ascii
    Write-Host "Sending graceful stop signal to $($botProcs.Count) running bot process(es)..." -ForegroundColor Yellow

    $botPids = @($botProcs | ForEach-Object { [int]$_.ProcessId })
    $deadline = (Get-Date).AddSeconds($WaitSeconds)
    while ((Get-Date) -lt $deadline) {
        $alive = @($botPids | Where-Object { Get-Process -Id $_ -ErrorAction SilentlyContinue })
        if ($alive.Count -eq 0) { break }
        Start-Sleep -Milliseconds 500
    }

    $stillAlive = @($botPids | Where-Object { Get-Process -Id $_ -ErrorAction SilentlyContinue })
    if ($stillAlive.Count -gt 0) {
        Write-Warning "Force-stopping remaining bot PID(s): $($stillAlive -join ', ')"
        foreach ($id in $stillAlive) {
            Stop-Process -Id $id -Force -ErrorAction SilentlyContinue
        }
    } else {
        Write-Host "[OK] All bot workers stopped gracefully & MT5 connections closed." -ForegroundColor Green
    }
} else {
    Write-Host "[OK] No running main.py bot processes found." -ForegroundColor DarkGray
}

Remove-Item -Path $StopFile -Force -ErrorAction SilentlyContinue

# Close idle worker PowerShell windows left behind by -NoExit (keeps crash errors only if not stopped via script)
$workerShells = @(
    Get-CimInstance Win32_Process -Filter "Name = 'powershell.exe'" |
        Where-Object {
            $_.ProcessId -ne $PID -and
            $_.CommandLine -like "*main.py*" -and
            $_.CommandLine -like "*--login*"
        }
)
foreach ($sh in $workerShells) {
    Stop-Process -Id ([int]$sh.ProcessId) -Force -ErrorAction SilentlyContinue
}

if ($CheckStayOpen) {
    $PauseMarker = Join-Path $RepoDir ".bots_paused_manual"
    Set-Content -Path $PauseMarker -Value "PAUSED" -Encoding Ascii -ErrorAction SilentlyContinue
    $myProc = Get-CimInstance Win32_Process -Filter "ProcessId = $PID"
    $cmdProc = if ($myProc) { Get-CimInstance Win32_Process -Filter "ProcessId = $($myProc.ParentProcessId)" } else { $null }
    $callerProc = if ($cmdProc) { Get-CimInstance Win32_Process -Filter "ProcessId = $($cmdProc.ParentProcessId)" } else { $null }

    $cmdLine = if ($cmdProc -and $cmdProc.CommandLine) { [string]$cmdProc.CommandLine } else { "" }
    $hasCmdC = $cmdLine -match '(?i)(?:^|\s)/c(?:\s|"|$)'
    $callerIsInteractiveShell = $callerProc -and ($callerProc.Name -match '^(?i)(powershell|pwsh)\.exe$')

    if ($hasCmdC -and -not $callerIsInteractiveShell) {
        exit 42
    }
}

exit 0
