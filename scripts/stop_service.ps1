#requires -Version 7.0
<#
.SYNOPSIS
    停止由 app.main 或打包后的 quant-server sidecar 启动的本地量化服务。
#>
$ErrorActionPreference = 'SilentlyContinue'
$stopped = 0
Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe' OR Name LIKE 'quant-server%'" | Where-Object {
    ($_.CommandLine -match 'app\.main' -and $_.Name -match '^pythonw?\.exe$') -or $_.Name -like 'quant-server*'
} | ForEach-Object {
    Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
    $script:stopped++
    Write-Host "已停止进程 pid=$($_.ProcessId) $($_.Name)"
}
if ($stopped -eq 0) { Write-Host '没有发现运行中的量化服务进程。' }
# 清理可能残留的 runtime.json（仅当对应进程已不存在）
$root = Split-Path -Parent $PSScriptRoot
$runtime = Join-Path $root 'data\runtime.json'
if (Test-Path $runtime) {
    $rt = Get-Content $runtime -Raw | ConvertFrom-Json
    if (-not (Get-Process -Id $rt.pid -ErrorAction SilentlyContinue)) { Remove-Item $runtime -Force; Write-Host '已清理过期 runtime.json' }
}