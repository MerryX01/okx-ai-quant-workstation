#requires -Version 7.0
<#
.SYNOPSIS
    以隐藏窗口后台启动本地量化服务（FastAPI + 后台任务），并等待 /api/v1/system/version 就绪。
.DESCRIPTION
    默认只监听 127.0.0.1。若本机访问 OKX 需要代理，请设置 QUANT_OKX_PROXY（如 http://127.0.0.1:7897）。
    REST 与公共 WebSocket 都会走该代理。令牌写入 <DataDir>\runtime.json，每次启动自动更换。
.EXAMPLE
    $env:QUANT_OKX_PROXY = 'http://127.0.0.1:7897'
    pwsh -File scripts\start_service.ps1 -Port 18765 -DataDir D:\M\okx_AI\data
#>
param(
    [int]$Port = 18765,
    [string]$DataDir = '',
    [string]$Proxy = $env:QUANT_OKX_PROXY,
    [switch]$NoBackground,
    [int]$TimeoutSec = 40
)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$quant = Join-Path $root 'services\quant'
$venvPython = Join-Path $quant '.venv\Scripts\python.exe'
if (-not (Test-Path $venvPython)) { throw "未找到 $venvPython，请先运行 scripts\setup_env.ps1" }
if (-not $DataDir) { $DataDir = Join-Path $root 'data' }
New-Item -ItemType Directory -Force -Path $DataDir | Out-Null
$runtime = Join-Path $DataDir 'runtime.json'

# 端口被占用时给出明确提示（不自动杀进程，避免误伤）
$probe = [System.Net.Sockets.TcpClient]::new()
try {
    $probe.Connect('127.0.0.1', $Port)
    $probe.Close()
    throw "端口 $Port 已被占用。请先运行 scripts\stop_service.ps1，或换一个 -Port。"
} catch [System.Net.Sockets.SocketException] {
    $probe.Dispose()
}

if ($Proxy) { $env:QUANT_OKX_PROXY = $Proxy }
$env:QUANT_LOG_LEVEL = if ($env:QUANT_LOG_LEVEL) { $env:QUANT_LOG_LEVEL } else { 'info' }

$argList = @('-m', 'app.main', '--port', "$Port", '--data-dir', $DataDir)
if ($NoBackground) { $argList += '--no-background' }
$outLog = Join-Path $DataDir 'service.out.log'
$errLog = Join-Path $DataDir 'service.err.log'
$proc = Start-Process -FilePath $venvPython -ArgumentList $argList -WorkingDirectory $quant `
    -RedirectStandardOutput $outLog -RedirectStandardError $errLog -WindowStyle Hidden -PassThru

$deadline = (Get-Date).AddSeconds($TimeoutSec)
$ok = $false
while ((Get-Date) -lt $deadline) {
    if ($proc.HasExited) { break }
    if (Test-Path $runtime) {
        try {
            $rt = Get-Content $runtime -Raw | ConvertFrom-Json
            $headers = @{ 'X-API-Token' = $rt.token }
            $resp = Invoke-RestMethod -Uri "$($rt.base_url)/api/v1/system/version" -Headers $headers -TimeoutSec 2
            if ($resp.success) { $ok = $true; break }
        } catch { }
    }
    Start-Sleep -Milliseconds 400
}
if (-not $ok) {
    Write-Error "服务未在 ${TimeoutSec}s 内就绪（pid=$($proc.Id)）。请查看 $errLog"
    exit 1
}
$rt = Get-Content $runtime -Raw | ConvertFrom-Json
Write-Host "量化服务已启动：$($rt.base_url)  pid=$($rt.pid)"
Write-Host "令牌保存在 $runtime（仅本机，勿提交到仓库）。"
Write-Host "浏览器打开 $($rt.base_url)/ 即可使用（页面由后端托管并自动注入会话令牌）。"