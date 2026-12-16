<# Run the checks. -Live also runs the tests that need a local model; -E2E the browser tests (Microsoft Edge). #>
param([switch]$Live, [switch]$E2E)
$root = Split-Path $PSScriptRoot -Parent
$python = "$root\backend\.venv\Scripts\python.exe"
$failed = @()
function Check($name, $folder, [scriptblock]$command) {
    Write-Host "`n$name" -ForegroundColor Cyan
    Push-Location "$root\$folder"
    try { & $command } finally { Pop-Location }
    if ($LASTEXITCODE -ne 0) { $script:failed += $name }
}
Check 'Backend lint' backend { & $python -m ruff check . }
Check 'Backend types' backend { & $python -m mypy src }
Check 'Backend tests' backend {
    if ($Live) { & $python -m pytest -q } else { & $python -m pytest -q -m 'not live_model' }
}
Check 'Frontend types' frontend { npm run typecheck }
Check 'Frontend tests' frontend { npm test }
if ($E2E) { Check 'Browser tests' frontend { npm run e2e } }
if ($failed) { Write-Host "`nFailed: $($failed -join ', ')" -ForegroundColor Red; exit 1 }
Write-Host "`nAll checks passed." -ForegroundColor Green
