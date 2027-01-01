# Run from the unpacked bundle in an interactive Windows session.
[CmdletBinding()]
param([switch]$CheckOnly)
$ErrorActionPreference = 'Stop'
$edge = @([Environment]::GetEnvironmentVariable('ProgramFiles(x86)'), $env:ProgramFiles) |
    Where-Object { $_ } | ForEach-Object { Join-Path $_ 'Microsoft\Edge\Application\msedge.exe' } |
    Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } | Select-Object -First 1
if (!$edge) { throw 'Microsoft Edge was not found.' }

$manifest = Get-Content -LiteralPath (Join-Path $PSScriptRoot 'manifest.json') -Raw -Encoding UTF8 | ConvertFrom-Json
$major = (Get-Item -LiteralPath $edge).VersionInfo.ProductMajorPart
if ($major -lt [int]$manifest.minimum_chrome_version) { throw 'Update Edge on the relay computer.' }
foreach ($name in @('worker.js','orders.js','portal.js','open-excel.js','wms.js')) {
    if (!(Test-Path -LiteralPath (Join-Path $PSScriptRoot $name) -PathType Leaf)) {
        throw "Incomplete extension bundle: $name"
    }
}
if ($PSScriptRoot.Contains(',')) { throw 'Move the bundle to a folder without commas.' }
$profile = Join-Path $env:LOCALAPPDATA 'WMS-HLL\Edge-Relay'
$url = 'http://127.0.0.1:8080/sales/shipments/hll'
$arguments = @(
    "--user-data-dir=""$profile""", '--no-first-run', '--no-default-browser-check', '--disable-sync',
    '--no-proxy-server',
    "--disable-extensions-except=""$PSScriptRoot""", "--load-extension=""$PSScriptRoot""", $url
)
if ($CheckOnly) {
    Write-Output "Edge $major / relay $($manifest.version) / files verified / no launch"
    return
}
# Use a short shortcut to this script. Do not store the expanded command in a .lnk.
$running = Get-CimInstance Win32_Process -Filter "Name='msedge.exe'" |
    Where-Object { $_.CommandLine -and $_.CommandLine.Contains($profile) -and $_.CommandLine -notmatch '--type=' }
if ($running) {
    Write-Output 'Dedicated Edge is already open. Check its WMS tab before starting another session.'
    return
}
Start-Process -FilePath $edge -ArgumentList $arguments -WindowStyle Normal
