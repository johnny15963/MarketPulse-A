param([switch]$Directory, [switch]$SkipTests, [switch]$SkipInstall)
$ErrorActionPreference = 'Stop'
$project = Split-Path -Parent $PSScriptRoot
$workspace = Split-Path -Parent $project
$venv = Join-Path $workspace '.venv-windows'
$python = Join-Path $venv 'Scripts/python.exe'
if (-not (Test-Path -LiteralPath $python)) {
    & python -m venv $venv
    if ($LASTEXITCODE -ne 0) { throw 'Failed to create the isolated Python environment' }
}
Push-Location $workspace
$oldQtPlatform = [Environment]::GetEnvironmentVariable('QT_QPA_PLATFORM', 'Process')
$oldChromiumFlags = [Environment]::GetEnvironmentVariable('QTWEBENGINE_CHROMIUM_FLAGS', 'Process')
$oldBundleMode = [Environment]::GetEnvironmentVariable('MARKET_BUILD_ONEFILE', 'Process')
try {
    if (-not $SkipInstall) {
        & $python -m pip install --disable-pip-version-check --index-url https://pypi.org/simple -r requirements-windows.txt
        if ($LASTEXITCODE -ne 0) { throw 'Failed to install Windows build dependencies' }
    }
    & $python (Join-Path $PSScriptRoot 'prepare-assets.py')
    if ($LASTEXITCODE -ne 0) { throw 'Failed to generate the icon or collect licenses' }
    if (-not $SkipTests) {
        $env:QT_QPA_PLATFORM = 'offscreen'
        $env:QTWEBENGINE_CHROMIUM_FLAGS = '--disable-gpu'
        & $python -m unittest discover -s tests/windows -v
        if ($LASTEXITCODE -ne 0) { throw 'Windows unit tests failed' }
    }
    [Environment]::SetEnvironmentVariable('QT_QPA_PLATFORM', $oldQtPlatform, 'Process')
    [Environment]::SetEnvironmentVariable('QTWEBENGINE_CHROMIUM_FLAGS', $oldChromiumFlags, 'Process')
    $env:MARKET_BUILD_ONEFILE = if ($Directory) { '0' } else { '1' }
    $variant = if ($Directory) { 'folder' } else { 'onefile' }
    & $python -m PyInstaller --noconfirm --distpath (Join-Path $project 'dist') --workpath (Join-Path $project "build/$variant") (Join-Path $project 'MarketPulse.spec')
    if ($LASTEXITCODE -ne 0) { throw 'EXE build failed' }
    $licenseTarget = Join-Path $project 'dist/licenses'
    New-Item -ItemType Directory -Path $licenseTarget -Force | Out-Null
    Copy-Item -Path (Join-Path $project 'licenses/*') -Destination $licenseTarget -Recurse -Force
    $target = if ($Directory) { Join-Path $project 'dist/MarketPulse/MarketPulse.exe' } else { Join-Path $project 'dist/MarketPulse.exe' }
    $hash = (Get-FileHash -LiteralPath $target -Algorithm SHA256).Hash.ToLowerInvariant()
    [IO.File]::WriteAllText($target + '.sha256', $hash + '  ' + (Split-Path -Leaf $target) + [Environment]::NewLine)
    Write-Output "Build completed: $target"
} finally {
    [Environment]::SetEnvironmentVariable('QT_QPA_PLATFORM', $oldQtPlatform, 'Process')
    [Environment]::SetEnvironmentVariable('MARKET_BUILD_ONEFILE', $oldBundleMode, 'Process')
    Pop-Location
}
