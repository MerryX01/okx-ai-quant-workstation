#requires -Version 7.0
<#
.SYNOPSIS
    用 Edge headless 对 11 个页面截图，输出到 docs\screenshots。
.DESCRIPTION
    需要本地量化服务已启动（data\runtime.json 存在），前端 dist 已由后端托管。
#>
param(
    [string]$DataDir = '',
    [string]$OutDir = '',
    [string]$Edge = 'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe'
)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
if (-not $DataDir) { $DataDir = Join-Path $root 'data' }
if (-not $OutDir) { $OutDir = Join-Path $root 'docs\screenshots' }
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
$runtimePath = Join-Path $DataDir 'runtime.json'
if (-not (Test-Path $runtimePath)) { throw "未找到 $runtimePath，请先启动服务" }
if (-not (Test-Path $Edge)) { throw "未找到 Edge：$Edge" }
$rt = Get-Content $runtimePath -Raw | ConvertFrom-Json
$base = $rt.base_url

$pages = @(
    @('market', '/', 12000),
    @('scan', '/scan', 12000),
    @('watchlist', '/watchlist', 12000),
    @('instrument_BTC-USDT', '/instrument/BTC-USDT', 18000),
    @('ai', '/ai', 12000),
    @('strategies', '/strategies', 12000),
    @('backtests', '/backtests', 16000),
    @('paper', '/paper', 12000),
    @('journal', '/journal', 12000),
    @('risk', '/risk', 12000),
    @('settings', '/settings', 12000)
)
foreach ($p in $pages) {
    $out = Join-Path $OutDir "$($p[0]).png"
    & $Edge --headless=new --disable-gpu --window-size=1600,1000 --virtual-time-budget=$($p[2]) `
        --screenshot="$out" "$base$($p[1])" 2>$null | Out-Null
    Write-Host "截图 $($p[0]) -> $out"
}