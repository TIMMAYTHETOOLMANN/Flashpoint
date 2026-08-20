$ErrorActionPreference = 'SilentlyContinue'

$paths = @(
    'C:\Users\timot\OneDrive\Documents\Desktop\job',
    'C:\Users\timot\OneDrive\Documents\Desktop\job\ajaas',
    'C:\Users\timot\OneDrive\Documents\Desktop\job\ajaas\data',
    'C:\Users\timot\OneDrive\Documents\Desktop\job\ajaas\data\applications',
    'C:\Users\timot\OneDrive\Documents\Desktop\job\ajaas\data\variants',
    'C:\Users\timot\OneDrive\Documents\Desktop\job\Scout',
    'C:\Users\timot\OneDrive\Documents\Desktop\job\Scout\data',
    'C:\Users\timot\OneDrive\Documents\Desktop\job\jobagent',
    'C:\Users\timot\OneDrive\Documents\Desktop\job\jobagent\submit'
)

foreach ($p in $paths) {
    if (Test-Path $p) {
        Write-Host "=== EXISTS: $p ==="
        Get-ChildItem -Path $p -Force | ForEach-Object {
            "{0,-6} {1,-22} {2,10}  {3}" -f $_.Mode, $_.LastWriteTime.ToString('yyyy-MM-dd HH:mm:ss'), $_.Length, $_.Name
            if ($_.PSIsContainer) { Get-ChildItem -Path $_.FullName -Recurse -File -Force | Select-Object -First 5 | ForEach-Object { "      {0,8}  {1}" -f $_.Length, $_.Name } }
        }
    } else {
        Write-Host "=== NOT FOUND: $p ==="
    }
    Write-Host ""
}

Write-Host "=== FORGE1.0 CHECK ==="
$forgePaths = @(
    'C:\Users\timot\OneDrive\Documents\FLASHPOINT\04_PROJECTS',
    'C:\Users\timot\OneDrive\Documents\Desktop\job\AI-JOB-AGENT',
    'C:\Users\timot\OneDrive\Documents\Desktop\job\AI-JOB-AGENT\src'
)
foreach ($p in $forgePaths) {
    if (Test-Path $p) {
        Write-Host "EXISTS: $p"
        Get-ChildItem -Path $p -Force | Select-Object -First 20 | ForEach-Object { "  {0}" -f $_.Name }
    } else {
        Write-Host "NOT FOUND: $p"
    }
}
