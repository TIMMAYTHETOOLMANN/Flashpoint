$ErrorActionPreference = 'SilentlyContinue'

Write-Host "=== Searching for ajaas, Scout, jobagent across user directories ==="
$searchRoots = @(
    'C:\Users\timot\OneDrive\Documents\Desktop',
    'C:\Users\timot\OneDrive\Documents',
    'C:\Users\timot\Documents'
)

foreach ($root in $searchRoots) {
    if (Test-Path $root) {
        Write-Host "`n--- Searching: $root ---"
        
        Find-ChildItem -Path $root -Pattern 'ajaas|Scout|jobagent|AI-JOB-AGENT' -MaxDepth 3 -IsDir -ErrorAction SilentlyContinue | Select-Object -First 30 | ForEach-Object {
            Write-Host "  FOUND DIR: $($_.FullName)"
        }
        
        Get-ChildItem -Path $root -Directory -Force -ErrorAction SilentlyContinue |
            Where-Object { $_.Name -match 'ajaas|Scout|jobagent|AI-JOB-AGENT|FLASHPOINT|Rust|CDP|submit' } |
            Select-Object -First 30 |
            ForEach-Object { Write-Host "  DIR: $($_.FullName)" }

        Get-ChildItem -Path $root -Recurse -Directory -Force -Depth 2 -ErrorAction SilentlyContinue |
            Where-Object { $_.Name -match '^ajaas$|^Scout$|^jobagent$|^AI-JOB-AGENT$' } |
            Select-Object -First 30 |
            ForEach-Object { Write-Host "  NESTED DIR: $($_.FullName)" }
    }
}

Write-Host "`n=== Searching for profile.json (canonical candidate source) ==="
$profileHits = Get-ChildItem -Path 'C:\Users\timot' -Recurse -Filter 'profile.json' -Force -Depth 5 -ErrorAction SilentlyContinue |
    Where-Object { $_.DirectoryName -match 'ajaas|job|candidate' } |
    Select-Object -First 10
foreach ($hit in $profileHits) {
    Write-Host "  PROFILE: $($hit.FullName) [Size: $($hit.Length)]"
}

Write-Host "`n=== Searching for Rust Cargo.toml in job-related dirs ==="
$cargoHits = Get-ChildItem -Path 'C:\Users\timot\OneDrive\Documents' -Recurse -Filter 'Cargo.toml' -Force -Depth 4 -ErrorAction SilentlyContinue |
    Select-Object -First 10
foreach ($hit in $cargoHits) {
    Write-Host "  CARGO: $($hit.FullName)"
}

Write-Host "`n=== Searching for db.json (application tracker) ==="
$dbHits = Get-ChildItem -Path 'C:\Users\timot' -Recurse -Filter 'db.json' -Force -Depth 5 -ErrorAction SilentlyContinue |
    Where-Object { $_.DirectoryName -match 'Scout|job' } |
    Select-Object -First 10
foreach ($hit in $dbHits) {
    Write-Host "  DB: $($hit.FullName) [Size: $($hit.Length)]"
}
