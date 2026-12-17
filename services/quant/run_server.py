"""PyInstaller / Tauri sidecar 入口：等价于 `python -m app.main`。

PyInstaller 打包后由 Tauri 外壳以如下方式启动：
    quant-server.exe --port <动态端口> --data-dir <用户数据目录>
环境变量由 Rust 层注入：QUANT_API_TOKEN / QUANT_LOG_LEVEL / QUANT_ENABLE_BACKGROUND。
"""
from app.main import main

if __name__ == "__main__":
    main()