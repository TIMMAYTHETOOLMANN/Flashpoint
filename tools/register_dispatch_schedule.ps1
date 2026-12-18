# FLASHPOINT — Register IBEW Local 48 Daily 6:05 PM Dispatch Digest Task

$TaskName  = "FLASHPOINT_IBEW48_Daily_Dispatch_Digest"
$Workspace = "C:\Users\timot\Downloads\FLASHPOINT"
$Python    = "C:\Users\timot\AppData\Local\Programs\Python\Python312\python.exe"
$Script    = "$Workspace\tools\ibew48_daily_digest.py"

if (-not (Test-Path $Python)) {
    $Python = (Get-Command python -ErrorAction SilentlyContinue).Source
    if (-not $Python) { $Python = "python.exe" }
}

$action = New-ScheduledTaskAction -Execute $Python -Argument "`"$Script`"" -WorkingDirectory $Workspace
$trigger = New-ScheduledTaskTrigger -Daily -At 6:05PM
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries

Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger $Trigger -Settings $settings -Force | Out-Null
Write-Host "Scheduled task $TaskName registered for 6:05 PM daily (Python: $Python)." -ForegroundColor Green
