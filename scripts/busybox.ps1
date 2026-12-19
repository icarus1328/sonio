<# Install a small Unix shell (busybox for Windows, under 1 MB) that agents can use in the sandbox. Safe to re-run.

   The shell and the Unix tools of Git for Windows cannot start in a container. This one can: it is a single program
   without libraries of its own. It comes from the site of its author, and only the exact file named here is accepted. #>
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
$folder = "$root\tools\busybox"
$target = "$folder\busybox.exe"
$name = 'busybox-w64u-FRP-6354-g5f09fb446.exe'
$sha256 = '36b266923fc5765b42f5f981319f39568498fba60b53ccf26e8fc1e575e2a9a9'
if ((Test-Path $target) -and (Get-FileHash $target -Algorithm SHA256).Hash -eq $sha256) {
    Write-Host 'The Unix shell is installed already.'
    exit 0
}
New-Item -ItemType Directory -Force $folder | Out-Null
$download = "$folder\download.tmp"
Invoke-WebRequest "https://frippery.org/files/busybox/$name" -OutFile $download -UseBasicParsing
$found = (Get-FileHash $download -Algorithm SHA256).Hash
if ($found -ne $sha256) {
    Remove-Item $download
    throw "The downloaded file is not the expected one (SHA-256 $found). Nothing was installed."
}
Move-Item -Force $download $target
Write-Host 'The Unix shell is ready. Restart Sonio to offer it to agents.'
