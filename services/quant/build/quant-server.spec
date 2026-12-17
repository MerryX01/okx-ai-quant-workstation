# -*- mode: python ; coding: utf-8 -*-
r"""PyInstaller 打包配置：把 Python 量化核心打成单文件 sidecar。

用法（在 services/quant 目录下，使用项目 venv）：
    .\.venv\Scripts\python.exe -m PyInstaller --noconfirm --clean build\quant-server.spec
产物：services/quant/dist/quant-server.exe
复制到 Tauri sidecar 目录并带目标三元组后缀：
    apps/desktop/src-tauri/binaries/quant-server-x86_64-pc-windows-msvc.exe
（scripts/build_sidecar.ps1 会自动完成以上两步）
"""
from pathlib import Path
from PyInstaller.utils.hooks import collect_submodules

# SPECPATH 由 PyInstaller 注入，指向本 spec 所在目录（services/quant/build）
BASE_DIR = Path(SPECPATH).resolve().parent
REPO_ROOT = BASE_DIR.parents[1]
FRONTEND_DIST = REPO_ROOT / "apps" / "desktop" / "dist"
# 把已构建的 Vue SPA 打进去，冻结后的 sidecar 也能独立托管页面并注入会话令牌
DATAS = [(str(FRONTEND_DIST), "frontend_dist")] if (FRONTEND_DIST / "index.html").exists() else []

hiddenimports = (
    collect_submodules("app")
    + collect_submodules("uvicorn")
    + collect_submodules("anyio")
    + [
        "sqlalchemy.dialects.sqlite",
        "sqlalchemy.dialects.sqlite.aiosqlite",
        "aiosqlite",
        "websockets",
        "websockets.legacy",
        "websockets.legacy.client",
        "httpx",
        "h11",
        "pydantic",
        "pandas",
        "pyarrow",
        "numpy",
    ]
)

a = Analysis(
    [str(BASE_DIR / "run_server.py")],
    pathex=[str(BASE_DIR)],
    binaries=[],
    datas=DATAS,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "matplotlib", "pytest", "IPython", "notebook"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="quant-server",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,   # 无控制台窗口；日志写入 data_dir/logs 与 stderr 管道
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)