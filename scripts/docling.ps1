<# Install the document reader (docling) for attachments in Blueprint. About 2 GB. Safe to re-run. #>
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
$folder = "$root\tools\docling"
$python = "$folder\Scripts\python.exe"
function Invoke-Checked([string]$what, [scriptblock]$command) {
    & $command
    if ($LASTEXITCODE -ne 0) { throw "$what failed with exit code $LASTEXITCODE." }
}
if (-not (Test-Path $python)) { Invoke-Checked 'Creating the environment' { python -m venv $folder } }
Write-Host 'Installing docling. This can take several minutes.'
Invoke-Checked 'Installing docling' { & $python -m pip install --disable-pip-version-check -q --only-binary ':all:' -r "$PSScriptRoot\docling-requirements.txt" }
Write-Host 'Downloading its models from Hugging Face and ModelScope.'
$env:PYTHONUTF8 = '1'
foreach ($try in 1..3) {
    & $python "$PSScriptRoot\docling_models.py" "$folder\models"
    if ($LASTEXITCODE -eq 0) { break }
    if ($try -eq 3) { throw 'Downloading the models failed three times. Check the connection and run this again.' }
    Write-Host 'The download was interrupted. Trying again.'
}
Set-Content "$folder\models\ready" (Get-Date -Format o)  # the platform looks for this file
Write-Host 'The document reader is ready.'
