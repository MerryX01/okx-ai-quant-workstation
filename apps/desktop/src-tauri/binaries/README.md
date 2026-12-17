# Tauri Sidecar 二进制目录

Tauri 2 的 `bundle.externalBin`（见 `../tauri.conf.json`）会在这里查找带目标三元组后缀的
Python 量化服务可执行文件：

```
quant-server-x86_64-pc-windows-msvc.exe
```

## 生成方式

在项目根目录执行：

```powershell
pwsh -File scripts\build_sidecar.ps1
```

脚本流程：
1. 在 `services/quant/` 下用 venv 安装 PyInstaller（`uv pip install pyinstaller`）；
2. 执行 `python -m PyInstaller --noconfirm --clean build\quant-server.spec` 生成 `dist\quant-server.exe`；
3. 复制为 `apps\desktop\src-tauri\binaries\quant-server-x86_64-pc-windows-msvc.exe`。

> 二进制体积大（含 pandas / pyarrow / numpy，约 150MB+），不纳入版本控制（见根目录 `.gitignore`）。
> 若本机没有 Rust/MSVC 工具链，仍可单独生成该 sidecar 并直接运行验证：
> `.\quant-server-x86_64-pc-windows-msvc.exe --port 18765 --data-dir D:\M\okx_AI\data`
> （需自行设置 `QUANT_API_TOKEN` 环境变量）。