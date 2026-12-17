# 运维与操作手册（Operations）

## 1. 快速开始（无需 Tauri）

前置：Windows 10/11、PowerShell 7、Python 3.12（经 `uv` 管理 venv）、Node 22 / npm 10。项目根 `D:\M\okx_AI`。

```powershell
cd D:\M\okx_AI

# 1) 一次性环境准备（创建 venv、安装后端依赖、npm install、跑 pytest）
pwsh -File scripts\setup_env.ps1

# 2) 启动本地量化服务（本机需代理访问 OKX 时显式传入）
pwsh -File scripts\start_service.ps1 -Port 18765 -DataDir D:\M\okx_AI\data -Proxy http://127.0.0.1:7897

# 3) 打开浏览器（页面由后端托管，会话令牌自动注入）
#    地址：http://127.0.0.1:18765/
```

停止：

```powershell
pwsh -File scripts\stop_service.ps1
```

> `start_service.ps1` 会在 `<DataDir>\runtime.json` 写入 `port / host / pid / token / base_url`（每次启动更换令牌）。`service.out.log / service.err.log` 为后端日志。

## 2. 环境变量

完整示例见 `.env.example`。常用：

| 变量 | 默认 | 说明 |
|---|---|---|
| `QUANT_DATA_DIR` | `D:\M\okx_AI\data` | 数据目录（quant.db、candles、runtime.json、备份） |
| `QUANT_PORT` | 启动参数 `--port` | 只允许 loopback |
| `QUANT_API_TOKEN` | 随机 | 固定令牌（可选）；Tauri 外壳自动注入随机令牌 |
| `QUANT_OKX_PROXY` | 空 | 如 `http://127.0.0.1:7897`，REST 与公共 WS 均走此代理 |
| `QUANT_OKX_TIMEOUT` | `15` | OKX REST 超时（秒） |
| `QUANT_ENABLE_BACKGROUND` | `1` | 0 = 关闭后台同步/扫描/WS/模拟盘循环（测试用） |
| `QUANT_SCAN_INTERVAL` | `20` | L1 全市场扫描间隔（秒） |
| `QUANT_LOG_LEVEL` | `INFO` | 日志级别 |
| `QUANT_AI_BASE_URL` / `QUANT_AI_MODEL` / `QUANT_AI_API_KEY` / `QUANT_AI_DAILY_BUDGET_USD` | 空 / `rule-based-v1` / 空 / `1.0` | 外部 LLM 配置；未配置时使用离线规则分析师 |

`LIVE_TRADING_ENABLED` 恒为 `false`，不可通过环境变量开启。

## 3. 首次启动会做什么

1. 同步 OKX 品种目录（`GET /api/v5/public/instruments`，SPOT+SWAP 的 USDT 品种，约 1048 个）。
2. 启动公共 WebSocket 连接（3 个分片：tickers/books5 走 public 端点，candle* K 线频道走 business 端点），订阅自选与评分前 30 候选。
3. 触发一次 L1 全市场扫描并产出异动标签。
4. 启动定时任务：自选刷新（30s）、扫描（20s）、K 线增量同步、模拟盘引擎 tick（5s）、风控评估。
5. 若 OKX 暂不可达：服务仍可用，`/system/status` 的 `okx.rest_last_error` / `ws_state` 显示原因，扫描与行情为空时前端明确提示，不会用假数据填充。

## 4. 测试与验证

```powershell
# 后端 100 个 pytest 用例（单元 + API + 安全边界 + 并发 Parquet / WS 路由 / K 线缓存回归）
cd D:\M\okx_AI\services\quant
.\.venv\Scripts\python.exe -m pytest tests -q

# 或使用脚本（可附加真实 OKX 冒烟）
pwsh -File scripts\run_tests.ps1
pwsh -File scripts\run_tests.ps1 -Smoke   # 需要服务已启动 + 可访问 OKX

# 前端类型检查 + 构建
cd D:\M\okx_AI\apps\desktop
npm run build

# 11 页 Edge headless 截图（需服务已启动）
pwsh -File scripts\screenshot.ps1
```

## 5. 数据、备份与恢复

- 数据库：`data\quant.db`（SQLite）；K 线归档：`data\candles\inst_id=<INST>\bar=<BAR>\`（Parquet）。
- 页面「系统设置」→「创建备份」，或 `POST /api/v1/system/backup`（需令牌），备份写到 `data\backups\<name>`，列表见 `GET /api/v1/system/backups` 或 `data\backups` 目录。
- 手动恢复：先 `scripts\stop_service.ps1`，把备份中的 `quant.db` 覆盖回 `data\quant.db`，再启动。Parquet 为缓存，可删除后由真实 OKX 自动重建（离线时历史回测不可用）。
- K 线归档出现损坏时的处理：停止服务 → 删除对应 `data\candles\inst_id=...\bar=...` 分区 → 重启并重新查看/回测，会自动重新拉取。

## 6. 代理与网络排障

| 现象 | 原因 | 处理 |
|---|---|---|
| `rest_last_error` 超时，`/market/tickers` 为空 | 直连 OKX 不稳定/被阻断，或未设置代理 | 启动前设置 `QUANT_OKX_PROXY=http://127.0.0.1:7897`（按本机实际代理端口）并重启 |
| WS 一直 `disconnected` | 代理不支持 8443 端口 | 已默认改为 `wss://ws.okx.com/ws/v5/public`（443），确认代理允许 CONNECT 443 |
| 启动脚本报端口被占用 | 旧 Python 进程残留 | `pwsh -File scripts\stop_service.ps1` 后重试，或换 `-Port` |
| 页面提示「令牌无效」/ 401 | `runtime.json` 令牌过期（服务已重启） | 刷新页面重新加载后端注入的当前令牌 |
| 搜索不到某个币种 | OKX 该品种非 USDT 计价/已下架/目录未刷新 | 设置页手动刷新或 `POST /api/v1/market/instruments/refresh` |
| 扫描很慢 | 全市场 1000+ ticker 拉取受代理延迟影响 | 缩短/放宽 `QUANT_SCAN_INTERVAL`；状态栏会显示最近扫描耗时 |

## 7. 构建可执行交付物

### 7.1 Python sidecar（可独立运行）

```powershell
pwsh -File scripts\build_sidecar.ps1
# 产物：apps\desktop\src-tauri\binaries\quant-server-x86_64-pc-windows-msvc.exe
```

- 由 PyInstaller 单文件打包（`services/quant/build/quant-server.spec`），内嵌已构建的前端 `apps/desktop/dist`（`frontend_dist/`），冻结后运行仍由 FastAPI 托管 SPA 并注入令牌。
- 单独验证：

```powershell
$env:QUANT_API_TOKEN='dev-token'
.\apps\desktop\src-tauri\binaries\quant-server-x86_64-pc-windows-msvc.exe --port 18766 --data-dir D:\M\okx_AI\data\sidecar_test
# 浏览器打开 http://127.0.0.1:18766/
```

- 注意：修改后端代码或重新构建前端后，需要重新执行本脚本生成新 sidecar。

### 7.2 Tauri 2 桌面安装包（需 Rust + MSVC，本机未安装）

```powershell
# 安装工具链（管理员 PowerShell）
winget install Rustlang.Rustup
winget install Microsoft.VisualStudio.2022.BuildTools --override "--add Microsoft.VisualStudio.Workload.VCTools --includeRecommended"
# 重新打开终端后：
rustup default stable
cargo install tauri-cli --version "^2"

# 打包（先打 sidecar，再 Tauri 打包；也可直接运行 build_desktop.ps1 自动处理）
pwsh -File scripts\build_sidecar.ps1
pwsh -File scripts\build_desktop.ps1
# 安装包：apps\desktop\src-tauri\target\release\bundle\nsis\*.exe
```

Tauri 外壳行为（`apps/desktop/src-tauri/src/lib.rs` / `sidecar.rs`）：
- 启动时选择空闲 loopback 端口并生成 48 位随机令牌 → 以 `--port/--data-dir` 与 `QUANT_API_TOKEN` 启动 sidecar；
- 轮询 `GET /api/v1/system/version` 健康检查（最多 50s）→ 创建主窗口加载 `http://127.0.0.1:<port>/`；
- 托盘菜单：显示主窗口 / 打开数据目录 / 重启量化服务 / 退出；关闭窗口默认隐藏到托盘；
- 单实例插件：重复启动只唤起已有窗口；
- 每 3s 探测健康，连续 2 次失败发出 `quant://sidecar-unhealthy`，自动重启（上限 8 次）并广播 `quant://sidecar-restarted`；
- 退出（托盘退出或 `quit_app` 命令）时终止 sidecar；`RunEvent::Exit` 再做一次清理；
- IPC 命令（`window.__TAURI__.core.invoke`）：`get_session_token`、`get_sidecar_status`、`restart_sidecar`、`open_data_dir`、`show_window`、`quit_app`。

> 数据目录：Tauri 模式下 sidecar 使用应用数据目录下的 `data`（`%APPDATA%\com.okxai.quantworkstation\data`），与命令行模式默认的 `D:\M\okx_AI\data` 相互独立。若桌面模式下需要代理访问 OKX，请在启动桌面应用前设置用户环境变量 `QUANT_OKX_PROXY`（子进程自动继承）。

## 8. 常见前端问题

- 顶部状态栏项含义：`PUBLIC 环境`（公开行情只读）、`OKX 行情 WS 实时`（WS 已连接）、`数据更新 Ns 前`（最近行情时间）、`Python 服务 运行中`（后端 pid/版本）、`AI 规则分析师`（当前 AI Provider）、`风控 NORMAL / RISK_HALTED`、`实盘 已关闭`（硬开关）。
- 首次打开品种详情需拉取 4 个周期特征与 300 根 K 线，网络较慢时等待 2–5 秒属正常。
- 回测页会自动展开最近一条已完成回测；勾选「参数敏感性/Walk-forward」会增加耗时但仍为后台异步执行。
- 模拟盘默认创建了初始账户；无持仓/无成交时页面显示空状态说明，不伪造数据。
- 页面无数据但接口正常时，先看顶部状态栏 WS/数据时间，再排查代理与 OKX 连通性。

## 9. 日志与诊断

- 服务日志：`data\service.out.log`（标准输出）、`data\service.err.log`（错误/访问摘要）；界面「系统设置 → 审计日志」查看操作留痕。
- `/api/v1/system/status`、`/api/v1/market/health`、`/api/v1/system/version` 用于快速诊断；`data\smoke_report.json` 保存最近一次冒烟结果。
- sidecar 冻结运行时的控制台日志通过 stderr 管道进入 Rust 侧 `eprintln!`（release 下无控制台窗口，可在 `%APPDATA%\com.okxai.quantworkstation\data` 的数据库/审计中排查）。

## 10. 已知限制

1. 本机未安装 Rust/MSVC，Tauri 安装包未实际编译；Rust 源码按 Tauri 2 官方 API 编写但未经编译器验证。
2. OKX Demo 未提供凭证，仅占位并明确 `order_placement_enabled=false`。
3. 外部 LLM 未用真实 API Key 联调；默认规则分析师离线可用。
4. 真实回测观察门槛 `passed=false`（样本外交易数 <100）为诚实结果，不保证未来收益。
5. 单机单用户设计，无多用户/远程访问；服务只允许 127.0.0.1。