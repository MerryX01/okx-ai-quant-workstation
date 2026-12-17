# Phase 0 报告：现状检查与最小可行技术验证

- 日期：2026-12-16
- 对应需求：`OKX_AI_Quant_Workstation_Dev_Brief.md` V1.0 §13 Phase 0
- 结论一句话：**Python 量化核心 + Vue 3 前端 + 真实 OKX 行情/回测/模拟盘全链路已在本机跑通并经真实数据验证；Tauri 2 外壳源码、配置、sidecar 构建链路已交付，但本机缺少 Rust/MSVC 工具链，无法在本机编译出 Windows 安装包。**

## 1. 本机环境实测

| 项目 | 实测结果 | 对交付的影响 |
|---|---|---|
| 操作系统 | Windows 11 家庭版 中文版 10.0.26300 | 满足 |
| PowerShell | 7.6.4 | 脚本均按 pwsh 7 编写 |
| Python（系统） | 3.13.16 | 仅用于 `uv` 等工具 |
| Python（项目 venv） | 3.12.10（`services/quant/.venv`） | 后端运行与测试环境 |
| Node / npm | v22.23.2 / 10.9.8（npmmirror 源） | `npm run build`（vue-tsc + vite）通过 |
| Microsoft Edge | 159.0.4402.55 | 用于 headless 截图与视觉回归 |
| Rust / cargo | **未安装** | **Tauri 2 无法本机编译/打包** |
| MSVC Build Tools | **未安装** | 同上；Tauri Windows 链接需要 MSVC linker |
| 系统代理 | 注册表 `ProxyEnable=1, ProxyServer=127.0.0.1:7897` | 直连 OKX 不稳定/被阻断，必须走代理 |
| OKX 连通性 | 经 `http://127.0.0.1:7897` 访问 `/api/v5/public/time` 返回 200 | 真实行情/回测可用 |
| PyInstaller | 6.22.3（通过 `uv pip install` 装入 venv） | sidecar 构建链路可执行 |

## 2. 最小可行技术验证（PoC）结果

| 验证项 | 方式 | 结果 |
|---|---|---|
| FastAPI 仅监听 loopback | `Settings.__post_init__` 拒绝非 127.0.0.1/localhost 的 host | 通过（单测覆盖） |
| 会话令牌保护全部业务 API | 无令牌 / 错令牌 → 401；SPA 由后端运行时注入令牌 | 通过 |
| 真实 OKX 公共 REST（REST 经代理） | 品种目录、tickers、K 线、全市场扫描 | 1048 个 USDT 品种（SPOT 493 / SWAP 555）；BTC-USDT ~4.4 万 USD |
| 真实 OKX 公共 WebSocket（WS 经代理） | public 端点（tickers/books5）+ business 端点（candle*） | 3 个分片（1 public + 2 business）connected，2700+ 条消息、ws_errors=0；8443 端口会被代理 reset，故改用 443 |
| 真实历史 K 线回测 | 504 根 1H 真实 K 线，interval 策略突破回测 | 15 笔交易，净收益 +3.90%，最大回撤 9.11%，观察门槛未通过（样本外交易数不足 100）——诚实结果 |
| 本地模拟盘 | 账户/持仓/委托/成交/引擎启停 | 通过（真实行情，不下真单） |
| 风控 | 规则读取、中断、恢复条件校验、拒绝开仓 | 通过 |
| 实盘审批 | `POST /live/proposals/{id}/approve` | 恒定 403 `LIVE_DISABLED`，仅写入审计 |
| Python sidecar 打包链路 | PyInstaller `quant-server.spec`（内嵌前端 dist） | ✅ 已生成 `quant-server.exe`（约 66 MB）并独立运行验证：`/api/v1/system/version` 200、`frontend_dist_present=true`、`GET /` 返回注入令牌的 SPA HTML、无令牌 401 |
| Tauri sidecar + 窗口 + 托盘 | 源码与配置完成 | **未编译验证**（缺 Rust/MSVC） |

## 3. 发现并修复的关键问题（Loop Engineering 记录）

| # | 问题 | 根因 | 修复 |
|---|---|---|---|
| 1 | 自选列表 replace 导入后变空 | 删除旧数据后未 commit 就查询，把即将写入的品种判为 skipped | `watchlist.py` 删除后 commit，replace 模式 existing 置空；回归用例覆盖 |
| 2 | OKX 请求超时/偶发失败 | httpx 默认信任系统注册表代理（127.0.0.1:7897）行为不稳 | 新增 `QUANT_OKX_PROXY` 显式代理与 `QUANT_OKX_TIMEOUT`（默认 15s），REST/WS 均传 proxy |
| 3 | WebSocket 连不上 | 默认 `:8443` 端口被代理 reset | 默认改为 `wss://ws.okx.com/ws/v5/public` 与 `/ws/v5/business` |
| 4 | Parquet 写入并发报错 WinError 183 | 后台 K 线同步与回测下载同时写同一分区，固定 `.tmp` 文件竞态 | 分区写加锁、唯一临时文件名、`os.replace` 重试、`mkdir` 容错 |
| 5 | 重启后读 Parquet 报 dtype 冲突 | hive 分区列 `inst_id/bar` 被 pandas 读回并写回，产生 dictionary<int8>/<int32> 冲突 | 读写强制投影 CANDLE_COLUMNS 并统一 dtype；增加并发写入回归测试 |
| 6 | WS 订阅频道数爆炸 | 新币集体异动时 100+ 候选全部订阅 | 候选取分数前 30（`MAX_CANDIDATE_SUBSCRIPTIONS`），分片上限定 12 |
| 7 | 旧 Python 进程占用端口导致重启假失败 | 未清理旧 `app.main` 进程 | 启停脚本精确按命令行匹配并清理；runtime.json 原子写入 |
| 8 | 设置页提示文字被拆成竖排 | `.alert` 使用 flex 布局，内联 `<code>` 变成独立 flex 项 | `.alert` 改为 block |
| 9 | 品种详情多周期为空 | 请求只带 `tf=1H` | 改为不带 tf 一次取 4 个周期 |
| 10 | 图表价格轴固定 4 位小数 | 硬编码 `precision: 4` | 按价格量级动态精度（≥1000 两位、≥1 四位、更小 6/8 位） |
| 11 | 策略布尔参数显示“范围 — ~ —” | 未区分参数类型 | 仅 int/float 显示范围 |
| 12 | 回测页初始空白 | 未自动打开历史回测 | 挂载后自动打开最近一条已完成回测报告 |
| 13 | 冻结 sidecar 无法托管前端（`frontend_dist_present=false`） | PyInstaller 下 `PROJECT_ROOT` 指向临时解压目录，找不到 `apps/desktop/dist` | `config.py` 识别 `sys.frozen` 读取 `_MEIPASS/frontend_dist`，spec 打入前端构建产物并重新打包验证 |
| 14 | PyInstaller onefile 子进程残留 | 终止父进程不会自动结束子进程，占用 exe 文件导致覆盖失败 | 停止脚本按进程名 `quant-server*` 清理全部实例，重新复制并验证无残留 |
| 15 | K 线 WS 订阅全部失败（OKX 60018 `wrong URL or channel:candle1H`） | `candle*` 频道被订阅到 public 端点，OKX 要求 K 线频道使用 business 端点 | `ws_manager` 分片增加 `kind`，`candle*` 路由到 business URL、tickers/books5 路由到 public；新增 `tests/test_ws_routing.py` 回归用例。实测 3 分片 connected、最近日志无 60018/60012、`ws_errors=0` |
| 16 | `/market/candles` 只返回 1 根 K 线 | WS candle 路由修好后缓存先出现 1 根最新 K 线，旧 `_fresh()` 以“最后一根新鲜”判定缓存可用而跳过历史补全 | `CandleService.get_series` 改为“根数不足即按需补全历史 + 按 (inst,bar) 同步时间节流”；新增 `tests/test_candles_cache.py` 回归用例。冒烟恢复 `BTC-USDT 1H count=120` |
| 17 | 浏览器真实点击“生成研究报告”报 429 `AI_BUDGET_EXCEEDED`（今日调用 50/50） | `_today_usage()` 把后台自动生成的离线 rule-based 报告也计入 LLM 配额，`_budget_guard()` 对所有 provider 生效，规则报告把 50 次配额耗尽 | `_today_usage()` 只统计 `provider != "rule-based"`；`run()` 仅非规则分析师才校验预算；前端标签改为“今日 LLM 调用”；重写 `tests/test_ai.py` 预算回归用例，重启后 UI 实测 0/50 且报告生成成功 |
| 18 | 新回测勾选“参数敏感性/Walk-forward”后卡片恒显示“不稳定 · 窗口 0” | 前端读取了后端不存在的 `summary.passed` 字段，且未处理 `windows=0`（K 线不足以切分训练/测试窗口） | 改为按真实字段展示：无 summary→“未启用”；windows=0→“窗口不足”并给出所需/当前根数；有窗口→“样本外均值 X% · 正收益 a/b”；实测 300 根显示“窗口不足（需 370 根）”，500 根显示“均值 +2.02% · 窗口 2 · 正收益 1/2” |
| 19 | 策略实验室“版本记录 → 载入到编辑器”点击会抛 `Assignment to constant variable`（构建期 esbuild 警告） | 模板直接给 `const editConfig = reactive({})` 重新赋值 | 改为 `loadVersion(v)` 就地清空并 `Object.assign` 载入，提示需保存才生效；重新构建无警告，UI 实测切换回参数配置并回填参数 |
| 20 | 趋势跟踪胜率偏低（默认 2R 止盈，大量单子先被止损） | 2.5×ATR 止损配 2R 止盈需要价格走出 5×ATR，命中率天然低 | 默认 `reward_risk` 2.0 → 0.5（固定 0.5R 小止盈，盈亏比 <1），版本升至 `0.2.0`；本地归档 92 个数据集：交易 67→143、胜率 34.3%→63.6%、PF 1.11→1.29、平均单品种收益 +0.23%→+0.75%；真实 BTC-USDT-SWAP 1H 500 根：16 笔、胜率 75%、PF 1.60、净收益 +11.0%、最大回撤 12.8% |
| 21 | 均值回归 `reward_risk` 参数实际不生效（固定等中轨） | 做多/做空目标写死为布林中轨，无论参数怎么改都不变 | 止盈改为取“中轨”与“R 倍数目标”中较近者，默认 `reward_risk` 1.5 → 1.0，版本升至 `0.2.0`；归档 95 个数据集：胜率 28.1%→51.7%、PF 0.59→1.04、期望值 -108.33→+7.20（仅回到微幅正期望，单品种样本仍少，不能当盈利保证） |
| 22 | 回测中心把“盈利因子(profit_factor)”标成“盈亏比” | 模板直接展示 `profit_factor`，与 `payoff_ratio`（平均盈利/平均亏损）混淆，小止盈策略会被误读 | 卡片同时显示“盈利因子 · 盈亏比”，样本切分表头改为“盈利因子”；重新构建并通过 UI 实测 |
| 23 | 新增参数优化接口真实调用失败：`'AppState' object has no attribute 'candles'` | 路由按旧命名读取 K 线服务，实际属性为 `candle_service` | `routes_strategies.py` 改用 `s.candle_service.sync_latest/load_range`；重启后 BTC-USDT-SWAP 1H 500 根真实优化成功 |
| 24 | 胜率目标下 66.67% 胜率、PF 0.95、净亏损 -1.19% 的候选被标成“达标且稳健” | 达标只看交易数，稳健只看目标值 >0；胜率天然为正，但不代表赚钱 | 新增 `classify_candidate()`：达标要求交易数达标且全样本净收益 >0，稳健另要求样本外净收益 >0；比率目标与净收益背离时给出警告；新增回归测试，106 passed |
| 25 | 切换回测报告后立刻点 Monte Carlo，结果串成上一份报告（趋势 16 笔报告显示 -2.96% 的均值回归 2 笔结果） | 切换时旧 trades 未清空、按钮仍可点，异步竞态用旧 `backtest_id` 发请求 | `BacktestCenter.vue` 增加 `reportLoading` + `openSeq`，切换时清空旧交易并禁用按钮，响应返回时核对当前 `backtest_id`；真实点击冒烟断言 16 笔报告返回 77.9% / 原始 +11.00% |
| 26 | 新增前端页面需要真实点击验收而非只跑构建 | 仅单测/构建无法发现接口参数与异步竞态 | 新增 `scripts/ui_click_smoke.mjs`（Edge CDP 1600×1000）：真实点击参数优化、载入到编辑器、Monte Carlo bootstrap/shuffle，检查页面文本与控制台 0 错误；实测 `UI_CLICK_SMOKE_PASS` |
| 27 | 品种详情页最新价/24H 指标/盘口只加载一次，K 线图挂载后不再动；自选页不刷新，总览行靠 15s 轮询，扫描页挂载后静止 | 前端未接入事件流、K 线无 WS 更新、非自选/非候选品种不订阅盘口与 K 线 | 新增页面级 `/api/v1/market/focus` 订阅（TTL 45s、10s 心跳、离开释放）；WS 推送 ticker/candle/books 事件；详情/自选/总览/扫描页事件驱动更新 + 低频兜底轮询；K 线增量 `series.update()` 保留缩放 |
| 28 | WS ticker 推送后 24H 涨跌/振幅/成交额仍停在上次扫描值 | `cache.update_ticker` 直接复用旧的 `derived`，只有 20s 全量扫描才重算 | `_refresh_derived` 每次 WS ticker 更新即时重算涨跌幅/振幅/成交额/价差并保留异动标签；全市场扫描周期 20s → 10s，扫描完成发布 `market.scan.completed` |
| 29 | 详情页盘口不平衡度显示异常/非候选品种永远显示“未订阅盘口” | 路由返回的是不平衡度对象，模板却按数字格式化；books5 只订阅候选 | 模板改取 `imbalance.imbalance`；详情页 focus 自动订阅 books5 并实时更新盘口与不平衡度；新增 `tests/test_realtime_sync.py` 4 项回归测试，总计 110 passed；`scripts/realtime_sync_smoke.mjs` 真实浏览器验收通过 |

## 4. 阻塞项与诚实说明

1. **Tauri 2 安装包无法本机编译**：已交付完整 `apps/desktop/src-tauri/` 源码（`Cargo.toml`、`tauri.conf.json`、`build.rs`、`src/main.rs`、`src/lib.rs`、`src/sidecar.rs`、`capabilities/default.json`、图标）。在装有 Rust + MSVC 的机器上执行 `scripts\build_desktop.ps1` 即可打包；本机执行该脚本会完成前端构建并以退出码 2 提示安装 Rust 工具链。
2. **Python sidecar 已实际打包并验证**：`services/quant/build/quant-server.spec` + `scripts\build_sidecar.ps1` 生成的 `quant-server.exe` 已复制到 `apps/desktop/src-tauri/binaries/quant-server-x86_64-pc-windows-msvc.exe`（约 66 MB），冻结后仍内嵌并托管前端 SPA。修复记录：首版冻结后 `frontend_dist_present=false`（`PROJECT_ROOT` 在冻结环境失效），已改为识别 `sys.frozen` 从 `sys._MEIPASS/frontend_dist` 读取前端产物，并在 spec 中打入 `apps/desktop/dist`；另确认 PyInstaller onefile 会产生同名子进程，`scripts\stop_service.ps1` 已按 `quant-server*` 进程名清理。
3. **OKX Demo 凭证未提供**：OKX 模拟盘接入为占位实现（不伪造连接状态，不包含任何私有下单路径），仅本地模拟盘完整可用。
4. **AI 默认离线规则分析师**：未配置 `QUANT_AI_*` 时零外部调用；OpenAI 兼容 LLM Provider 已实现但未用真实 key 联调。
5. **代理**：本机必须设置 `QUANT_OKX_PROXY=http://127.0.0.1:7897` 才能稳定访问 OKX；该值不写死进代码，通过环境变量注入。
6. **实盘硬关闭**：`LIVE_TRADING_ENABLED_HARD = False` 写死在 `app/config.py`，环境变量不可覆盖；`approve` 恒返回 403 并写审计。

## 5. 提高胜率实验记录（2026-12-16）

复现命令：`.\services\quant\.venv\Scripts\python.exe scripts\win_rate_lab.py --legacy`（读取 `data/candles` 的 95 个 1H/4H 数据集，同一套回测引擎与成本假设；胜率只是结果统计，不是收益保证）。

| 策略/配置 | 交易数 | 胜率 | 盈利因子 | 平均单品种净收益 | 单笔期望 |
|---|---:|---:|---:|---:|---:|
| 趋势跟踪 旧 2R（rr=2.0） | 67 | 34.3% | 1.11 | +0.23% | +31.64 |
| 趋势跟踪 新 0.5R（rr=0.5） | 143 | 63.6% | 1.29 | +0.75% | +48.24 |
| 均值回归 旧固定中轨（rr≈失效） | 64 | 28.1% | 0.59 | -0.73% | -108.33 |
| 均值回归 新 1.0R/中轨取近 | 60 | 51.7% | 1.04 | +0.05% | +7.20 |
| 区间突破（未改） | 333 | 25.5% | 0.70 | -3.01% | -85.77 |
| 动量突破（未改） | 209 | 33.0% | 0.88 | -0.71% | -32.17 |

结论：本次只对趋势跟踪与均值回归做了有依据的改动并升版本；区间突破/动量突破测试的参数调整没有带来正期望，保持原样并仍处于未验证状态。真实 BTC-USDT-SWAP 1H 500 根回测中趋势跟踪样本外仅 6 笔，观察门槛 `样本外交易数≥100` 仍未通过；**任何高胜率配置都不能保证未来胜率超过 90% 或稳定盈利**。

## 6. 开源工具借鉴与合并（2026-12-17）

- 调研了 Freqtrade（GPL-3.0）、Jesse（MIT）、Hummingbot（Apache-2.0）、OctoBot（GPL-3.0），只借鉴公开产品思路、不复制第三方代码。
- 已合并并验证：**参数优化器**（`POST /api/v1/strategies/{id}/optimize` + 策略实验室“参数优化”页）与 **Monte Carlo 交易序列压力测试**（`GET /api/v1/backtests/{id}/monte-carlo` + 回测中心面板）。
- 实测：趋势跟踪 16 笔回测 1000 次 bootstrap 正收益概率 77.9%、P5 -16.52%、回撤≥20% 概率 14.7%；说明当前策略仍不是“稳赚/90% 胜率”策略。
- 详见 [`docs/open-source-integration.md`](open-source-integration.md)。