param(
    [string]$ElectronDist,
    [string]$OutputDirectory,
    [switch]$Unpacked
)

$ErrorActionPreference = 'Stop'
$appDirectory = $PSScriptRoot
$repository = Split-Path -Parent $appDirectory
$buildDirectory = Join-Path $appDirectory '.build'
$builder = Join-Path $appDirectory 'node_modules/.bin/electron-builder.cmd'
$web = Join-Path $appDirectory 'web'
$catalog = Join-Path $repository 'registry/catalog.json'
$python = if ($env:GAME_TRANSLATOR_PYTHON) { $env:GAME_TRANSLATOR_PYTHON } else { 'python' }

if (!(Test-Path -LiteralPath $builder)) {
    throw 'Run npm ci in universal_translator before building.'
}

Push-Location -LiteralPath $repository
try {
    New-Item -ItemType Directory -Force -Path $buildDirectory | Out-Null
    $pythonLicense = & $python -c "import sys; from pathlib import Path; print(Path(sys.base_prefix) / 'LICENSE.txt')"
    if ($LASTEXITCODE -ne 0 -or !(Test-Path -LiteralPath $pythonLicense)) { throw 'Python license not found.' }
    & $python -X utf8 'game_plugins/package_plugins.py' --check
    if ($LASTEXITCODE -ne 0) { throw 'Plugin catalog does not match source.' }
    & $python -m PyInstaller --noconfirm --onedir --name translator-backend `
        --paths $repository --workpath (Join-Path $buildDirectory 'work') `
        --specpath $buildDirectory --distpath $buildDirectory `
        --exclude-module game_plugins.latale --exclude-module game_plugins.minecraft `
        --hidden-import encodings.cp949 --hidden-import encodings.gbk --hidden-import xml.etree.ElementTree `
        --hidden-import xml.sax.saxutils --copy-metadata Pillow --copy-metadata numpy `
        --add-data "${pythonLicense}:python-license" `
        --add-data "${web}:universal_translator/web" `
        --add-data "${catalog}:registry" `
        'universal_translator/backend_entry.py'
    if ($LASTEXITCODE -ne 0) { throw 'Python backend build failed.' }
}
finally {
    Pop-Location
}

$builderArgs = @('--win', '--x64', '--publish', 'never')
if ($Unpacked) { $builderArgs += '--dir' }
if ($OutputDirectory) { $builderArgs += ('--config.directories.output=' + $OutputDirectory) }
if ($ElectronDist) { $builderArgs += ('--config.electronDist=' + (Resolve-Path -LiteralPath $ElectronDist).Path) }

Push-Location -LiteralPath $appDirectory
try {
    & $builder @builderArgs
    if ($LASTEXITCODE -ne 0) { throw 'Electron packaging failed.' }
}
finally {
    Pop-Location
}
