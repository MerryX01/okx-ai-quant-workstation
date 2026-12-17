# OKX AI 量化工作站（个人版 v0.1.0）

本地运行的 **OKX 公开行情研究 + 策略回测 + AI 分析 + 风控 + 本地模拟盘** 桌面工作站。
技术栈：**Tauri 2（Rust 外壳）+ Vue 3 + TypeScript + Python FastAPI 量化核心**。
首期范围：OKX 公开行情（USDT 现货 + USDT 永续）、历史回测、本地模拟盘、AI 研究（离线规则分析师 / 可配置 OpenAI 兼容 LLM）、策略无关风控熔断；实盘逐笔人工审批仅保留只读提案与审计，**硬关闭（`LIVE_TRADING_ENABLED=false`）**。

> 本工具仅用于研究与模拟，不构成投资建议。历史回测与 AI 报告不代表未来收益。

## 功能一览

- **市场总览 / 全市场扫描**：1049 个 USDT 品种，L1 全量扫描周期 10 秒；当前页面可见行、基准品种、涨跌榜通过 OKX WS 实时推送（ticker 含 24H 涨跌/振幅/成交额/价差实时重算），异动标签（拉涨/暴跌/高波动/放量/宽价差/新币），扫描约 0.4–2 秒。
- **自选列表**：增删改、JSON/CSV 导入导出（merge / replace）、全部自动订阅 ticker + 多周期 K 线，页面 WS 事件实时刷新。
- **品种详情**：Lightweight Charts K 线（300 根，真实 OKX WS 实时更新当前蜡烛 + 本地 Parquet 归档，增量更新不重置缩放）、15m/1H/4H/1D 多周期技术特征与市场状态、真实 books5 盘口实时推送、异动、模拟持仓；打开页面自动订阅，离开自动释放。
- **AI 市场分析**：6 类报告（全市场摘要、单币分析、策略复盘、交易复盘、日报、周报），离线规则分析师零成本可复现；可配置外部 LLM（日调用/预算上限，超限降级）。AI 只读，不可下单、不可改风控。
- **策略实验室**：4 个内置策略（趋势跟踪 / 区间突破 / 均值回归 / 动量突破），参数校验、版本化配置（不可变版本 + 代码指纹）、启停、实时评估、信号与绩效；**参数优化器**（借鉴 Freqtrade Hyperopt / Jesse Optimize 思路，真实回测逐候选评估，样本内/样本外切分，达标与稳健性按净收益判定，只给建议不改配置）。
- **回测中心**：真实历史 K 线逐根回测（Decimal 记账，手续费/滑点/资金费率），样本内/验证/样本外切分、2 倍成本压力测试、参数敏感性、Walk-forward、前视偏差检查、执行审计、7 项观察门槛，JSON/CSV/HTML 导出，权益曲线与逐笔明细；**Monte Carlo 交易序列压力测试**（借鉴 Jesse Monte Carlo 思路，支持有放回重采样与交易顺序重排）。
- **模拟交易**：多虚拟账户、本地模拟盘引擎（5s tick，真实行情 + 风控裁决 + 滑点手续费）、持仓/委托/成交、一键平仓；OKX Demo 仅占位（不伪造连接、不下单）。
- **交易记录**：实盘只读提案队列（点击人工批准恒返回 403 `LIVE_DISABLED`）、模拟成交、策略信号流水、模拟委托。
- **风控中心**：`risk-rules-v1` 15 项规则只读展示、状态与指标、手动熔断、带条件恢复（不满足返回阻断原因）、风险事件流水。
- **系统设置**：版本/环境/硬开关状态、备份、AI 配置状态、扫描规则编辑（写审计）、监控订阅周期、审计日志。

## 目录结构

```text
apps/desktop/            Vue 3 + TS + Vite 前端；src-tauri/ 为 Tauri 2 外壳源码
services/quant/          Python FastAPI 量化核心（app/ 13 个模块、tests/ 110 用例、build/ sidecar 配置）
docs/                    architecture / api-contracts / risk-policy / operations / phase0-report / open-source-integration + screenshots/
scripts/                 setup_env / start_service / stop_service / run_tests / build_sidecar / build_desktop / screenshot / smoke_okx / ui_click_smoke / realtime_sync_smoke / gen_icons
shared/contracts/        预留共享协议目录
```

## 快速开始

环境：Windows 11 + PowerShell 7 + Python 3.12（推荐 `uv`）+ Node 22 / npm 10。

```powershell
cd D:\M\okx_AI
pwsh -File scripts\setup_env.ps1                 # venv + 依赖 + 前端依赖 + pytest

# 本机访问 OKX 需要代理时（推荐显式指定，REST 与 WS 都会走代理）：
pwsh -File scripts\start_service.ps1 -Port 18765 -DataDir D:\M\okx_AI\data -Proxy http://127.0.0.1:7897
# 然后打开 http://127.0.0.1:18765/ （页面由后端托管，会话令牌运行时注入）

pwsh -File scripts\stop_service.ps1               # 停止服务
```

其他常用命令：

```powershell
pwsh -File scripts\run_tests.ps1                 # pytest（110 passed）
pwsh -File scripts\run_tests.ps1 -Smoke          # + 真实 OKX 冒烟（需服务已启动）
cd apps\desktop; npm run build                   # vue-tsc + vite 构建
node scripts\ui_click_smoke.mjs                  # Edge headless 真实点击验证参数优化器 + Monte Carlo（需服务已启动）
node scripts\realtime_sync_smoke.mjs             # Edge headless 验证详情 K 线/盘口/自选/总览/扫描页真实 WS 实时跳动
pwsh -File scripts\build_sidecar.ps1             # PyInstaller 打包 Python sidecar（已内嵌前端 dist）
pwsh -File scripts\build_desktop.ps1             # 前端构建 + Tauri 2 打包（需要 Rust/MSVC）
pwsh -File scripts\screenshot.ps1                # Edge headless 11 页截图 → docs\screenshots\
```

配置项见 `.env.example`（`QUANT_OKX_PROXY`、`QUANT_OKX_TIMEOUT`、`QUANT_DATA_DIR`、`QUANT_PORT`、`QUANT_AI_*` 等）。完整运维说明见 [`docs/operations.md`](docs/operations.md)。

## 安全边界

- 仅监听 `127.0.0.1`；所有 `/api/v1/*` 与 `/api/v1/stream` 需会话令牌（每次启动随机，写 `data\runtime.json`，不打包进前端 JS，不写日志）。
- 前端不持有、不请求任何交易所 Secret；不调用 OKX 私有 API；页面由本地服务运行时注入令牌（`window.__QUANT_TOKEN__`）。
- 实盘：`LIVE_TRADING_ENABLED_HARD = False` 写死在后端，环境变量不可覆盖；`POST /api/v1/live/proposals/{id}/approve` 恒 403 `LIVE_DISABLED` 并写审计；AI、定时任务不能批准，不支持提币。
- 风控独立于策略：开仓前逐条校验熔断/数据陈旧/价差/成交额/持仓上限/杠杆/资金，违规拒绝并写 `risk_events`。详见 [`docs/risk-policy.md`](docs/risk-policy.md)。

## 交付状态（2026-12-17）

| 项 | 状态 |
|---|---|
| 后端 pytest | **110 passed** |
| 真实 OKX 冒烟（`scripts/smoke_okx.py`） | **17/17 PASS**（真实行情 1049 品种、K 线 120 根、WS 3 分片 connected、扫描、真实 K 线回测、模拟盘、风控、live 403 等），结果在 `data/smoke_report.json` |
| Vue 前端 | 11 页面完成，`npm run build` 通过；Edge headless 11 页截图逐页审查并修复发现的问题；`scripts\ui_click_smoke.mjs` 真实点击参数优化与 Monte Carlo 通过、`scripts\realtime_sync_smoke.mjs` 实测详情/K 线/盘口/自选/总览/扫描页 WS 实时跳动通过、控制台 0 错误 |
| 真实历史回测 | 趋势跟踪 0.2.0-c2（0.5R 小止盈）BTC-USDT-SWAP 1H 500 根：16 笔、胜率 75%、盈利因子 1.5976、净收益 +11.00%、最大回撤 12.80%，观察门槛仍未通过（样本外交易数 <100，诚实结果） |
| 参数优化 / Monte Carlo | 已合并并实测：优化器 16 次评估约 4 秒；Monte Carlo 对上述 16 笔回测 1000 次有放回重采样：正收益概率 77.9%、P5 -16.52%、P95 +33.70%、回撤≥20% 概率 14.7% |
| Python sidecar | ✅ 已重新打包并验证：`apps\desktop\src-tauri\binaries\quant-server-x86_64-pc-windows-msvc.exe`（约 65 MB，内嵌最新前端 dist（`index-CWyYLQ9K.js`）与实时同步/优化器/Monte Carlo 路由；独立运行验证 `frontend_dist_present=true`、`system/status.market.focus` 存在、无令牌 401、首页加载新资源） |
| Tauri 2 安装包 | ⚠️ **未本机编译**：本机没有 Rust / cargo / MSVC。外壳源码、配置、图标、capabilities 已交付；在装有 Rust + MSVC 的机器执行 `scripts\build_desktop.ps1` 即可打包 |
| OKX Demo | 仅占位（无凭证，不伪造连接，不下单） |
| 外部 LLM | Provider 已实现，未用真实 key 联调；默认离线规则分析师 |
| 代理 | 本机必须设置 `QUANT_OKX_PROXY`（当前环境为 `http://127.0.0.1:7897`）才能稳定访问 OKX |

## 文档

- [`docs/architecture.md`](docs/architecture.md) —— 系统架构、模块职责、数据流、表结构、设计取舍
- [`docs/api-contracts.md`](docs/api-contracts.md) —— 本地 API 契约（75 个 REST 路由 + WS 事件）
- [`docs/risk-policy.md`](docs/risk-policy.md) —— 风控规则、熔断恢复、实盘硬关闭、AI 边界
- [`docs/operations.md`](docs/operations.md) —— 启动/停止、环境变量、排障、备份恢复、sidecar 与 Tauri 打包
- [`docs/phase0-report.md`](docs/phase0-report.md) —— Phase 0 环境核查、PoC 验证、Loop Engineering 修复记录、限制说明
- [`docs/open-source-integration.md`](docs/open-source-integration.md) —— GitHub 个人可用开源量化工具调研、许可证边界与合并说明（参数优化器 + Monte Carlo）
- 界面截图：`docs/screenshots/*.png`（11 页 + 参数优化 / Monte Carlo / 实时行情（详情、自选、总览、扫描）实测截图）

## 已知限制

1. Tauri 2 桌面安装包未在本机编译（缺 Rust/MSVC）；当前可直接使用方式为：`scripts\start_service.ps1` + 浏览器，或直接运行已打包的 `quant-server` sidecar exe。
2. OKX Demo 无真实凭证，仅做占位与边界校验。
3. 外部 LLM 未用真实 key 联调；默认规则分析师离线可用。
4. 真实回测与观察门槛结果如实展示（本例门槛未通过），不保证盈利。
5. 单机单用户，仅 loopback 访问。