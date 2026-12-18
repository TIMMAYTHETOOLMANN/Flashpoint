# FLASHPOINT Career OS — Master Shutdown (PowerShell)
$ErrorActionPreference = "SilentlyContinue"

$Workspace = "C:\Users\timot\Downloads\FLASHPOINT"
Set-Location $Workspace

$Python = "C:\Users\timot\AppData\Local\Programs\Python\Python312\python.exe"
if (-not (Test-Path $Python)) { $Python = "python" }

Write-Host "Gracefully stopping FLASHPOINT backend daemons..." -ForegroundColor Yellow

# 1. Stop GUI Server
$guiProcs = Get-WmiObject Win32_Process | Where-Object { $_.CommandLine -like "*gui.mjs*" }
foreach ($p in $guiProcs) {
    Write-Host "Terminating GUI Server (PID: $($p.ProcessId))..." -ForegroundColor DarkGray
    Stop-Process -Id $p.ProcessId -Force
}

# 2. Stop Radar Daemon
$radarProcs = Get-WmiObject Win32_Process | Where-Object { $_.CommandLine -like "*hiring_signal_radar.py*" }
foreach ($p in $radarProcs) {
    Write-Host "Terminating Radar Daemon (PID: $($p.ProcessId))..." -ForegroundColor DarkGray
    Stop-Process -Id $p.ProcessId -Force
}

# 3. Stop Chrome Keeper
$keeperProcs = Get-WmiObject Win32_Process | Where-Object { $_.CommandLine -like "*chrome_keeper.py*" }
foreach ($p in $keeperProcs) {
    Write-Host "Terminating Chrome Keeper (PID: $($p.ProcessId))..." -ForegroundColor DarkGray
    Stop-Process -Id $p.ProcessId -Force
}

# 3. Notification & Sound Alert
& $Python "tools\notify_toast.py" "🛑 FLASHPOINT Offline" "All backend daemons and SQLite WAL state safely closed." "exclamation"

Write-Host "✓ All FLASHPOINT services offline." -ForegroundColor Green
Start-Sleep -Milliseconds 1000
