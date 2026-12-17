# 系统架构说明（Architecture）

- 适用版本：v0.1.0（2026-12-16）
- 范围：首期只做 OKX 公开行情（USDT 现货 + USDT 永续）、历史回测、本地模拟盘、AI 研究分析、风控熔断。实盘逐笔人工审批仅保留设计/只读提案与审计，**审批动作硬关闭**（`LIVE_TRADING_ENABLED=false`）。

## 1. 总体结构

```mermaid
flowchart LR
  subgraph Desktop["Tauri 2 桌面外壳（Rust）"]
    WIN[主窗口 WebView2]
    TRAY[系统托盘 / 单实例]
    MGR[Sidecar 管理器<br/>动态端口 / 随机令牌 / 健康检查 / 自动重启]
  end
  subgraph Frontend["Vue 3 + TS 前端（apps/desktop）"]
    UI[11 个页面 + 顶部状态区]
    STORE[session store<br/>10s 轮询 + WS 事件]
    APIC[API client<br/>X-API-Token]
  end
  subgraph Quant["Python 量化核心（FastAPI，127.0.0.1）"]
    API[75 个 REST 路由 + /api/v1/stream WS]
    MKT[market<br/>品种/扫描/K线/盘口/WS 管理/自选]
    FEAT[features 指标与市场状态]
    STR[strategies 4 策略 + 版本化配置]
    BT[backtest 事件驱动回测 + 可信度检查]
    PAPER[paper 本地模拟盘 / OKX Demo 占位]
    RISK[risk 独立风控 + 熔断]
    LIVE[live 逐笔人工审批（硬关闭）]
    AI[ai 规则分析师 / OpenAI 兼容 LLM]
    JOBS[jobs 定时任务]
  end
  OKX[(OKX 公共 REST / 公共 WS)]
  DB[(SQLite quant.db)]
  PQ[(Parquet data/candles)]

  WIN --> UI
  UI --> STORE --> APIC --> API
  API --> MKT & FEAT & STR & BT & PAPER & RISK & LIVE & AI
  MGR -- spawn/health/kill --> Quant
  WIN -- 加载 http://127.0.0.1:port --> API
  MKT --> OKX
  JOBS --> MKT
  Quant --> DB
  BT --> PQ
  MKT --> PQ
```

## 2. 进程与安全边界

| 层 | 职责 | 边界 |
|---|---|---|
| Tauri/Rust (`apps/desktop/src-tauri`) | 动态选空闲端口、生成 48 位随机令牌、启动/监控/重启/关闭 Python sidecar、托盘与单实例、窗口生命周期 | 只启动 `bundle.externalBin` 声明的 `quant-server`；不向前端暴露 shell 权限；令牌经环境变量注入 Python，由 Python 注入到 SPA HTML（`window.__QUANT_TOKEN__`），**不进前端 bundle、不写日志** |
| Python FastAPI (`services/quant`) | 业务与数据核心；托管已构建的 SPA（`apps/desktop/dist`）；所有 `/api/v1/*` 与 WS 校验 `X-API-Token` / `?token=` | 只允许绑定 loopback（`Settings.__post_init__` 强校验）；数据库与密钥只在本地 |
| Vue 前端 (`apps/desktop`) | 展示、交互、导出；不直接访问 OKX，不持有任何交易所 Secret | 全部请求走本地 API；`POST /live/proposals/{id}/approve` 前端只展示结果（恒 403） |

数据目录（默认 `D:\M\okx_AI\data`）：`quant.db`（SQLite + SQLAlchemy）、`candles/`（Parquet，hive 分区 `inst_id/bar/year=...`）、`runtime.json`（端口/令牌/pid，原子写入）、`backups/`、`service.*.log`。

## 3. 后端模块拆分

| 模块 | 关键文件 | 职责 |
|---|---|---|
| config / state | `app/config.py`, `app/state.py` | 环境变量加载、loopback 强制、`LIVE_TRADING_ENABLED_HARD=False`、依赖装配与启动/关闭钩子 |
| core | `app/core/*` | 时钟、Decimal 工具、统一错误码、事件总线、审计写入、日志配置 |
| exchange | `okx_rest.py`, `okx_ws.py`, `okx_models.py` | OKX 公共 REST（httpx，显式代理、超时、错误码不伪装为空数据）、公共 WS（websockets，v5 443、心跳、重连、订阅恢复） |
| market | `instruments.py`, `engine.py`, `ws_manager.py`, `scanner.py`, `candles.py`, `orderbook.py`, `watchlist.py`, `cache.py`, `quality.py` | 品种目录同步（1048 个 USDT 品种）、L1 全市场扫描与异动标签、L2 自选+tickers、L3 候选盘口、K 线归档与缓存、数据质量状态 |
| features | `indicators.py`, `engine.py`, `market_state.py` | EMA/RSI/MACD/ATR/布林/ADX/ROC 等指标，4 个周期特征，regime 判定 |
| strategies | `base.py`, `trend_following.py`, `breakout.py`, `mean_reversion.py`, `momentum.py`, `engine.py` | 4 个内置策略；配置版本化（每次保存生成不可变版本 + code_hash）；信号生成与过期；运行/暂停状态 |
| backtest | `engine.py`, `metrics.py`, `runner.py` | 事件驱动逐根 K 线回测（Decimal 记账）；费用/滑点/资金费率；样本内/验证/样本外切分；压力测试；参数敏感性与 Walk-forward；前视偏差检查；执行审计；质量门槛 |
| ai | `provider.py`, `engine.py` | 规则分析师 `rule-based-v1`（离线）；OpenAI 兼容 LLM Provider（可配置 base_url/model/key、日调用与预算上限、失败降级）；6 类报告；只读研究，不可下单、不可改风控 |
| paper | `engine.py`, `okx_demo.py` | 本地模拟盘（多账户、市价成交、滑点手续费、盈亏、强平/止损止盈预留）；OKX Demo 仅状态占位与拒绝实盘 key |
| risk | `engine.py` | 策略无关的独立风控：单笔风险、仓位上限、杠杆、日亏损、连续亏损、回撤警戒、行情陈旧、价差、成交额、持仓数量；熔断与带条件恢复；风险事件流水 |
| live | `approval.py` | 逐笔人工审批提案（只读、不发送任何 OKX 私有订单）；`approve` 恒 403 `LIVE_DISABLED`；`reject` 记录原因；全部写审计 |
| storage | `db.py`, `models.py`, `parquet_store.py` | SQLite 22 张表；Parquet K 线读写（并发锁、唯一 tmp、schema/dtype 规范化） |
| jobs | `scheduler.py` | 启动 bootstrap、L1 扫描、自选刷新、K 线同步、模拟盘 tick、风控评估、AI 日/周报调度 |
| api | `routes_*.py`, `common.py`, `main.py` | 统一响应信封、令牌校验、错误处理、SPA 托管与令牌注入、`/api/v1/stream` WS |

## 4. 关键数据流

### 4.1 行情与扫描
1. 启动 bootstrap：`GET /api/v5/public/instruments`（SPOT + SWAP，仅 USDT 计价）→ 写 `instruments` 表；同时启动公共 WS 管理器。
2. L1 扫描（默认每 20s）：全市场 tickers → 计算涨跌幅、振幅、成交额、价差 → 打异动标签（`PRICE_PUMP / PRICE_SURGE / PRICE_DUMP / PRICE_DROP / HIGH_VOLATILITY / VOLUME_SPIKE / SPREAD_WIDE / NEW_LISTING`）→ 结果写入内存状态与 `market_snapshots / anomaly_events`。
3. WS 订阅：自选（tickers + 6 个周期 candle）+ 分数最高的前 30 个候选（tickers + 2 周期 candle + books5），最多 12 个分片、每连接 80 频道。**频道按类型路由分片**：`tickers / books5` 走 `wss://ws.okx.com/ws/v5/public`，`candle*` 走 `wss://ws.okx.com/ws/v5/business`（OKX 要求 K 线频道走 business 端点，否则报 60018）。`ws_manager` 负责批量订阅、心跳、断线重连与订阅恢复；真实运行时通常为 1 个 public 分片 + 2 个 business 分片。
4. K 线：用户查看/回测时优先读 Parquet 缓存，不足时通过 OKX REST 拉取并归档。

### 4.2 策略评估与模拟盘
1. 策略定时/手动评估：取品种多周期特征 → 策略规则产出方向/入场参考/止损/止盈/证据 → 写入 `strategy_signals`。
2. 模拟盘引擎（每 5s）：读取最新信号与行情 → 调用 `risk.evaluate_entry()` 做开仓前检查（熔断、数据陈旧、价差、成交额、持仓上限、同品种、资金等）→ 通过后 `risk.compute_sizing()` 计算手数 → 按最新 ticker 成交并扣手续费/滑点 → 写 `paper_orders / paper_fills / paper_positions`，推进账户权益。
3. 平仓（策略反向信号 / 止损止盈 / 手动平仓）后记录已实现盈亏，通知风控更新连续亏损计数与熔断状态。

### 4.3 回测
1. `POST /api/v1/backtests` 入队（后台线程执行），`GET /{id}` 轮询进度。
2. 数据：确保 Parquet 中存在足够 K 线（必要时真实 OKX 下载），按最近 `bars` 根计算。
3. 执行：每根 K 线**收盘**评估信号，**下一根 K 线开盘价**成交并叠加不利滑点与半个价差；手续费按 taker 费率；SWAP 在 8h 资金费时点（00/08/16 UTC）计资金费；全部用 Decimal 记账。
4. 报告：指标（净收益、最大回撤、胜率、盈亏比、Sharpe/Sortino、费用、滑点、资金费、买入持有对比等）；样本切分（in_sample / validation / out_of_sample）；重复 2 倍成本压力测试；参数敏感性；可选 Walk-forward；前视偏差检查（截断未来数据重算信号一致性）；执行审计（成交价与下一根开盘+滑点一致性）；`quality_gates` 七项观察门槛。
5. 导出：JSON / CSV / HTML（`GET /{id}/export?format=`）。

### 4.4 AI 研究
`POST /api/v1/analysis/ai/run` 支持 `market_summary / instrument_analysis / strategy_review / trade_review / daily / weekly`。未配置外部 LLM 时由 `rule-based-v1` 基于真实扫描/指标/回测/模拟盘数据生成结构化报告（结论/风险因素/依据/失效条件），落库 `ai_reports`；配置 LLM 后走 OpenAI 兼容接口，受日调用上限与预算约束，失败自动降级。AI 输出只读，不可下单、不可改风控、不可改策略规则。

## 5. 数据库表（SQLite：`data/quant.db`）

`instruments`、`watchlists`、`watchlist_items`、`market_snapshots`、`anomaly_events`、`feature_snapshots`、`strategy_definitions`、`strategy_versions`、`strategy_states`、`strategy_signals`、`backtest_runs`、`backtest_metrics`、`paper_accounts`、`paper_orders`、`paper_fills`、`paper_positions`、`risk_events`、`ai_reports`、`system_logs`、`audit_events`、`live_proposals`、`settings_kv`（共 22 张业务表，另有 SQLAlchemy 元数据）。

Parquet K 线列：`ts, open, high, low, close, volume, volume_ccy, volume_quote, confirm`，路径 `candles/inst_id=<INST>/bar=<BAR>/data.parquet`。

## 6. 前端结构（`apps/desktop`）

- 技术：Vue 3 + TypeScript + Vite 6 + vue-router + lightweight-charts 4.2；自定义深色专业交易工作站样式（`src/styles/main.css`）。
- 状态：`src/stores/session.ts` 每 10s 轮询 `/api/v1/system/status`，并建立 `/api/v1/stream` WS 自动重连，派发事件给订阅页面。
- 页面（11 个）：市场总览 `/`、全市场扫描 `/scan`、自选 `/watchlist`、品种详情 `/instrument/:instId`、AI 市场分析 `/ai`、策略实验室 `/strategies`、回测中心 `/backtests`、模拟交易 `/paper`、交易记录 `/journal`、风控中心 `/risk`、系统设置 `/settings`。
- 组件：`StatusBar`（环境/OKX WS/数据更新/Python 服务/AI/风控/实盘关闭）、`SideNav`、`PriceChart`（K 线/面积/折线，按价格量级动态精度）、`StateBox`。
- 交付形态：`npm run build` 产物在 `apps/desktop/dist`，由 Python 服务托管；Tauri 外壳运行时加载 `http://127.0.0.1:<port>/`。

## 7. 目录结构

```text
okx_AI/
├─ apps/desktop/                 # Vue 3 + TS + Vite；src-tauri 为 Tauri 2 外壳
│  ├─ src/{api,components,pages,stores,styles,utils}
│  ├─ dist/                      # 构建产物（由后端托管）
│  └─ src-tauri/{src,capabilities,icons,binaries,Cargo.toml,tauri.conf.json,build.rs}
├─ services/quant/               # Python FastAPI 量化核心
│  ├─ app/{api,core,exchange,market,features,strategies,backtest,ai,paper,risk,live,storage,jobs}
│  ├─ tests/                     # pytest（100 个用例）
│  ├─ build/quant-server.spec    # PyInstaller sidecar 配置
│  └─ run_server.py
├─ docs/{architecture,api-contracts,risk-policy,operations,phase0-report}.md + screenshots/
├─ scripts/                      # 启停、测试、构建、截图、图标生成、真实 OKX 冒烟
├─ data/                         # 本地数据（git 忽略）
├─ shared/contracts/             # 预留共享协议目录
├─ .env.example / .gitignore / README.md
```

## 8. 设计取舍与已知限制

1. **Tauri 编译依赖 Rust+MSVC**：本机无工具链，因此以「源码 + 构建脚本 + 可直接运行的 Python sidecar」交付；未编译验证的 Rust 代码已在文档中明确标注。
2. **OKX REST/WS 代理**：通过 `QUANT_OKX_PROXY` 显式配置，不写死；WS 使用 443 端口 v5 路径（8443 被常见本地代理 reset）。
3. **OKX Demo 仅占位**：不伪造连接/成交，不包含 OKX 私有下单代码路径。
4. **AI 外部 LLM 未实测**：Provider 代码按 OpenAI Chat Completions 协议实现，未用真实 key 联调；默认规则分析师完全离线可复现。
5. **Sharpe/Sortino** 基于每根 K 线权益收益率年化（无风险利率=0），报告中带 `sharpe_note` 说明；回测质量门槛只用于研究筛选，不代表未来收益。