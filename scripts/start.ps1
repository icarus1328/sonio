<# Start the platform and keep it running until Ctrl+C. -Dev runs the frontend with live reload. #>
param([switch]$Dev)
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
$python = "$root\backend\.venv\Scripts\python.exe"
if (-not (Test-Path "$root\.env") -or -not (Test-Path $python)) { throw 'Run scripts\setup.ps1 first.' }

if (Test-Path "$root\database\pgdata\PG_VERSION") { & "$PSScriptRoot\db.ps1" start }
$port = 8400
if ([IO.File]::ReadAllText("$root\.env") -match '(?m)^AEP_API_PORT=(\d+)') { $port = $Matches[1] }
Push-Location "$root\backend"
try { & $python -m alembic upgrade head; if ($LASTEXITCODE -ne 0) { throw 'The database could not be updated.' } } finally { Pop-Location }
$env:NEXT_PUBLIC_AEP_API = "http://127.0.0.1:$port/api"
$env:NEXT_TELEMETRY_DISABLED = '1'

$started = @()
try {
    $backend = Start-Process $python -ArgumentList '-m', 'aep' -WorkingDirectory "$root\backend" -NoNewWindow -PassThru
    $started += $backend
    $ready = $false
    # The first start after an update can take minutes, because existing projects get new permissions.
    foreach ($i in 1..600) {
        if ($i -eq 20) { Write-Host 'Still starting. After an update this can take a few minutes.' }
        if ($backend.HasExited) { throw 'The backend stopped. Its message is above; see also docs/TROUBLESHOOTING.md.' }
        try { $null = Invoke-RestMethod "http://127.0.0.1:$port/api/health" -TimeoutSec 5; $ready = $true; break } catch { Start-Sleep 1 }
    }
    if (-not $ready) { throw 'The backend did not respond within ten minutes.' }

    $mode = 'start'
    if ($Dev) { $mode = 'dev' } else {
        # Next.js writes its own marker before the build is complete, so a failed build would look finished.
        $marker = "$root\frontend\.next\aep-built"
        $built = Get-Item $marker -ErrorAction SilentlyContinue
        $sources = 'app', 'components', 'lib', 'next.config.ts', 'package-lock.json' | ForEach-Object { Join-Path "$root\frontend" $_ }
        $newest = Get-ChildItem $sources -Recurse -File | Sort-Object LastWriteTime -Descending | Select-Object -First 1
        if (-not $built -or $built.LastWriteTime -lt $newest.LastWriteTime) {
            Write-Host 'The interface changed since it was built. Building it again.'
            Push-Location "$root\frontend"
            try { npm run build; if ($LASTEXITCODE -ne 0) { throw 'The build failed. If packages are missing, run scripts\setup.ps1.' } } finally { Pop-Location }
            Set-Content $marker (Get-Date -Format o)
        }
    }
    $frontend = Start-Process 'npm.cmd' -ArgumentList 'run', $mode -WorkingDirectory "$root\frontend" -NoNewWindow -PassThru
    $started += $frontend
    Write-Host "`nOpen http://127.0.0.1:3400  (Ctrl+C stops the platform; the database keeps running, stop it with scripts\db.ps1 stop)" -ForegroundColor Green
    while (-not $backend.HasExited -and -not $frontend.HasExited) { Start-Sleep 1 }
    throw 'One of the programs stopped. Its message is above.'
} finally {
    # Work in progress is saved after every step and resumes at the next start.
    foreach ($p in $started) { if (-not $p.HasExited) { taskkill /T /F /PID $p.Id | Out-Null } }
}
