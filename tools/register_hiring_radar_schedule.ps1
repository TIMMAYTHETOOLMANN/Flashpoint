# FLASHPOINT — Register Hiring Signal Radar as Persistent Background Task
# Fixed: NO shell redirection inside ScheduledTaskAction -Argument (uses Python --log-file instead).
# Uses Interactive Limited user principal so Task Scheduler registers reliably without UAC failure.

$TaskName  = "FLASHPOINT_HiringSignalRadar"
$Workspace = "C:\Users\timot\Downloads\FLASHPOINT"
$Python    = "C:\Users\timot\AppData\Local\Programs\Python\Python312\python.exe"
$Script    = "$Workspace\tools\hiring_signal_radar.py"
$LogFile   = "$Workspace\jobagent\state\hiring_radar.log"

if (-not (Test-Path $Python)) {
    $Python = (Get-Command python -ErrorAction SilentlyContinue).Source
    if (-not $Python) {
        Write-Error "Python executable not found."
        exit 1
    }
}

Write-Host "[*] Registering $TaskName (Python: $Python)..." -ForegroundColor Cyan

# Stop any stale broken daemon processes before updating task
Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -like "*hiring_signal_radar.py*--daemon*" } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }

Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue

# IMPORTANT: Pass valid Python arguments ONLY — never put shell redirection (`>>`) in -Argument!
$Action = New-ScheduledTaskAction `
    -Execute $Python `
    -Argument "-u `"$Script`" --daemon --interval 900 --days 7 --log-file `"$LogFile`"" `
    -WorkingDirectory $Workspace

$TriggerLogon = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME

$Settings = New-ScheduledTaskSettingsSet `
    -ExecutionTimeLimit (New-TimeSpan -Hours 0) `
    -RestartCount 5 `
    -RestartInterval (New-TimeSpan -Minutes 2) `
    -MultipleInstances IgnoreNew `
    -StartWhenAvailable `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries

$Principal = New-ScheduledTaskPrincipal `
    -UserId "$env:USERDOMAIN\$env:USERNAME" `
    -LogonType Interactive `
    -RunLevel Limited

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $Action `
    -Trigger $TriggerLogon `
    -Settings $Settings `
    -Principal $Principal `
    -Description "FLASHPOINT Hiring Signal Radar — persistent multi-inbox watcher (15-min interval)." `
    -Force | Out-Null

Start-ScheduledTask -TaskName $TaskName
Start-Sleep -Seconds 3

$Info = Get-ScheduledTask -TaskName $TaskName | Get-ScheduledTaskInfo
$Proc = Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -like "*hiring_signal_radar.py*" }

Write-Host "[✓] Task '$TaskName' registered | LastResult=$($Info.LastTaskResult) | RunningPID=$($Proc.ProcessId -join ',')" -ForegroundColor Green
Write-Host "    Log file: $LogFile" -ForegroundColor Gray
