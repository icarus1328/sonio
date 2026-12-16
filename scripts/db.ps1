<# Manage the project-local PostgreSQL cluster. Usage: db.ps1 init|start|stop|status #>
param([Parameter(Mandatory)][ValidateSet('init','start','stop','status')][string]$Action, [int]$Port = 5433)
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
$data = Join-Path $root 'database\pgdata'
$envFile = Join-Path $root '.env'

function Find-PgBin {
    if ($env:AEP_PG_BIN) { return $env:AEP_PG_BIN }
    $cmd = Get-Command pg_ctl -ErrorAction SilentlyContinue
    if ($cmd) { return Split-Path $cmd.Source -Parent }
    $found = Get-ChildItem 'C:\Program Files\PostgreSQL' -Directory -ErrorAction SilentlyContinue |
        Sort-Object { [int]($_.Name -replace '\D.*$', '') } -Descending | Select-Object -First 1
    if ($found) { return Join-Path $found.FullName 'bin' }
    throw 'PostgreSQL 15 or newer was not found. Install it from https://www.postgresql.org/download/windows/ or set AEP_PG_BIN.'
}
$bin = Find-PgBin

function Test-Running { & "$bin\pg_ctl.exe" status -D $data | Out-Null; return $LASTEXITCODE -eq 0 }
function Start-Cluster {
    if (Test-Running) { Write-Host 'Database is already running.'; return }
    # Start-Process keeps the server from inheriting our output pipe, which would hang callers that wait on it.
    $log = Join-Path $root 'database\postgres.log'
    $p = Start-Process "$bin\pg_ctl.exe" -ArgumentList "start -w -D `"$data`" -l `"$log`"" -WindowStyle Hidden -PassThru
    $null = $p.Handle
    $p.WaitForExit()
    if (-not (Test-Running)) { throw 'PostgreSQL did not start. See database\postgres.log.' }
    Write-Host 'Database started.'
}

switch ($Action) {
    'init' {
        if (-not (Test-Path (Join-Path $data 'PG_VERSION'))) {
            if (Test-Path $envFile) { throw '.env exists but the cluster does not. Move .env aside, or set AEP_DATABASE_URL to your own server and skip this step.' }
            $bytes = New-Object byte[] 24
            [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
            $password = -join ($bytes | ForEach-Object { $_.ToString('x2') })
            $null = New-Item -ItemType Directory -Force (Join-Path $root 'database')
            $pwFile = Join-Path $root 'database\init.tmp'
            [IO.File]::WriteAllText($pwFile, $password)
            try {
                & "$bin\initdb.exe" -D $data -U aep --pwfile=$pwFile -A scram-sha-256 -E UTF8 --locale=C | Out-Null
                if ($LASTEXITCODE -ne 0) { throw 'initdb failed.' }
            } finally { Remove-Item $pwFile -Force }
            Add-Content (Join-Path $data 'postgresql.conf') "`nport = $Port`nlisten_addresses = '127.0.0.1'" -Encoding ascii
            $text = [IO.File]::ReadAllText((Join-Path $root '.env.example')).Replace('CHANGE_ME', $password).Replace(':5433/', ":$Port/")
            [IO.File]::WriteAllText($envFile, $text)
        }
        Start-Cluster
        if ([IO.File]::ReadAllText($envFile) -notmatch 'AEP_DATABASE_URL=\S+://aep:([^@]+)@127\.0\.0\.1:(\d+)/') { throw 'AEP_DATABASE_URL in .env does not point at the project-local cluster.' }
        $env:PGPASSWORD = $Matches[1]; $dbPort = $Matches[2]
        try {
            foreach ($db in 'aep', 'aep_test') {
                $exists = & "$bin\psql.exe" -h 127.0.0.1 -p $dbPort -U aep -d postgres -tAc "SELECT 1 FROM pg_database WHERE datname='$db'"
                if ($exists -eq '1') { continue }
                & "$bin\createdb.exe" -h 127.0.0.1 -p $dbPort -U aep $db
                if ($LASTEXITCODE -ne 0) { throw "Could not create database $db." }
            }
        } finally { Remove-Item Env:PGPASSWORD }
        Write-Host "Databases ready on port $dbPort. Credentials are in .env."
    }
    'start' { Start-Cluster }
    'stop' { & "$bin\pg_ctl.exe" stop -m fast -D $data }
    'status' { & "$bin\pg_ctl.exe" status -D $data; exit 0 }
}
