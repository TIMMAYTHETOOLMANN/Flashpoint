# FLASHPOINT Career OS — Master Autonomous Launcher v4.2 (PowerShell)
# Account health check, Watchlist status w/ days-since-contact, Bounce alert summary,
# Pending Drafts check, Hiring Signal Radar daemon check, and Routine Recon Sweep.
$ErrorActionPreference = "SilentlyContinue"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$Workspace = "C:\Users\timot\Downloads\FLASHPOINT"
Set-Location $Workspace

Write-Host ""
Write-Host "==================================================================" -ForegroundColor Cyan
Write-Host "         FLASHPOINT Career OS v4.2  — SYSTEM BOOT" -ForegroundColor Cyan
Write-Host "==================================================================" -ForegroundColor Cyan
Write-Host ""

# 0. Resolve Python & Node executables
$Python = "C:\Users\timot\AppData\Local\Programs\Python\Python312\python.exe"
if (-not (Test-Path $Python)) {
    $Python = (Get-Command python -ErrorAction SilentlyContinue).Source
    if (-not $Python) { $Python = "python" }
}
$Node = "C:\Program Files\nodejs\node.exe"
if (-not (Test-Path $Node)) {
    $Node = (Get-Command node -ErrorAction SilentlyContinue).Source
    if (-not $Node) { $Node = "node" }
}

# 1. Account Health Self-Test (all 3 monitored inboxes)
Write-Host "[1/6] Checking IMAP Account Health (3 mailboxes)..." -ForegroundColor Cyan
& $Python "$Workspace\tools\account_health_monitor.py"
Write-Host ""

# 2. Chrome CDP Keeper (port 9222)
$keeperProc = Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object { $_.CommandLine -like "*chrome_keeper.py*" }
if (-not $keeperProc) {
    Write-Host "[2/6] Launching Chrome Keeper on CDP port 9222..." -ForegroundColor Cyan
    Start-Process -FilePath $Python -ArgumentList "-u `"$Workspace\tools\chrome_keeper.py`" --port 9222 --interval 5" -WorkingDirectory $Workspace -WindowStyle Hidden
    Start-Sleep -Milliseconds 1500
    Write-Host "      Chrome Keeper started." -ForegroundColor Green
} else {
    Write-Host "[2/6] Chrome CDP Keeper active on port 9222. [OK]" -ForegroundColor Green
}

# 3. GUI Control Room Server (port 5178)
try {
    Invoke-RestMethod -Uri "http://127.0.0.1:5178/api/heartbeat" -TimeoutSec 1 | Out-Null
    $guiRunning = $true
} catch {
    $guiRunning = $false
}
if (-not $guiRunning) {
    Write-Host "[3/6] Launching Control Room GUI Server on port 5178..." -ForegroundColor Cyan
    Start-Process -FilePath $Node -ArgumentList "`"$Workspace\jobagent\autonomy\gui.mjs`"" -WorkingDirectory $Workspace -WindowStyle Hidden
    Start-Sleep -Milliseconds 1500
} else {
    Write-Host "[3/6] Control Room GUI Server active on port 5178. [OK]" -ForegroundColor Green
}

# 4. Hiring Signal Radar Daemon & Scheduled Tasks
$radarProc = Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object { $_.CommandLine -like "*hiring_signal_radar.py*--daemon*" }
if (-not $radarProc) {
    Write-Host "[4/6] Starting Inbound Hiring Signal Radar Daemon..." -ForegroundColor Cyan
    $radarLog = "$Workspace\jobagent\state\hiring_radar.log"
    Start-Process -FilePath $Python -ArgumentList "-u `"$Workspace\tools\hiring_signal_radar.py`" --daemon --interval 900 --days 7 --log-file `"$radarLog`"" -WorkingDirectory $Workspace -WindowStyle Hidden
    Start-Sleep -Milliseconds 800
    Write-Host "      Radar daemon started (log: $radarLog)." -ForegroundColor Green
} else {
    Write-Host "[4/6] Hiring Signal Radar Daemon running (PID $($radarProc.ProcessId -join ',')). [OK]" -ForegroundColor Green
}

$radarTask = Get-ScheduledTask -TaskName "FLASHPOINT_HiringSignalRadar" -ErrorAction SilentlyContinue
if (-not $radarTask) {
    Write-Host "      [!] Scheduled task missing — registering FLASHPOINT_HiringSignalRadar..." -ForegroundColor Yellow
    & powershell -NoProfile -File "$Workspace\tools\register_hiring_radar_schedule.ps1"
}
$digestTask = Get-ScheduledTask -TaskName "FLASHPOINT_IBEW48_Daily_Dispatch_Digest" -ErrorAction SilentlyContinue
if ($digestTask) {
    $di = $digestTask | Get-ScheduledTaskInfo
    Write-Host "      IBEW48 Daily Digest scheduled: NextRun=$($di.NextRunTime)" -ForegroundColor Gray
}

# 5. Priority Watchlist, Days Since Contact, Bounces & Pending Drafts
Write-Host ""
Write-Host "[5/6] Priority Watchlist & Outreach Telemetry:" -ForegroundColor Cyan
Write-Host "      ------------------------------------------------------------------"
$statusPy = @"
import sqlite3, json
from datetime import datetime, timezone
conn = sqlite3.connect(r'$Workspace\jobagent\state\flashpoint.db', timeout=10.0)
conn.row_factory = sqlite3.Row
now = datetime.now(timezone.utc)
rows = conn.execute('''
    SELECT id, organization, priority_level, last_contact_at, response_detected_at, outreach_id
    FROM priority_watchlist
    WHERE status='ACTIVE_SURVEILLANCE'
    ORDER BY priority_level ASC, organization ASC
''').fetchall()
bounced_jids = {r['job_id']: r['recipient_email'] for r in conn.execute("SELECT job_id, recipient_email FROM outreach WHERE status='bounced'").fetchall()}

for r in rows:
    lc = r['last_contact_at']
    days_txt = 'N/A'
    if lc:
        try:
            dt = datetime.fromisoformat(lc.replace('Z', '+00:00'))
            if not dt.tzinfo: dt = dt.replace(tzinfo=timezone.utc)
            d = max(0, (now - dt).days)
            days_txt = f'{d}d ago'
        except Exception:
            days_txt = lc[:10]
    flags = []
    if r['response_detected_at']:
        flags.append('REPLY DETECTED')
    if r['outreach_id'] in bounced_jids:
        flags.append('BOUNCED -> USE ATS PORTAL')
    flag_str = ' [' + ' | '.join(flags) + ']' if flags else ''
    tier = 'CRIT' if 'CRITICAL' in (r['priority_level'] or '') else 'HIGH'
    print(f"  [{tier}] {r['organization'][:40]:<40} | Contact: {days_txt:<7}{flag_str}")

drafts = conn.execute("SELECT id, organization, recipient_email FROM response_drafts WHERE status='pending' ORDER BY created_at DESC").fetchall()
if drafts:
    print("\n  [PENDING RESPONSE DRAFTS] (review with: python tools\\draft_response.py --show <id>)")
    for d in drafts:
        print(f"    -> {d['id']} | {d['organization']} ({d['recipient_email']})")
conn.close()
"@
& $Python -c $statusPy
Write-Host "      ------------------------------------------------------------------"
Write-Host ""

# 6. Routine Recon Sweep (no redundant health check since Step 1 just ran it)
Write-Host "[6/6] Executing Routine Recon & Trade Portal Sweep..." -ForegroundColor Cyan
& $Python "$Workspace\tools\routine_recon_radar.py" --no-health

Write-Host ""
& $Python "tools\notify_toast.py" "FLASHPOINT Career OS v4.2 Online" "Control Room: http://127.0.0.1:5178 | CDP 9222 Armed" "asterisk"
Start-Process "http://127.0.0.1:5178"
Write-Host "==================================================================" -ForegroundColor Green
Write-Host "  FLASHPOINT v4.2 DEPLOYED -> http://127.0.0.1:5178" -ForegroundColor Green
Write-Host "==================================================================" -ForegroundColor Green
Start-Sleep -Milliseconds 500
