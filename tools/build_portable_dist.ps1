param(
    [string]$RootDir = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path,
    [string]$DistDir = '',
    [switch]$PauseExternalOperations,
    [switch]$IncludeShipmentWorkbench
)

$ErrorActionPreference = 'Stop'

if (-not $DistDir) {
    $DistDir = Join-Path $RootDir 'dist\WMS'
}

$root = (Resolve-Path $RootDir).Path
$dist = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($DistDir)
$appSrc = Join-Path $root 'app'
$wheelhouse = Join-Path $root 'wheelhouse'
$pythonInstaller = Join-Path $root 'runtime\python-3.11.9-amd64.exe'
$pythonEmbedZip = Join-Path $root 'runtime\python-3.11.9-embed-amd64.zip'
$pythonDir = Join-Path $dist 'python'
$pythonExe = Join-Path $pythonDir 'python.exe'
$sitePackages = Join-Path $pythonDir 'Lib\site-packages'

if (-not (Test-Path (Join-Path $appSrc 'app.py'))) {
    throw "app\app.py not found under $root"
}
if (-not (Test-Path $wheelhouse)) {
    throw "wheelhouse not found under $root"
}

Write-Host '============================================================'
Write-Host 'Building portable WMS package'
Write-Host "Root: $root"
Write-Host "Dist: $dist"
Write-Host '============================================================'

$py = $null
$candidates = @(
    (Join-Path $env:LOCALAPPDATA 'Programs\Python\Python311\python.exe'),
    (Join-Path $env:ProgramFiles 'Python311\python.exe')
)
foreach ($candidate in $candidates) {
    if ($candidate -and (Test-Path $candidate)) {
        $py = $candidate
        break
    }
}
if (-not $py) {
    $cmd = Get-Command python.exe -ErrorAction SilentlyContinue
    if ($cmd) {
        $py = $cmd.Source
    }
}
if (-not $py) {
    throw 'Build machine needs Python 3.11 to install wheels into the portable runtime. User machines do not need Python after this package is built.'
}

# Repair task: AUDIT-FULL-20261016-001-F06. Never delete a pre-existing output.
Write-Host "[1/6] Validating a fresh output directory..."
& $py (Join-Path $root 'tools\prepare_portable_sources.py') --root $root --dist $dist
if ($LASTEXITCODE -ne 0) {
    throw 'Package source preparation failed. Existing directories were preserved.'
}
Write-Host "[2/6] Committed program files exported; local data excluded."

Get-ChildItem -LiteralPath $dist -Recurse -File | Where-Object { $_.Extension -in @('.bat', '.cmd') } | ForEach-Object {
    $text = [System.IO.File]::ReadAllText($_.FullName)
    $text = [regex]::Replace($text, "`r?`n", "`r`n")
    [System.IO.File]::WriteAllText($_.FullName, $text, (New-Object System.Text.UTF8Encoding($false)))
}

Write-Host "[3/6] Creating embedded Python runtime..."
if (-not (Test-Path $pythonEmbedZip)) {
    New-Item -ItemType Directory -Force -Path (Split-Path $pythonEmbedZip -Parent) | Out-Null
    $embedUrl = 'https://www.python.org/ftp/python/3.11.9/python-3.11.9-embed-amd64.zip'
    Write-Host "Downloading embedded Python: $embedUrl"
    Invoke-WebRequest -Uri $embedUrl -OutFile $pythonEmbedZip
}
Expand-Archive -LiteralPath $pythonEmbedZip -DestinationPath $pythonDir -Force
New-Item -ItemType Directory -Force -Path $sitePackages | Out-Null
$pth = Join-Path $pythonDir 'python311._pth'
if (Test-Path $pth) {
    $pthLines = [System.IO.File]::ReadAllLines($pth)
    $newLines = New-Object System.Collections.Generic.List[string]
    $hasPythonDir = $false
    $hasAppDir = $false
    $hasSitePackages = $false
    $hasImportSite = $false
    foreach ($line in $pthLines) {
        if ($line.Trim() -eq '.') {
            $hasPythonDir = $true
        }
        if ($line.Trim() -eq '..\app') {
            $hasAppDir = $true
        }
        if ($line.Trim() -eq 'Lib\site-packages') {
            $hasSitePackages = $true
        }
        if ($line.Trim() -eq 'import site' -or $line.Trim() -eq '#import site') {
            if (-not $hasPythonDir) {
                $newLines.Add('.')
                $hasPythonDir = $true
            }
            if (-not $hasAppDir) {
                $newLines.Add('..\app')
                $hasAppDir = $true
            }
            if (-not $hasSitePackages) {
                $newLines.Add('Lib\site-packages')
                $hasSitePackages = $true
            }
            $newLines.Add('import site')
            $hasImportSite = $true
        } else {
            $newLines.Add($line)
        }
    }
    if (-not $hasPythonDir) {
        $newLines.Add('.')
    }
    if (-not $hasAppDir) {
        $newLines.Add('..\app')
    }
    if (-not $hasSitePackages) {
        $newLines.Add('Lib\site-packages')
    }
    if (-not $hasImportSite) {
        $newLines.Add('import site')
    }
    [System.IO.File]::WriteAllLines($pth, $newLines, [System.Text.Encoding]::ASCII)
}

Write-Host "[4/6] Installing dependencies into dist\WMS\python..."
& $py -m pip install --no-index --find-links $wheelhouse -r (Join-Path $dist 'app\requirements.txt') --target $sitePackages --upgrade
if ($LASTEXITCODE -ne 0) {
    throw 'Failed to install WMS dependencies from wheelhouse.'
}
& $pythonExe (Join-Path $dist 'tools\check_runtime_dependencies.py') --json |
    Set-Content -LiteralPath (Join-Path $dist 'runtime-dependencies.json') -Encoding UTF8
if ($LASTEXITCODE -ne 0) {
    throw 'Installed runtime does not match the pinned dependency manifest.'
}

Write-Host "[5/6] Writing portable launchers..."
Copy-Item -LiteralPath (Join-Path $dist 'tools\PORTABLE_README.txt') -Destination (Join-Path $dist 'README.txt')
$startName = ([string][char]0x542F) + ([string][char]0x52A8) + 'WMS.bat'
function Write-BatFile($Path, [string[]]$Lines) {
    [System.IO.File]::WriteAllText($Path, (($Lines -join "`r`n") + "`r`n"), [System.Text.Encoding]::ASCII)
}

Write-BatFile (Join-Path $dist $startName) @(
    '@echo off',
    'setlocal EnableExtensions',
    'chcp 65001 >nul',
    'cd /d "%~dp0" || exit /b 1',
    'call "%~dp0app\start_wms_offline.bat" %*'
)

Write-BatFile (Join-Path $dist 'WMS.bat') @(
    '@echo off',
    'setlocal EnableExtensions',
    'cd /d "%~dp0" || exit /b 1',
    'call "%~dp0app\start_wms_offline.bat" %*'
)

Write-BatFile (Join-Path $dist 'setup_first_run.bat') @(
    '@echo off',
    'setlocal EnableExtensions',
    'set "PYTHONUTF8=1"',
    'cd /d "%~dp0" || exit /b 1',
    'echo This creates a NEW empty WMS database. Existing databases are never overwritten.',
    'choice /C YN /N /M "Initialize this new installation? [Y/N] "',
    'if errorlevel 2 exit /b 0',
    'if not defined WMS_BOOTSTRAP_PASSWORD (',
    '  echo G10 requires an explicit initial password for admin.',
    '  set /p "WMS_BOOTSTRAP_PASSWORD=Enter initial admin password: "',
    ')',
    'if not defined WMS_BOOTSTRAP_PASSWORD (',
    '  echo Initial admin password is required. Set WMS_BOOTSTRAP_PASSWORD and retry.',
    '  pause',
    '  exit /b 1',
    ')',
    '"%~dp0python\python.exe" "%~dp0tools\init_portable_database.py" --initialize',
    'if errorlevel 1 (pause & exit /b 1)',
    'echo Ready. Start WMS.bat. Initial account: admin; use the configured initial password.',
    'pause'
)

Write-BatFile (Join-Path $dist 'open_login.bat') @(
    '@echo off',
    'setlocal EnableExtensions',
    'set "WMS_PORT=8080"',
    'if exist "%~dp0app\instance\wms_port.txt" (',
    '  for /f "usebackq delims=" %%P in ("%~dp0app\instance\wms_port.txt") do if not "%%P"=="" set "WMS_PORT=%%P"',
    ')',
    'start "" "http://127.0.0.1:%WMS_PORT%/login"'
)

Write-BatFile (Join-Path $dist 'stop_wms.bat') @(
    '@echo off',
    'setlocal EnableExtensions',
    'set "WMS_PORT=8080"',
    'if exist "%~dp0app\instance\wms_port.txt" (',
    '  for /f "usebackq delims=" %%P in ("%~dp0app\instance\wms_port.txt") do if not "%%P"=="" set "WMS_PORT=%%P"',
    ')',
    'call "%~dp0app\stop_wms_offline.bat" %*'
)

$launcherCs = Join-Path $dist 'tools\wms_launcher.cs'
if (-not (Test-Path -LiteralPath $launcherCs)) {
    throw "Desktop launcher source missing: $launcherCs"
}
$exeSource = [System.IO.File]::ReadAllText($launcherCs, [System.Text.Encoding]::UTF8)
$compilerParams = New-Object System.CodeDom.Compiler.CompilerParameters
$compilerParams.GenerateExecutable = $true
$compilerParams.GenerateInMemory = $false
$compilerParams.OutputAssembly = (Join-Path $dist 'WMS.exe')
$compilerParams.CompilerOptions = '/target:winexe'
$icoPath = Join-Path $dist 'tools\wms.ico'
if (Test-Path -LiteralPath $icoPath) {
    $compilerParams.CompilerOptions += (' /win32icon:"' + $icoPath + '"')
}
foreach ($asm in @('System.dll', 'System.Drawing.dll', 'System.Windows.Forms.dll')) {
    [void]$compilerParams.ReferencedAssemblies.Add($asm)
}
$codeProvider = New-Object Microsoft.CSharp.CSharpCodeProvider
try {
    $compileResult = $codeProvider.CompileAssemblyFromSource($compilerParams, $exeSource)
    if ($compileResult.Errors.HasErrors) {
        $compileErrors = ($compileResult.Errors | Where-Object { -not $_.IsWarning } | ForEach-Object { $_.ToString() }) -join "`n"
        throw "Failed to compile WMS.exe:`n$compileErrors"
    }
} finally {
    $codeProvider.Dispose()
}

if ($IncludeShipmentWorkbench) {
    # Build from the committed export. The existing WebView2 and driver pins
    # are checked by the workbench builder, never copied from a live client.
    & (Join-Path $dist 'tools\shipment_browser\build.ps1') -OutputDirectory (Join-Path $dist 'shipment')
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath (Join-Path $dist 'shipment\WmsShipment.exe'))) {
        throw 'Shipment workbench build failed.'
    }
}

Write-Host "[6/6] Smoke testing embedded runtime..."
& $pythonExe -m py_compile (Join-Path $dist 'app\app.py') (Join-Path $dist 'app\config.py') (Join-Path $dist 'app\utils.py')
if ($LASTEXITCODE -ne 0) {
    throw 'Portable runtime smoke test failed.'
}

$sourceSha = (& git -C $root rev-parse HEAD).Trim()
if ($LASTEXITCODE -ne 0) { throw 'Cannot identify committed package source.' }
$releaseArgs = @((Join-Path $dist 'tools\manage_release_manifest.py'), 'create',
    '--root', $dist, '--source-sha', $sourceSha,
    '--runtime-report', (Join-Path $dist 'runtime-dependencies.json'))
foreach ($entry in @('app', 'tools', 'python', 'README.txt', 'WMS.bat', $startName,
                    'setup_first_run.bat', 'open_login.bat', 'stop_wms.bat', 'runtime-dependencies.json')) {
    $releaseArgs += @('--include', $entry)
}
if (Test-Path (Join-Path $dist 'WMS.exe')) { $releaseArgs += @('--include', 'WMS.exe') }
if ($IncludeShipmentWorkbench) { $releaseArgs += @('--include', 'shipment') }
if ($PauseExternalOperations) { $releaseArgs += '--external-operations-paused' }
& $pythonExe @releaseArgs
if ($LASTEXITCODE -ne 0) { throw 'Complete release identity could not be sealed.' }
& $pythonExe (Join-Path $dist 'tools\manage_release_manifest.py') verify --root $dist
if ($LASTEXITCODE -ne 0) { throw 'Complete release identity verification failed.' }

Write-Host ''
Write-Host '============================================================'
Write-Host '[OK] Portable WMS package built'
Write-Host "Start: $dist\$startName"
Write-Host "Optional: $dist\WMS.exe"
Write-Host 'Login: http://127.0.0.1:8080/login'
Write-Host 'Username: admin'
Write-Host 'Initial password: set WMS_BOOTSTRAP_PASSWORD before first initialization (or enter it in setup_first_run.bat)'
Write-Host '============================================================'
