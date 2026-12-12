param(
    [string]$ElectronDist,
    [string]$OutputDirectory,
    [switch]$IncludeLocalSpf,
    [switch]$Unpacked
)

$ErrorActionPreference = 'Stop'
$appDirectory = $PSScriptRoot
$repository = Split-Path -Parent $appDirectory
$buildDirectory = Join-Path $appDirectory '.build'
$builder = Join-Path $appDirectory 'node_modules/.bin/electron-builder.cmd'
$web = Join-Path $appDirectory 'web'
$legacyConfig = Join-Path $repository 'latale_workbench/TranslateConfig.json'
$spfDecoder = Join-Path $repository 'latale_workbench/data/releases/359.1326/latale-spf.exe'
$spfPacker = Join-Path $repository 'latale_workbench/data/tools/cvoice_overlay.exe'
$python = if ($env:GAME_TRANSLATOR_PYTHON) { $env:GAME_TRANSLATOR_PYTHON } else { 'python' }

if (!(Test-Path -LiteralPath $builder)) {
    throw 'Run npm ci in universal_translator before building.'
}

Push-Location -LiteralPath $repository
try {
    $buttonText = Join-Path $buildDirectory 'button-text.json'
    New-Item -ItemType Directory -Force -Path $buildDirectory | Out-Null
    $pythonLicense = & $python -c "import sys; from pathlib import Path; print(Path(sys.base_prefix) / 'LICENSE.txt')"
    if ($LASTEXITCODE -ne 0 -or !(Test-Path -LiteralPath $pythonLicense)) { throw 'Python license not found.' }
    $spfArgs = @()
    if ($IncludeLocalSpf) {
        foreach ($tool in @($spfDecoder, $spfPacker)) {
            if (!(Test-Path -LiteralPath $tool -PathType Leaf)) { throw "Missing local SPF tool: $tool" }
            $spfArgs += @('--add-binary', "${tool}:spf-tools")
        }
        & $python 'universal_translator/latale_annotations.py' $buttonText
        if ($LASTEXITCODE -ne 0) { throw 'Button transcription index failed.' }
        $spfArgs += @('--add-data', "${buttonText}:spf-tools")
    }
    & $python -m PyInstaller --noconfirm --onedir --name translator-backend `
        --paths $repository --workpath (Join-Path $buildDirectory 'work') `
        --specpath $buildDirectory --distpath $buildDirectory `
        @spfArgs --copy-metadata Pillow --copy-metadata numpy `
        --add-data "${pythonLicense}:python-license" `
        --add-data "${web}:universal_translator/web" `
        --add-data "${legacyConfig}:latale_workbench" `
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
