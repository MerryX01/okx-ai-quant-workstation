#requires -Version 7.0
<#
.SYNOPSIS
    构建桌面端：先构建 Vue 前端，再在有 Rust 工具链时执行 Tauri 2 打包。
.DESCRIPTION
    Tauri 2 构建需要 Rust（cargo）+ MSVC Build Tools + WebView2 Runtime（Win11 自带）。
    若本机缺少 cargo，本脚本会完成前端构建并给出安装指引，然后以退出码 2 结束。
#>
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$desktop = Join-Path $root 'apps\desktop'

Write-Host '[1/2] 构建 Vue 前端（vue-tsc + vite）'
Push-Location $desktop
try {
    & npm run build
    if ($LASTEXITCODE -ne 0) { throw '前端构建失败' }
} finally { Pop-Location }

$cargo = Get-Command cargo -ErrorAction SilentlyContinue
if (-not $cargo) {
    Write-Warning '未检测到 cargo，跳过 Tauri 2 打包。'
    Write-Host '安装 Rust 工具链后可执行：'
    Write-Host '  1) winget install Rustlang.Rustup'
    Write-Host '  2) winget install Microsoft.VisualStudio.2022.BuildTools --override "--add Microsoft.VisualStudio.Workload.VCTools --includeRecommended"'
    Write-Host '  3) pwsh -File scripts\build_sidecar.ps1'
    Write-Host '  4) cd apps\desktop\src-tauri; cargo install tauri-cli --version "^2"; cargo tauri build'
    exit 2
}

$sidecar = Join-Path $desktop 'src-tauri\binaries\quant-server-x86_64-pc-windows-msvc.exe'
if (-not (Test-Path $sidecar)) {
    Write-Host '未找到 sidecar，先打包 Python 服务…'
    & pwsh -File (Join-Path $PSScriptRoot 'build_sidecar.ps1')
}

Write-Host '[2/2] Tauri 2 打包（cargo tauri build）'
Push-Location (Join-Path $desktop 'src-tauri')
try {
    & cargo tauri build
    if ($LASTEXITCODE -ne 0) { throw 'Tauri 构建失败' }
} finally { Pop-Location }
Write-Host '完成：安装包位于 apps\desktop\src-tauri\target\release\bundle\nsis\'