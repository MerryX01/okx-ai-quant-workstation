# 风控策略与安全边界（Risk Policy）

- 规则版本：`risk-rules-v1`（写入 `settings_kv`，每次变更写审计 `audit_events`）
- 作用域：`PAPER_ONLY`（本地模拟盘与模拟盘开仓）；实盘规则不可在前端编辑（`live_rules_editable=false`）
- 核心原则：**风控独立于策略**。策略只产生信号，能否开仓、开多大由风控引擎单独裁决；前端、AI、定时任务都不能绕过。

## 1. 默认规则（可在 `/api/v1/risk/rules` 查看，UI「风控中心」只读展示，规则更新写审计）

| 规则 | 默认值 | 含义 |
|---|---|---|
| `risk_per_trade_pct` | 0.5% | 单笔交易最大风险 = 权益 × 0.5%（按止损距离反推仓位） |
| `max_position_pct` | 25% | 单品种最大名义仓位占权益上限 |
| `max_leverage` / `default_leverage` | 2x / 1x | 模拟盘杠杆上限 2 倍，默认 1 倍 |
| `daily_loss_limit_pct` | 1.5% | 当日亏损达到 -1.5% → 触发全局熔断 `RISK_HALTED` |
| `max_consecutive_losses` | 3 | 连续亏损 3 次 → 触发熔断 |
| `max_drawdown_alert_pct` | 8% | 回撤警戒线（写入风险事件并在状态中展示） |
| `max_concurrent_positions` | 1 | 最大同时持仓数 |
| `max_ticker_age_sec` | 30s | 行情超过 30 秒未更新 → 禁止开仓（数据陈旧） |
| `max_spread_bps` | 50 bps | 价差过宽 → 禁止开仓 |
| `min_turnover_24h` | 100,000 USDT | 24h 成交额过低 → 禁止开仓 |
| `paper_fee_rate` | 0.0005 | 模拟盘 taker 手续费率 |
| `paper_slippage_bps` | 5 bps | 模拟盘滑点 |
| `allow_short_swap` | true | 永续合约允许做空；现货只允许做多 |
| `funding_rate_8h` | 0.0001 | 回测/模拟盘资金费率（8 小时） |

> 说明：上表为后端 `DEFAULT_RISK_RULES` 默认值；通过 `PUT /api/v1/risk/rules` 修改后会持久化到 `settings_kv` 并留痕，实际生效值以 `GET /api/v1/risk/rules` 返回为准。

## 2. 开仓前检查（`risk.evaluate_entry`）

引擎在模拟盘每次尝试开仓前逐条校验，任一不满足即拒绝并写入 `risk_events`（`level=WARN`）+ 审计：

1. **熔断状态**：`halted=true`（`RISK_HALTED`）→ 禁止任何新开仓。
2. **模拟引擎状态**：暂停时不开仓。
3. **行情数据质量**：ticker 缺失或 `age > max_ticker_age_sec` → 拒绝（`STALE_DATA`）。
4. **价差**：`spread_bps > max_spread_bps` → 拒绝。
5. **流动性**：`turnover_24h < min_turnover_24h` → 拒绝。
6. **并发持仓**：`open_positions >= max_concurrent_positions` → 拒绝。
7. **同品种重复**：已有同品种持仓 → 拒绝（不叠加）。
8. **方向限制**：现货不允许做空；`allow_short_swap=false` 时永续不允许做空。
9. **资金与仓位**：所需保证金 + 手续费 ≤ 可用余额；名义仓位不超过 `equity × max_position_pct`；杠杆不超过 `max_leverage`。
10. **信号有效性**：信号必须未过期、方向有效、带止损参考价。

通过后 `risk.compute_sizing` 用止损距离与 `risk_per_trade_pct` 计算数量，按品种 `lotSz/minSz` 向下取整，并受最大仓位与杠杆上限约束；再次复核后交给模拟盘撮合。

## 3. 熔断与恢复

- **自动触发**：日亏损 ≥ `daily_loss_limit_pct`、连续亏损 ≥ `max_consecutive_losses`、回撤 ≥ 警戒阈值等（由 `_check_circuit` 在权益结算后评估）。
- **手动触发**：`POST /api/v1/risk/halt {reason}`（UI 顶部与风控中心均提供「手动熔断」按钮，需二次确认）。
- **熔断动作**：状态置 `RISK_HALTED`，写入 `risk_events` 与审计，事件总线广播 `risk.state.changed`，前端状态栏变红；策略新开仓一律被拒，已有持仓仍按规则管理/可手动平仓。
- **恢复**：`POST /api/v1/risk/resume` 仅在阻断条件全部解除时允许；否则返回 409 `RISK_CONDITIONS_UNMET`，`details.blockers` 列出如“当日亏损仍触及熔断线”“连续亏损仍达上限”“回撤仍高于警戒线”等，UI 原样展示。
- **跨日**：按交易日滚动 `day_start_equity`，跨日后日内亏损计数重置；连续亏损计数在盈利平仓后清零。

## 4. 实盘交易：设计保留、硬关闭

| 项 | 现状 |
|---|---|
| 硬开关 | `app/config.py` 中 `LIVE_TRADING_ENABLED_HARD = False`，**不接受环境变量覆盖**；`/live/status` 恒返回 `live_trading_enabled:false` |
| 审批入口 | `POST /api/v1/live/proposals/{id}/approve` **恒返回 403 `LIVE_DISABLED`** 并写审计；不会初始化任何 OKX 私有客户端，不发送任何订单 |
| 提案 | 仅生成只读确认单（`sheet`）供人工审阅，落库 `live_proposals`；可 `reject` 并记录原因 |
| 谁不能批准 | AI（`ai_can_approve=false`）、定时任务（`scheduled_tasks_can_approve=false`）、前端自动重试均不可批准；必须逐笔人工确认（`requires_per_order_manual_confirm=true`） |
| 提币 | 不支持（`withdraw_supported=false`） |
| 未来开启所需 API 权限 | 仅交易权限（禁止提币权限）；提币/转账权限永久禁止 |
| OKX Demo | 仅占位：`order_placement_enabled=false`，提交实盘 key 返回 422；连接状态不伪造 |

> 任何 UI 重启、sidecar 崩溃自动重启、配置保存都不会触发实盘订单：实盘路径在代码层不存在下单实现。

## 5. AI 边界

- AI 只读研究：`/analysis/ai/status` 明确 `ai_can_trade:false`、`ai_can_modify_risk:false`。
- AI 报告包含「结论 / 风险因素 / 依据 / 失效条件」，数据来源于真实扫描、指标、回测与模拟盘；不生成下单指令。
- 外部 LLM 通过环境变量配置（`QUANT_AI_BASE_URL / QUANT_AI_MODEL / QUANT_AI_API_KEY / QUANT_AI_DAILY_BUDGET_USD`）；超过日调用上限（50 次）或预算（默认 $1）自动降级到离线规则分析师 `rule-based-v1`。
- API Key 只存在进程环境变量中，前端接口响应只返回 `llm_configured` 布尔值，不返回密钥或前缀。

## 6. 数据质量与降级

- OKX REST 错误不伪装为空数据：记录 `rest_last_error` 并在 `/system/status` 展示。
- WS 状态 `connected / reconnecting / disconnected` 在顶部状态栏实时显示；订阅按评分取前 30 候选，防止频道爆炸。
- 行情陈旧（`stale=true`）时风控拒绝开仓；AI 报告在扫描超时时标注失效条件。
- 回测若数据不足或前视检查/执行审计不通过，会在报告 `quality_gates` 中如实标记 `passed=false`，不会隐藏。

## 7. 非功能与运维安全

- 仅监听 `127.0.0.1`（`Settings.__post_init__` 强校验，配置 0.0.0.0 直接报错）。
- 所有 `/api/v1/*` 与 WS 需要会话令牌；令牌每次启动随机生成（Tauri 48 位，或 `secrets.token_urlsafe(32)`），写 `runtime.json`（尽量 chmod 0600，原子替换）。
- 令牌不写入日志、不打包进前端 JS bundle；SPA HTML 由后端运行时注入 `window.__QUANT_TOKEN__`，响应 `Cache-Control: no-store`。
- 前端不调用 OKX 私有 API，不保存 Secret/Passphrase；Tauri capabilities 不授予前端 shell / 文件系统写权限。
- 变更留痕：策略配置、风控规则、扫描规则、自选导入、AI 报告、备份、实盘审批（含被拒）均写入 `audit_events`。