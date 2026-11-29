# Run tests, build the one-file exe, and package a versioned release zip.
[CmdletBinding()]
param(
    [switch]$SkipTests
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$python = Join-Path $root '.python\python.exe'

if (-not (Test-Path $python)) {
    throw "Local Python not found at $python. Run: .\.python\python.exe -m pip install -r requirements-dev.txt"
}

Push-Location $root
try {
    if (-not $SkipTests) {
        & $python -m unittest discover -s tests -t .
        if ($LASTEXITCODE -ne 0) { throw "Tests failed with exit code $LASTEXITCODE" }
    }

    & (Join-Path $root 'build.ps1')

    $version = (& $python -c "import rdownloader; print(rdownloader.__version__)").Trim()
    $name = "RDownloader-$version-win64"
    $stage = Join-Path $root "release\$name"
    Remove-Item $stage -Recurse -Force -ErrorAction SilentlyContinue
    New-Item -ItemType Directory -Path $stage -Force | Out-Null

    Copy-Item (Join-Path $root 'dist\RDownloader.exe') $stage
    Copy-Item (Join-Path $root 'README.md') $stage
    Copy-Item (Join-Path $root 'CHANGELOG.md') $stage
    Copy-Item (Join-Path $root 'LICENSE') $stage

    $hash = (Get-FileHash (Join-Path $stage 'RDownloader.exe') -Algorithm SHA256).Hash
    "$hash  RDownloader.exe" | Set-Content (Join-Path $stage 'SHA256SUMS.txt') -Encoding ASCII

    $zip = Join-Path $root "release\$name.zip"
    Remove-Item $zip -Force -ErrorAction SilentlyContinue
    Compress-Archive -Path $stage -DestinationPath $zip -CompressionLevel Optimal
    Write-Host "Release: $zip"
    Write-Host "SHA-256: $hash"
}
finally {
    Pop-Location
}
