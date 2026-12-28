# Build with Windows PowerShell or PowerShell 7, .NET Framework 4.8 and the Microsoft WebView2 SDK.
param([Parameter(Mandatory=$true)][string]$OutputDirectory, [string]$SdkArchive, [string]$DriverArchive)
$ErrorActionPreference = 'Stop'
$version = '1.0.3650.58'
$sha = '911A472128C82AC8BAA0C486C23342CC9DD6E7DC50D754E676726642CA065C60'
$outDir = (New-Item -ItemType Directory -Path $OutputDirectory).FullName
$tmp = New-Item -ItemType Directory -Path (Join-Path ([IO.Path]::GetTempPath()) ([guid]::NewGuid().ToString()))
$archive = Join-Path $tmp.FullName 'sdk.zip'
if ($SdkArchive) {
    Copy-Item -LiteralPath $SdkArchive -Destination $archive
} else {
    Invoke-WebRequest -UseBasicParsing -Uri "https://api.nuget.org/v3-flatcontainer/microsoft.web.webview2/$version/microsoft.web.webview2.$version.nupkg" -OutFile $archive
}
if ((Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash -ne $sha) { throw 'Unexpected SDK package' }
Expand-Archive -LiteralPath $archive -DestinationPath $tmp.FullName
foreach ($file in @('lib/net462/Microsoft.Web.WebView2.Core.dll','lib/net462/Microsoft.Web.WebView2.WinForms.dll',
    'runtimes/win-x64/native/WebView2Loader.dll','LICENSE.txt','NOTICE.txt')) {
    Copy-Item -LiteralPath (Join-Path $tmp.FullName $file) -Destination $outDir
}
# The Windows Playwright wheel contains the Node runtime and playwright-core driver,
# including their redistribution notices. No Python installation is required on the client.
$driver = Join-Path $tmp.FullName 'driver.zip'
if ($DriverArchive) {
    Copy-Item -LiteralPath $DriverArchive -Destination $driver
} else {
    $url = 'https://files.pythonhosted.org/packages/51/9b/f071a3f3250017941a9d0ae27b8fe4deb141ce37b6b9fa176ff5bf8f34df/playwright-1.65.2-py3-none-win_amd64.whl'
    Invoke-WebRequest -UseBasicParsing -Uri $url -OutFile $driver
}
if ((Get-FileHash -LiteralPath $driver -Algorithm SHA256).Hash -ne 'D0AEC9E1C97B6F497F3D9F2AD6E1B7F299968E61239D71F100298B0690F3C776') {
    throw 'Unexpected Playwright driver package'
}
$pw = Join-Path $tmp.FullName 'pw'
Expand-Archive -LiteralPath $driver -DestinationPath $pw
Copy-Item -LiteralPath (Join-Path $pw 'playwright/driver') -Destination $outDir -Recurse
foreach ($file in @('kye-edge.cjs', 'read-order.js', 'README.md')) {
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot $file) -Destination $outDir
}
$compiler = Join-Path $env:WINDIR 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
& $compiler /nologo /target:winexe /platform:x64 /codepage:65001 /optimize+ "/out:$outDir\WmsShipment.exe" `
    /reference:System.Windows.Forms.dll,System.Drawing.dll,System.Web.Extensions.dll,System.Net.Http.dll `
    "/reference:$outDir\Microsoft.Web.WebView2.Core.dll" "/reference:$outDir\Microsoft.Web.WebView2.WinForms.dll" `
    "/resource:$PSScriptRoot\hll-export.js,hll-export.js" "$PSScriptRoot\HllSync.cs" `
    "/resource:$PSScriptRoot\read-order.js,read-order.js" "$PSScriptRoot\ShipmentBrowser.cs" "$PSScriptRoot\EdgeOrderPicker.cs"
if ($LASTEXITCODE -ne 0) { throw 'WmsShipment compilation failed' }
