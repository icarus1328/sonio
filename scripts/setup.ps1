<# Prepare a fresh clone: checks tools, creates the database, installs dependencies, applies migrations. Safe to re-run. #>
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent

function Step($text) { Write-Host "`n$text" -ForegroundColor Cyan }
function Invoke-Checked([string]$what, [scriptblock]$command) {
    & $command
    if ($LASTEXITCODE -ne 0) { throw "$what failed with exit code $LASTEXITCODE." }
}

Step 'Checking tools'
foreach ($tool in @(
        @{ name = 'python'; hint = 'Install Python 3.12 or newer from https://www.python.org' },
        @{ name = 'node'; hint = 'Install Node.js 22 or newer from https://nodejs.org' },
        @{ name = 'npm'; hint = 'It is installed together with Node.js' },
        @{ name = 'git'; hint = 'Install Git from https://git-scm.com' })) {
    if (-not (Get-Command $tool.name -ErrorAction SilentlyContinue)) { throw "$($tool.name) was not found. $($tool.hint)." }
}
Invoke-Checked 'The Python version check (3.12 or newer is required)' {
    python -c "import sys; print('Python', sys.version.split()[0]); sys.exit(sys.version_info < (3, 12))"
}
Write-Host "Node $(node --version)"
if (-not (Get-Command ollama -ErrorAction SilentlyContinue)) {
    Write-Warning 'Ollama was not found. The platform starts without it, but agents need a local model. See docs/MODEL_SETUP.md.'
}

Step 'Database'
if ((Test-Path "$root\.env") -and -not (Test-Path "$root\database\pgdata\PG_VERSION")) {
    Write-Host 'Using the database configured in .env.'
} else {
    & "$PSScriptRoot\db.ps1" init
}

Step 'Backend'
$python = "$root\backend\.venv\Scripts\python.exe"
if (-not (Test-Path $python)) { Invoke-Checked 'Creating the virtual environment' { python -m venv "$root\backend\.venv" } }
Invoke-Checked 'Installing the backend' { & $python -m pip install --disable-pip-version-check -q -c "$root\backend\constraints.txt" -e "$root\backend[dev]" }
Push-Location "$root\backend"
try { Invoke-Checked 'Applying database migrations' { & $python -m alembic upgrade head } } finally { Pop-Location }

Step 'Document reader'
# Everything else works without it, so a failure here does not stop the setup.
try { & "$PSScriptRoot\docling.ps1" } catch { Write-Warning "$_ Attachments cannot be read until scripts\docling.ps1 succeeds." }

Step 'Unix shell for agents'
try { & "$PSScriptRoot\busybox.ps1" } catch { Write-Warning "$_ Agents have cmd and PowerShell only until scripts\busybox.ps1 succeeds." }

Step 'Frontend'
$env:NEXT_TELEMETRY_DISABLED = '1'
$port = 8400
if ([IO.File]::ReadAllText("$root\.env") -match '(?m)^AEP_API_PORT=(\d+)') { $port = $Matches[1] }
$env:NEXT_PUBLIC_AEP_API = "http://127.0.0.1:$port/api"  # becomes part of the build
Push-Location "$root\frontend"
try {
    Invoke-Checked 'Installing the frontend' { npm ci --no-audit --no-fund }
    Invoke-Checked 'Building the frontend' { npm run build }
    Set-Content '.next\aep-built' (Get-Date -Format o)  # start.ps1 compares the sources with it
} finally { Pop-Location }

Step 'Ready. Start the platform with scripts\start.ps1'
