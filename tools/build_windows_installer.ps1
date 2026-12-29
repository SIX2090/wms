param(
    [Parameter(Mandatory = $true)]
    [string]$PackageDir,
    [string]$OutputDir = '',
    [string]$Version = '',
    [string]$IssPath = '',
    [switch]$VerifySilentInstall
)

$ErrorActionPreference = 'Stop'

if (-not $IssPath) {
    $IssPath = Join-Path $PSScriptRoot 'wms_installer.iss'
}

$pkg = (Resolve-Path -LiteralPath $PackageDir).Path
if (-not (Test-Path -LiteralPath (Join-Path $pkg 'python\python.exe'))) {
    throw "PackageDir is missing python\python.exe: $pkg"
}
if (-not (Test-Path -LiteralPath (Join-Path $pkg 'WMS.exe'))) {
    throw "PackageDir is missing WMS.exe: $pkg"
}
if (-not (Test-Path -LiteralPath (Join-Path $pkg 'wms-release.json'))) {
    throw "PackageDir is missing wms-release.json: $pkg"
}
if (Test-Path -LiteralPath (Join-Path $pkg 'app\instance\inventory.db')) {
    throw "Refusing to build installer from a package containing inventory.db: $pkg"
}

if (-not $Version) {
    $verFile = Join-Path $pkg 'app\version.py'
    if (Test-Path -LiteralPath $verFile) {
        $match = Select-String -LiteralPath $verFile -Pattern "__version__\s*=\s*['""]([^'""]+)['""]"
        if ($match) {
            $Version = $match.Matches[0].Groups[1].Value
        }
    }
}
if (-not $Version -or $Version -notmatch '^20\d{2}\.\d{2}\.\d+$') {
    throw "Invalid or missing Version: $Version"
}

if (-not $OutputDir) {
    $OutputDir = Split-Path -Parent $pkg
}
if (-not (Test-Path -LiteralPath $OutputDir)) {
    New-Item -ItemType Directory -Force -Path $OutputDir | Out-Null
}
$out = (Resolve-Path -LiteralPath $OutputDir).Path

function Find-Iscc {
    $cmd = Get-Command iscc.exe -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    $candidates = @(
        (Join-Path ${env:ProgramFiles(x86)} 'Inno Setup 6\ISCC.exe'),
        (Join-Path $env:ProgramFiles 'Inno Setup 6\ISCC.exe'),
        (Join-Path $env:LOCALAPPDATA 'Programs\Inno Setup 6\ISCC.exe')
    )
    foreach ($c in $candidates) {
        if ($c -and (Test-Path -LiteralPath $c)) {
            return $c
        }
    }
    return $null
}

$iscc = Find-Iscc
if (-not $iscc) {
    throw 'Inno Setup 6 (ISCC.exe) was not found. Install Inno Setup 6 or build via GitHub Actions windows-2022.'
}

$issResolved = (Resolve-Path -LiteralPath $IssPath).Path
$tempIssDir = Join-Path ([System.IO.Path]::GetTempPath()) ("wms-iss-" + [System.Guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Force -Path $tempIssDir | Out-Null
$bomIss = Join-Path $tempIssDir 'wms_installer_bom.iss'

try {
    # Inno Setup 6 requires UTF-8 BOM to decode Simplified Chinese strings reliably.
    $issText = [System.IO.File]::ReadAllText($issResolved, [System.Text.Encoding]::UTF8)
    [System.IO.File]::WriteAllText($bomIss, $issText, (New-Object System.Text.UTF8Encoding($true)))

    Write-Host "Building one-click installer with $iscc ..."
    & $iscc "/DAppVersion=$Version" "/DSourceDir=$pkg" "/DOutputDir=$out" $bomIss
    if ($LASTEXITCODE -ne 0) {
        throw "ISCC.exe failed with exit code $LASTEXITCODE"
    }

    $installerName = "WMS-Setup-$Version-windows-x64.exe"
    $installerPath = Join-Path $out $installerName
    if (-not (Test-Path -LiteralPath $installerPath)) {
        throw "Expected installer was not produced: $installerPath"
    }

    $hash = (Get-FileHash -LiteralPath $installerPath -Algorithm SHA256).Hash.ToLowerInvariant()
    $shaPath = "$installerPath.sha256"
    [System.IO.File]::WriteAllText($shaPath, "$hash  $installerName`n", [System.Text.Encoding]::ASCII)
    Write-Host "[OK] Installer built: $installerPath (sha256: $hash)"

    if ($VerifySilentInstall) {
        $verifyDir = Join-Path ([System.IO.Path]::GetTempPath()) ("wms-install-verify-" + [System.Guid]::NewGuid().ToString('N'))
        try {
            Write-Host "Running silent-install smoke check into $verifyDir ..."
            $proc = Start-Process -FilePath $installerPath -ArgumentList @(
                '/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', '/CURRENTUSER', "/DIR=$verifyDir"
            ) -PassThru -Wait
            if ($proc.ExitCode -ne 0) {
                throw "Silent install failed with exit code $($proc.ExitCode)"
            }
            $requiredFiles = @('WMS.exe', 'python\python.exe', 'app\app.py', 'wms-release.json')
            if (Test-Path -LiteralPath (Join-Path $pkg 'shipment')) {
                $requiredFiles += @('shipment\WmsShipment.exe', 'shipment\driver\node.exe',
                    'shipment\driver\package\index.js', 'shipment\WebView2Loader.dll',
                    'shipment\Microsoft.Web.WebView2.Core.dll', 'shipment\Microsoft.Web.WebView2.WinForms.dll',
                    'shipment\kye-edge.cjs', 'shipment\read-order.js')
            }
            foreach ($req in $requiredFiles) {
                if (-not (Test-Path -LiteralPath (Join-Path $verifyDir $req))) {
                    throw "Silent install missing expected file: $req"
                }
            }
            if (Test-Path -LiteralPath (Join-Path $verifyDir 'app\instance\inventory.db')) {
                throw 'Silent install unexpectedly created inventory.db'
            }
            & (Join-Path $verifyDir 'python\python.exe') (Join-Path $verifyDir 'tools\manage_release_manifest.py') verify --root $verifyDir
            if ($LASTEXITCODE -ne 0) {
                throw 'Installed copy failed wms-release.json manifest verification'
            }
            Write-Host '[OK] Silent-install smoke check passed.'
        } finally {
            $unins = Join-Path $verifyDir 'unins000.exe'
            if (Test-Path -LiteralPath $unins) {
                Start-Process -FilePath $unins -ArgumentList @('/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART') -Wait -ErrorAction SilentlyContinue
            }
            if (Test-Path -LiteralPath $verifyDir) {
                Remove-Item -LiteralPath $verifyDir -Recurse -Force -ErrorAction SilentlyContinue
            }
        }
    }
} finally {
    if (Test-Path -LiteralPath $tempIssDir) {
        Remove-Item -LiteralPath $tempIssDir -Recurse -Force -ErrorAction SilentlyContinue
    }
}
