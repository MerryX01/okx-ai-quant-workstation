#requires -Version 7.0
<#
.SYNOPSIS
    运行后端 pytest；可选运行真实 OKX 冒烟测试（需要本地服务已启动且可访问 OKX）。
.EXAMPLE
    pwsh -File scripts\run_tests.ps1
    pwsh -File scripts\run_tests.ps1 -Smoke
#>
param(
    [switch]$Smoke,
    [string]$DataDir = ''
)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$quant = Join-Path $root 'services\quant'
$py = Join-Path $quant '.venv\Scripts\python.exe'
if (-not (Test-Path $py)) { throw "未找到 $py，请先运行 scripts\setup_env.ps1" }
if (-not $DataDir) { $DataDir = Join-Path $root 'data' }

Push-Location $quant
try {
    Write-Host '== pytest（单元 + API + 安全边界）=='
    & $py -m pytest tests -q
    if ($LASTEXITCODE -ne 0) { throw "pytest 失败（exit=$LASTEXITCODE）" }
} finally { Pop-Location }

if ($Smoke) {
    Write-Host '== 真实 OKX 冒烟（依赖已启动的本地服务 + 可访问 OKX）=='
    & $py (Join-Path $root 'scripts\smoke_okx.py') $DataDir
    if ($LASTEXITCODE -ne 0) { throw "冒烟测试失败（exit=$LASTEXITCODE）" }
}
Write-Host '测试完成。'