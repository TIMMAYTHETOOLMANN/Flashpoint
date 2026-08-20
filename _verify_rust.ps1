$exe = 'C:\Users\timot\OneDrive\Documents\FLASHPOINT\Repo Portfolio References\jobagent\submit\target\release\submit.exe'
if (-not (Test-Path $exe)) {
    Write-Host "BINARY NOT FOUND at expected path"
    exit 1
}
$fileInfo = Get-Item $exe
Write-Host "Binary: $($fileInfo.FullName)"
Write-Host "Size: $($fileInfo.Length) bytes ($([math]::Round($fileInfo.Length / 1MB, 2)) MB)"
Write-Host "Built: $($fileInfo.LastWriteTime)"
Write-Host "Architecture: $($fileInfo.VersionInfo.FileVersion)"
Write-Host ""
Write-Host "=== EXECUTING: submit.exe --help ==="
& $exe --help
Write-Host ""
Write-Host "Exit code: $LASTEXITCODE"

Write-Host ""
Write-Host "=== CHECKING IF AI-JOB-AGENT ALSO COMPILED ==="
$aiJobExe = 'C:\Users\timot\OneDrive\Documents\FLASHPOINT\Repo Portfolio References\AI-JOB-AGENT-https-github.com-TIMMAYTHETOOLMANN-AI-JOB-AGENT.git\target\release\ai-job-agent.exe'
if (Test-Path $aiJobExe) {
    Write-Host "AI-JOB-AGENT binary EXISTS at: $aiJobExe"
    Get-Item $aiJobExe | ForEach-Object { "Size: $($_.Length) bytes  Built: $($_.LastWriteTime)" }
} else {
    Write-Host "AI-JOB-AGENT release binary not found at expected path"
    $altPaths = @(
        'C:\Users\timot\OneDrive\Documents\FLASHPOINT\Repo Portfolio References\AI-JOB-AGENT-https-github.com-TIMMAYTHETOOLMANN-AI-JOB-AGENT.git\target\debug\ai-job-agent.exe',
        'C:\Users\timot\OneDrive\Documents\FLASHPOINT\Repo Portfolio References\AI-JOB-AGENT-https-github.com-TIMMAYTHETOOLMANN-AI-JOB-AGENT.git\target\release\job_agent.exe'
    )
    foreach ($p in $altPaths) {
        if (Test-Path $p) { Write-Host "Found alt binary: $p"; break }
    }
    Write-Host "Checking target/ subdirs of AI-JOB-AGENT..."
    $targetDir = 'C:\Users\timot\OneDrive\Documents\FLASHPOINT\Repo Portfolio References\AI-JOB-AGENT-https-github.com-TIMMAYTHETOOLMANN-AI-JOB-AGENT.git\target'
    if (Test-Path $targetDir) {
        Get-ChildItem $targetDir -Force | ForEach-Object { Write-Host "  $($_.Mode) $($_.Name)" }
        Get-ChildItem -Path $targetDir -Recurse -Filter '*.exe' -ErrorAction SilentlyContinue | Select-Object -First 5 | ForEach-Object { Write-Host "  EXE: $($_.FullName) [$($_.Length) bytes]" }
    }
}
