#requires -Version 7.0
<#
.SYNOPSIS
    一次性准备开发环境：Python 量化核心 venv + 依赖、Vue 前端依赖。
.EXAMPLE
    pwsh -File scripts\setup_env.ps1
#>
param(
    [switch]$SkipFrontend
)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$quant = Join-Path $root 'services\quant'
$desktop = Join-Path $root 'apps\desktop'
$venvPython = Join-Path $quant '.venv\Scripts\python.exe'

Write-Host '[1/3] Python venv + 后端依赖'
if (-not (Test-Path $venvPython)) {
    if (Get-Command uv -ErrorAction SilentlyContinue) {
        & uv venv (Join-Path $quant '.venv') --python 3.12
    } else {
        & python -m venv (Join-Path $quant '.venv')
    }
}
if (Get-Command uv -ErrorAction SilentlyContinue) {
    & uv pip install --python $venvPython -e $quant
    # 可选：打包 sidecar 时需要
    & uv pip install --python $venvPython pyinstaller
} else {
    & $venvPython -m pip install -e $quant
    & $venvPython -m pip install pyinstaller
}

if (-not $SkipFrontend) {
    Write-Host '[2/3] 前端依赖（npm）'
    Push-Location $desktop
    try { & npm install } finally { Pop-Location }
}

Write-Host '[3/3] 运行测试'
& $venvPython -m pytest (Join-Path $quant 'tests') -q
Write-Host '环境准备完成。启动服务：pwsh -File scripts\start_service.ps1'