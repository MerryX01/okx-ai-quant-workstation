#requires -Version 7.0
<#
.SYNOPSIS
    用 PyInstaller 生成 Python 量化核心 sidecar，并放到 Tauri sidecar 目录。
.DESCRIPTION
    产物：apps\desktop\src-tauri\binaries\quant-server-x86_64-pc-windows-msvc.exe
    即使本机没有 Rust/MSVC 工具链，也可以单独运行该 exe 验证 Python 服务：
        $env:QUANT_API_TOKEN='test-token'
        .\apps\desktop\src-tauri\binaries\quant-server-x86_64-pc-windows-msvc.exe --port 18766 --data-dir D:\M\okx_AI\data
#>
param(
    [string]$TargetTriple = 'x86_64-pc-windows-msvc'
)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$quant = Join-Path $root 'services\quant'
$py = Join-Path $quant '.venv\Scripts\python.exe'
if (-not (Test-Path $py)) { throw "未找到 $py，请先运行 scripts\setup_env.ps1" }

$hasPyInstaller = $false
& $py -c "import PyInstaller" 2>$null
if ($LASTEXITCODE -eq 0) { $hasPyInstaller = $true }
if (-not $hasPyInstaller) {
    if (Get-Command uv -ErrorAction SilentlyContinue) { & uv pip install --python $py pyinstaller }
    else { & $py -m pip install pyinstaller }
}

Push-Location $quant
try {
    & $py -m PyInstaller --noconfirm --clean --distpath dist --workpath build\pyi build\quant-server.spec
    if ($LASTEXITCODE -ne 0) { throw 'PyInstaller 构建失败' }
} finally { Pop-Location }

$src = Join-Path $quant 'dist\quant-server.exe'
if (-not (Test-Path $src)) { throw "未找到构建产物 $src" }
$dstDir = Join-Path $root 'apps\desktop\src-tauri\binaries'
New-Item -ItemType Directory -Force -Path $dstDir | Out-Null
$dst = Join-Path $dstDir "quant-server-$TargetTriple.exe"
Copy-Item -Force $src $dst
Write-Host "sidecar 已生成：$dst（$([math]::Round((Get-Item $dst).Length / 1MB, 1)) MB）"