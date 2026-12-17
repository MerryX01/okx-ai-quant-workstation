# 开源量化工具调研与合并说明（2026-12-17）

目标：参考 GitHub 上个人用户可用的开源量化工具，把适合本工作站（本地 FastAPI + Vue 3 + OKX 公开行情 + 模拟盘）且不破坏安全边界的能力合并进来，并继续遵守“不保证胜率/不保证盈利”的真实性要求。

## 1. 调研结论

以下信息来自 2026-12-16 对 GitHub 项目主页的真实抓取（star 数为当时页面显示，会随时间变化）：

| 项目 | License | 语言 | 个人用户核心能力 | 合并决策 |
|---|---|---|---|---|
| [freqtrade/freqtrade](https://github.com/freqtrade/freqtrade) | GPL-3.0 | Python | 原生 OKX 现货/永续、dry-run、backtesting、Hyperopt 参数优化、FreqAI、lookahead/recursive 分析、FreqUI、Telegram | **借鉴思路不复制代码**：合并 Hyperopt 风格的参数优化器（按目标函数搜索 + 最少交易数 + 样本内/样本外提示） |
| [jesse-ai/jesse](https://github.com/jesse-ai/jesse) | MIT | Python | 无前视偏差回测、Optuna 参数优化、Monte Carlo 交易序列/蜡烛压力测试、规则显著性检验、paper/live | **借鉴思路不复制代码**：合并 Monte Carlo 交易序列压力测试（bootstrap / shuffle） |
| [hummingbot/hummingbot](https://github.com/hummingbot/hummingbot) | Apache-2.0 | Python | 做市、DEX/CEX 套利、50+ 连接器、paper trading、CLI | 暂不合并：偏做市/高频，需要私有 API 和长期挂单，和本工具“只读公开行情 + 本地模拟盘”的边界冲突 |
| [Drakkar-Software/OctoBot](https://github.com/Drakkar-Software/OctoBot) | GPL-3.0 | Python/JS | Web UI、Grid/DCA、TradingView webhook、AI 连接器、paper trading、内置回测 | 暂不合并：Grid/DCA 需要真实资金管理与交易所私有下单；webhook 增加外部触发面；GPL-3.0 不复制源码 |

许可证处理：Freqtrade / OctoBot 为 GPL-3.0，Hummingbot 为 Apache-2.0，Jesse 为 MIT；本轮**没有复制或引入任何第三方代码/依赖**，只借鉴公开产品功能并用本项目代码重写，因此不改变本项目原有代码的许可证状态。后续若直接复用 GPL-3.0 代码，需要单独做许可证兼容评估。

## 2. 已合并功能一：参数优化器（Freqtrade Hyperopt / Jesse Optimize 思路）

- 后端：`services/quant/app/backtest/optimizer.py`；接口：`POST /api/v1/strategies/{strategy_id}/optimize`。
- 每个候选参数都调用现有真实回测引擎 `run_backtest()`（同一份 K 线、手续费、滑点、资金费），不是拟合出来的模拟收益。
- 按 `entry_ts` 以 70%/30% 切分样本内/样本外；默认目标 `expectancy`（单笔期望），也支持 `win_rate / profit_factor / net_return_pct`。
- 每个内置策略通过 `optimize_space()` 暴露少量关键参数候选空间（最多 6 参数 × 12 值，最多评估 60 组，默认 16 组）；最多 60 次评估以保证本地交互速度。
- **硬性盈利规则**：`qualified` 要求全样本交易数 ≥ `min_trades` 且全样本净收益 > 0；`robust` 另外要求样本外交易数 ≥ `min_oos_trades` 且样本外净收益 > 0。即使目标是 `win_rate`，高胜率但净亏损的候选也不算达标，并会提示“目标值不等于实际盈利”。
- 只返回建议和候选配置，前端“载入到编辑器”只回填表单，仍需用户手动“保存为新版本”，不会自动改正在运行的策略。
- 前端：策略实验室新增“参数优化”标签页（表单、候选空间、基线/最优卡片、Top 10 表格、警告与样本外提示）。

实测（服务重启后真实 API）：`trend_following` + `BTC-USDT-SWAP 1H 500根` + 16 次评估约 4 秒，返回 36 种组合中的 16 个评估结果；模型给出最优候选的同时如实提示样本外目标为负、疑似过拟合。`objective=win_rate` 12 次评估中 9 个“全样本盈利”候选达标、3 个高胜率但净亏损候选被排除。

## 3. 已合并功能二：Monte Carlo 交易序列压力测试（Jesse Monte Carlo 思路）

- 后端：`services/quant/app/backtest/montecarlo.py`；接口：`GET /api/v1/backtests/{backtest_id}/monte-carlo?simulations=1000&method=bootstrap&seed=42&ruin_dd_pct=20`。
- 两种方法：
  - `bootstrap`：对历史逐笔净盈亏做有放回重采样，模拟“同样的交易能力在不同运气下”的收益分布；
  - `shuffle`：只打乱交易顺序，收益终值不变，用来估计最大回撤对交易顺序的敏感度。
- 输出：正收益概率、回撤 ≥ `ruin_dd_pct` 的概率、最终收益分位数（P5/P25/P50/均值/P75/P95/最小/最大）、最大回撤分位数（P50/P95/最差）、12 桶收益直方图；不重算仓位与手续费，明确标注仅供压力测试、不代表未来收益。
- 前端：回测中心报告区新增 Monte Carlo 面板（方法下拉、运行按钮、4 个统计卡片、直方图、原始回测对照）。

实测：趋势跟踪 16 笔回测 1000 次 bootstrap：正收益概率 77.9%，最终收益 P5 -16.52% / P50 +12.94% / P95 +33.70%，最大回撤 P95 26.97%，回撤≥20% 概率 14.7%；shuffle 下终值恒为 +11.00%，最差回撤 18.39%。这说明即使当前回测胜率 75%，仍有约 22% 的重采样路径亏损、约 15% 路径触发 20% 回撤，**不能用它承诺 90% 以上胜率或稳定盈利**。

## 4. 未合并项与原因

- Grid/DCA（OctoBot）：需要真实资金仓位管理与加仓状态机，现阶段会放大风险且难以用小样本验证。
- 做市/DEX 套利（Hummingbot）：需要私有 API、挂单撤销和低延迟网络，超出“公开行情研究 + 本地模拟盘”边界。
- TradingView webhook：引入外部公网触发面，和本地单用户、仅 loopback、令牌鉴权的安全模型冲突。
- AI 交易连接器（OctoBot）：本工具 AI 只读，`ai_can_trade:false`、`ai_can_modify_risk:false` 保持不变。

## 5. 本轮 Loop Engineering 发现并修复的问题

| 问题 | 发现方式 | 修复 |
|---|---|---|
| 优化接口报 `AppState object has no attribute 'candles'` | 真实 API 调用 500/校验错误 | `routes_strategies.py` 改用 `s.candle_service.sync_latest/load_range`，重启后真实 500 根 K 线优化通过 |
| 胜率目标下 66.67% 胜率、PF 0.95、净亏损 -1.19% 的候选被标记为“达标且稳健” | 真实 API 指定 `objective=win_rate` 复查 | 新增 `classify_candidate()`：达标/稳健一律以净收益 > 0 为准；目标为比率时若净亏损则附加“目标值不等于实际盈利”警告；新增回归测试 `test_candidate_qualification_requires_real_profit_not_high_win_rate` |
| 切换回测报告时快速点击 Monte Carlo 会拿旧报告 id 计算，导致趋势报告显示均值回归的 2 笔模拟结果 | Edge CDP 真实点击冒烟脚本命中 | `BacktestCenter.vue` 切换报告时清空旧交易、禁用按钮、用 `openSeq` 丢弃过期响应、并在响应返回时核对 `backtest_id`；冒烟脚本断言 16 笔趋势报告必须得到 77.9% / 原始 +11.00% |
| 优化表格列宽与结果展示 | Edge CDP 1600×1000 截图审查 | 结果卡片、表格与警告正常展示，页面控制台 0 错误 |

## 6. 验证记录（2026-12-17）

- 后端：`services/quant/.venv/Scripts/python.exe -m pytest tests -q` → **110 passed**（2026-12-17 实时同步测试补充后；此前优化器/Monte Carlo 合并时为 106 passed）。
- 前端：`npm run build` → `vue-tsc --noEmit` + Vite 构建通过（68 modules）。
- 真实点击：`node scripts/ui_click_smoke.mjs`（Edge headless CDP）：策略实验室参数优化、载入到编辑器回到配置页、回测中心 bootstrap 与 shuffle 两次运行全部通过，`CONSOLE_ERRORS: none`、`UI_CLICK_SMOKE_PASS`。
- 实测截图：`docs/screenshots/strategies_optimize.png`、`docs/screenshots/strategies_optimize_applied.png`、`docs/screenshots/backtests_montecarlo.png`、`docs/screenshots/backtests_montecarlo_shuffle.png`。
- Sidecar 重打包：`scripts/build_sidecar.ps1` 生成 `apps/desktop/src-tauri/binaries/quant-server-x86_64-pc-windows-msvc.exe`（64.9 MB）；独立端口 18768 冒烟：`frontend_dist_present=true`、新前端入口 `index-CzwgJ6ws.js` 与新 StrategyLab 懒加载资源 200、`POST /strategies/trend_following/optimize` 返回参数校验（证明路由存在）、`GET /backtests/nope/monte-carlo` 返回 NOT_FOUND（证明路由存在）、无令牌 401。
- 说明：Monte Carlo 只重排/重采样历史逐笔盈亏，不模拟滑点变化、仓位变化或黑天鹅；优化器使用单次 70/30 切分而非滚动 Walk-forward，结果仍可能过拟合。任何工具都无法保证 90% 胜率或未来盈利。