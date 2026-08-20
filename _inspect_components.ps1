$ErrorActionPreference = 'SilentlyContinue'

Write-Host "=== ajaas (relocated to FLASHPOINT/Repo Portfolio References) ==="
$ajaasPath = 'C:\Users\timot\OneDrive\Documents\FLASHPOINT\Repo Portfolio References\ajaas'
if (Test-Path $ajaasPath) {
    Get-ChildItem -Path $ajaasPath -Recurse -File -Force | Sort-Object FullName | ForEach-Object {
        "{0,10}  {1}" -f $_.Length, $_.FullName.Replace($ajaasPath, 'ajaas')
    }
} else { Write-Host "NOT FOUND" }

Write-Host ""
Write-Host "=== jobagent/submit (Rust CDP engine - relocated) ==="
$jobagentPath = 'C:\Users\timot\OneDrive\Documents\FLASHPOINT\Repo Portfolio References\jobagent'
if (Test-Path $jobagentPath) {
    Get-ChildItem -Path $jobagentPath -Recurse -File -Force | Sort-Object FullName | ForEach-Object {
        "{0,10}  {1}" -f $_.Length, $_.FullName.Replace($jobagentPath, 'jobagent')
    }
} else { Write-Host "NOT FOUND" }

Write-Host ""
Write-Host "=== Scout (tailoring dashboard - relocated) ==="
$scoutPath = 'C:\Users\timot\OneDrive\Documents\FLASHPOINT\Repo Portfolio References\Scout'
if (Test-Path $scoutPath) {
    Get-ChildItem -Path $scoutPath -File -Force | Sort-Object Name | ForEach-Object {
        "{0,-6} {1}" -f $_.Mode, $_.Name
    }
    Write-Host "  (src tree:)"
    Get-ChildItem -Path "$scoutPath\src" -Recurse -File -Force | Sort-Object FullName | ForEach-Object {
        "{0,8}  {1}" -f $_.Length, $_.FullName.Replace($scoutPath, 'Scout')
    }
} else { Write-Host "NOT FOUND" }

Write-Host ""
Write-Host "=== AI-JOB-AGENT (original Rust repo clone) ==="
$aiJobPath = 'C:\Users\timot\OneDrive\Documents\FLASHPOINT\Repo Portfolio References\AI-JOB-AGENT-https-github.com-TIMMAYTHETOOLMANN-AI-JOB-AGENT.git'
if (Test-Path $aiJobPath) {
    Get-ChildItem -Path $aiJobPath -File -Force | Sort-Object Name | ForEach-Object {
        "{0,-6} {1,10}  {2}" -f $_.Mode, $_.Length, $_.Name
    }
    Write-Host "  (src tree:)"
    if (Test-Path "$aiJobPath\src") {
        Get-ChildItem -Path "$aiJobPath\src" -Recurse -File -Force | Sort-Object FullName | ForEach-Object {
            "{0,8}  {1}" -f $_.Length, $_.FullName.Replace($aiJobPath, 'AI-JOB-AGENT')
        }
    }
} else { Write-Host "NOT FOUND" }
