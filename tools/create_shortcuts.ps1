$WshShell = New-Object -ComObject WScript.Shell

$Desktop = [System.IO.Path]::Combine($env:USERPROFILE, "Desktop")
$Workspace = "C:\Users\timot\Downloads\FLASHPOINT"

# 1. Launcher Shortcut
$LnkStart = [System.IO.Path]::Combine($Desktop, "FLASHPOINT Career OS.lnk")
$Shortcut = $WshShell.CreateShortcut($LnkStart)
$Shortcut.TargetPath = "powershell.exe"
$Shortcut.Arguments = "-ExecutionPolicy Bypass -WindowStyle Hidden -File `"$Workspace\launch_flashpoint.ps1`""
$Shortcut.WorkingDirectory = $Workspace
$Shortcut.Description = "FLASHPOINT v4.0 Autonomous Career OS & Control Room"
$Shortcut.IconLocation = "$env:SystemRoot\System32\shell32.dll,220"
$Shortcut.Save()
Write-Host "Created: $LnkStart" -ForegroundColor Green

# 2. Shutdown Shortcut
$LnkStop = [System.IO.Path]::Combine($Desktop, "FLASHPOINT Shutdown.lnk")
$ShortcutStop = $WshShell.CreateShortcut($LnkStop)
$ShortcutStop.TargetPath = "powershell.exe"
$ShortcutStop.Arguments = "-ExecutionPolicy Bypass -WindowStyle Hidden -File `"$Workspace\stop_flashpoint.ps1`""
$ShortcutStop.WorkingDirectory = $Workspace
$ShortcutStop.Description = "Gracefully stop all FLASHPOINT backend services"
$ShortcutStop.IconLocation = "$env:SystemRoot\System32\shell32.dll,27"
$ShortcutStop.Save()
Write-Host "Created: $LnkStop" -ForegroundColor Green
