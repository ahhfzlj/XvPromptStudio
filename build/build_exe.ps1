param([switch]$Publish,[switch]$WithModel,[ValidatePattern('^[A-Za-z0-9][A-Za-z0-9-]{0,39}$')][string]$CandidateId)
$ErrorActionPreference = 'Stop'
$project = (Resolve-Path -LiteralPath (Split-Path -Parent $PSScriptRoot)).Path
$python = Join-Path $project '.venv\Scripts\python.exe'
$staging = Join-Path $PSScriptRoot '.stage'
if ($CandidateId) { $staging = Join-Path $staging $CandidateId }
$staged = Join-Path $staging 'XvPromptStudio'
$target = Join-Path $project 'dist\XvPromptStudio'

function Test-WithinProject([string]$path) {
    $full = [IO.Path]::GetFullPath($path)
    if (!$full.StartsWith($project + [IO.Path]::DirectorySeparatorChar,[StringComparison]::OrdinalIgnoreCase)) {
        throw "Unexpected project path: $full"
    }
}

if ($Publish) {
    Test-WithinProject $target
    [IO.Directory]::CreateDirectory((Split-Path -Parent $target)) | Out-Null
    $targetExe = Join-Path $target 'XvPromptStudio.exe'
    $active = @(Get-Process -Name 'XvPromptStudio' -ErrorAction SilentlyContinue |
        Where-Object { $_.Path -eq $targetExe -or !$_.Path })
    if ($active.Count) { throw 'Existing Xv application is still open. Candidate is intact.' }
    if (!(Test-Path -LiteralPath (Join-Path $staged 'XvPromptStudio.exe') -PathType Leaf)) { throw 'Build candidate first.' }
    $stamp = Get-Date -Format 'yyyyMMdd-HHmmssfff'
    $previous = Join-Path $PSScriptRoot ('.previous\XvPromptStudio-'+$stamp)
    foreach ($path in @($target,$staged,$previous)) {
        Test-WithinProject $path
        if (Test-Path -LiteralPath $path) { Test-WithinProject (Resolve-Path -LiteralPath $path).Path }
    }
    $data = Join-Path $target 'data'
    $destination = Join-Path $staged 'data'
    if (Test-Path -LiteralPath $destination) { throw 'Candidate must not contain test user data.' }
    if ((Test-Path -LiteralPath (Join-Path $target 'models/bge-m3/model_int8.onnx')) -and
        !(Test-Path -LiteralPath (Join-Path $staged 'models/bge-m3/model_int8.onnx'))) {
        throw 'Refusing to replace a model installation with a Lite build.'
    }
    if (Test-Path -LiteralPath $data -PathType Container) {
        Copy-Item -LiteralPath $data -Destination $destination -Recurse -Force
        foreach ($file in Get-ChildItem -LiteralPath $data -File -Force -Recurse) {
            $relative = $file.FullName.Substring($data.Length+1)
            $cloned=Join-Path $destination $relative
            if ((Get-FileHash -LiteralPath $file.FullName).Hash -ne (Get-FileHash -LiteralPath $cloned).Hash) {
                throw "Data migration hash mismatch: $relative"
            }
        }
    }
    $previousRoot=Split-Path -Parent $previous
    [IO.Directory]::CreateDirectory($previousRoot) | Out-Null
    if (Test-Path -LiteralPath $target) { Move-Item -LiteralPath $target -Destination $previous }
    try {
        Move-Item -LiteralPath $staged -Destination $target
    } catch {
        if ((Test-Path -LiteralPath $previous) -and !(Test-Path -LiteralPath $target)) {
            Move-Item -LiteralPath $previous -Destination $target
        }
        throw
    }
    Write-Output ('Updated release: '+$target)
    if (Test-Path -LiteralPath $previous) { Write-Output ('Previous complete installation, including data: '+$previous) }
    return
}

if (!(Test-Path -LiteralPath $python -PathType Leaf)) { throw 'Create project .venv and install requirements-build.txt first.' }
Test-WithinProject $staged
if (Test-Path -LiteralPath $staged) {
    Test-WithinProject (Resolve-Path -LiteralPath $staged).Path
    if (Test-Path -LiteralPath (Join-Path $staged 'data')) { throw 'Move any existing candidate data before rebuilding.' }
}
$env:PYINSTALLER_CONFIG_DIR = Join-Path $PSScriptRoot '.cache'
Push-Location -LiteralPath $project
try {
    $argsBundle=@('--noconfirm','--onedir','--windowed','--name','XvPromptStudio','--noupx',
        '--collect-binaries','onnxruntime','--exclude-module','huggingface_hub','--exclude-module','hypothesis','--exclude-module','z3','--exclude-module','pytest',
        '--add-data',((Join-Path $project 'web')+';web'),'--add-data',((Join-Path $project 'assets')+';assets'),
        '--distpath',$staging,'--workpath','build\.work','--specpath','build\.work','app.py')
    & $python -m PyInstaller @argsBundle
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller exited with $LASTEXITCODE" }
    $internal = Join-Path $staged '_internal'
    $leaked = @(Get-ChildItem -LiteralPath $internal -Force -Recurse -ErrorAction SilentlyContinue |
        Where-Object { $_.Name -match '^(hypothesis|z3|libz3)' })
    if ($leaked.Count) { throw ('Dev-only package leaked into bundle: ' + ($leaked[0].FullName)) }
    $packages=Join-Path $project '.venv/Lib/site-packages'
    Copy-Item -LiteralPath (Join-Path $packages 'onnxruntime/LICENSE') -Destination (Join-Path $staged 'ONNX-LICENSE.txt')
    Copy-Item -LiteralPath (Join-Path $packages 'onnxruntime/ThirdPartyNotices.txt') -Destination $staged
    Copy-Item -LiteralPath (Join-Path $packages 'numpy-2.5.5.dist-info/licenses') -Recurse -Destination (Join-Path $staged 'numpy-licenses')
    Copy-Item -LiteralPath (Join-Path $project '使用说明.txt') -Destination $staged
    Copy-Item -LiteralPath (Join-Path $project 'docs/本地单轮优化.md') -Destination (Join-Path $staged '智能调度说明.txt')
    Copy-Item -LiteralPath (Join-Path $project 'assets\PSTACK-LICENSE.txt') -Destination $staged
    Copy-Item -LiteralPath (Join-Path $project 'docs/周报002落地记录.md') -Destination $staged
    if ($WithModel) {
        $model = Join-Path $staged 'models/bge-m3'
        [IO.Directory]::CreateDirectory($model) | Out-Null
        foreach ($file in @('models/bge-m3/model_int8.onnx','models/bge-m3/tokenizer.json','assets/BGE-LICENSE.txt')) {
            Copy-Item -LiteralPath (Join-Path $project $file) -Destination $model
        }
    }
    Get-Item -LiteralPath (Join-Path $staged 'XvPromptStudio.exe') | Select-Object FullName,Length
} finally {
    Pop-Location
}
