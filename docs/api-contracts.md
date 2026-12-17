# 本地 API 契约（API Contracts）

- Base URL：`http://127.0.0.1:<port>`（默认 18765，Tauri 外壳动态分配），所有业务接口前缀 `/api/v1`。
- 认证：HTTP 头 `X-API-Token: <token>`；WebSocket 用查询参数 `?token=<token>`。令牌来自 `<data_dir>/runtime.json`（每次启动更换），Tauri 外壳下由 Rust 生成并经环境变量注入。
- 响应信封（全部 REST）：

```json
{ "success": true, "data": { }, "error": null, "request_id": "uuid", "server_time": "2026-12-16T10:00:00.000Z" }
```

错误信封：`{ "success": false, "data": null, "error": { "code": "VALIDATION_ERROR", "message": "…", "details": {} }, "request_id": "…" }`。
常见错误码：`UNAUTHORIZED (401)`、`VALIDATION_ERROR (422)`、`NOT_FOUND (404)`、`CONFLICT (409)`、`RISK_CONDITIONS_UNMET (409)`、`LIVE_DISABLED (403)`、`TIMEOUT / NETWORK_ERROR (0, 前端)`、`INTERNAL_ERROR (500)`。
所有响应带 `X-Request-Id`、`X-Content-Type-Options: nosniff`、`Referrer-Policy: no-referrer`；`/api/*` 带 `Cache-Control: no-store`。

> 接口实现与入参校验以 `services/quant/app/api/routes_*.py` 为准；本文档列出前端与冒烟脚本实际使用的契约（真实 OKX 冒烟 17/17 通过）。

## 1. 系统 `routes_system.py`

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v1/system/health` | 存活检查（需令牌） |
| GET | `/api/v1/system/version` | `{app, api, python, live_trading_enabled:false, frontend_dist_present, data_dir}` |
| GET | `/api/v1/system/status` | 全局状态：`service{status,version,started_at,pid,platform,env:"PUBLIC"}`、`okx{rest_last_ok_at,rest_last_error,request_count,ws_state,ws_shards,connected,...}`、`market{last_update_at,last_ws_message_at,scan{last_scan_at,universe,scanned,up,down,flat,elapsed_ms,anomalies,rules_version}（默认每 10 秒扫描一次）,bootstrap_done,quality[ws_state,...],focus{active_count,focus_ids,tickers,candle_channels,book_channels}}`、`risk{status,halted,...}`、`ai{provider,model,enabled,llm_configured,calls_today,...}`、`paper`、`live{live_trading_enabled:false,reason}`、`scheduler`、`bus_sequence`、`subscribers` |
| POST | `/api/v1/system/shutdown` | 请求本地服务优雅退出 |
| GET | `/api/v1/system/audit?limit=` | 审计流水 `{items:[{id,actor,action,target,before,after,created_at}]}` |
| GET | `/api/v1/system/backups` | `{items,data_dir,db_path}` |
| POST | `/api/v1/system/backup` | 创建备份 → `{name,size,items}` |
| GET / PUT | `/api/v1/system/scan-rules` | GET `{rules:{pump_pct,surge_pct,dump_pct,drop_pct,high_vol_amp_pct,med_vol_amp_pct,spread_bps,volume_spike_mult,volume_spike_high_mult,volume_min_turnover,new_listing_days,cooldown_sec}}`；PUT body 为规则字典（支持部分字段），校验 `surge_pct < pump_pct` 等，写入审计 |
| GET / PUT | `/api/v1/system/monitor-config` | `{watch_timeframes,candidate_timeframes,supported_bars,scan_interval_sec}`；PUT 更新并同步 WS 订阅 |

## 2. 行情 `routes_market.py`

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v1/market/instruments` | 品种目录（可按 `inst_type` 过滤） |
| POST | `/api/v1/market/instruments/refresh` | 从 OKX 公共 REST 重新同步品种目录 |
| GET | `/api/v1/market/tickers` | 参数 `page,page_size,inst_type,search,sort_by(turnover|change|last|spread|inst_id|amplitude),sort_dir,tag,watchlist_only` → `{items,total,page,page_size,scan,as_of}` |
| GET | `/api/v1/market/tickers/{inst_id}` | 单品种实时 ticker（含派生字段） |
| GET | `/api/v1/market/candles` | 参数 `inst_id,bar,limit,closed_only` → `{inst_id,bar,count,candles:[{ts,time,open,high,low,close,volume,volume_ccy,volume_quote,confirm}]}`；同时订阅该品种 WS 时未收盘蜡烛由 `market.candle.updated` 实时替换 |
| GET | `/api/v1/market/orderbook/{inst_id}` | 盘口（品种处于自选/候选或页面 focus 订阅 books5 时返回真实盘口，否则明确标记未订阅） |
| POST | `/api/v1/market/focus` | 页面关注注册（TTL 10–120s，建议 45s + 10s 心跳）：body `{client_id, ticker_inst_ids[≤200], candle_inst_id?, candle_bars?[≤8], books_inst_ids?[≤30], ttl_sec}`；立即 `sync_subscriptions` 建立 OKX WS 订阅并返回 `{focus_id,expires_in_sec,tickers,candles,books,sync{...},focus{active_count,...}}`；未知品种 404，非法周期 422 |
| DELETE | `/api/v1/market/focus/{focus_id}` | 释放页面关注订阅 → `{removed,focus_id}` |
| GET | `/api/v1/market/health` | 行情质量/WS 状态 |
| GET / POST | `/api/v1/market/watchlist` | GET `{items}`；POST 新增品种 |
| PUT / DELETE | `/api/v1/market/watchlist/{inst_id}` | PUT 更新（备注/标签/周期等）；DELETE → `{removed}` |
| GET | `/api/v1/market/watchlist/export?format=` | `{format,content,count}`（JSON / CSV 文本） |
| POST | `/api/v1/market/watchlist/import` | body `{items|content,format,mode:"merge"|"replace"}` → `{added,skipped,invalid,total}` |
| GET | `/api/v1/market/anomalies` | 异动事件列表（标签枚举见 §7） |

## 3. 分析 / AI `routes_analysis.py`

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v1/analysis/market-state` | `{scan,distribution{up,down,flat},references[],candidates[],top_gainers[],top_losers[],anomalies_recent[],latest_ai_summary,strategies{running,paused,total},paper_today_pnl,paper_equity,paper_unrealized,risk,watchlist_count,universe_count,ws}` |
| GET | `/api/v1/analysis/instruments/{inst_id}?tf=` | 单品种分析：`inst_id,instrument,ticker{...,derived},stale,features{tf:{version,bars,as_of_ts,as_of,close,ema20,ema50,ema200,rsi14,macd,macd_signal,macd_hist,atr14,atr_pct,bb_upper,bb_mid,bb_lower,bb_width_pct,bb_percent_b,vol_mean20,rel_volume,roc12,momentum10,adx14,plus_di,minus_di,regime{state,...}}},multi_timeframe_summary,orderbook{...},anomalies[],signals_conflict,paper_positions[],candidate`。`tf` 省略时返回 15m/1H/4H/1D 全部 4 个周期 |
| GET | `/api/v1/analysis/anomalies` | 异动列表（可按时间/品种过滤） |
| POST | `/api/v1/analysis/scan` | 立即触发一次全市场 L1 扫描 |
| GET | `/api/v1/analysis/ai/status` | `{enabled,provider,model,available_providers,llm_configured,mode_note,daily_max_calls,calls_today,cost_today_usd,daily_budget_usd,last_report_at,ai_can_trade:false,ai_can_modify_risk:false}` |
| POST | `/api/v1/analysis/ai/run` | body `{report_type, inst_id?, strategy_id?, force?}`；`report_type ∈ market_summary|instrument_analysis|strategy_review|trade_review|daily|weekly` |
| GET | `/api/v1/analysis/ai/reports?limit=` | 历史报告列表 |
| GET | `/api/v1/analysis/ai/reports/{report_id}` | 报告详情 |

## 4. 策略 `routes_strategies.py`

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v1/strategies` | `{items,execution_mode:"RESEARCH_AND_PAPER_ONLY",live_allowed:false}`；内置 4 策略：`trend_following / breakout / mean_reversion / momentum` |
| GET | `/api/v1/strategies/{id}` | `meta + state{strategy_id,status,timeframe,inst_ids,active_version_id,active_version,config,code_hash,updated_at} + versions[] + param_schema[{name,type,min,max,label}]` |
| PUT | `/api/v1/strategies/{id}/config` | body `{config,timeframe?,inst_ids?}` → 返回新 state（生成不可变版本） |
| POST | `/api/v1/strategies/{id}/start` / `pause` | 启停（`start` 附 `execution_mode/note`，仅研究+模拟盘） |
| GET | `/api/v1/strategies/{id}/signals` | 信号列表 `{items}` |
| GET | `/api/v1/strategies/{id}/performance` | `{strategy_id,state,signals{total,active,expired,last_24h,long,short},paper,note}` |
| POST | `/api/v1/strategies/{id}/evaluate` | body `{inst_id,timeframe,persist}` → 实时评估信号 `{signal_id,strategy_id,strategy_version,inst_id,inst_type,timeframe,direction,signal_type,created_at,valid_until,entry_reference,stop_reference,take_profit_reference,evidence,risk_tags,explanation}` |
| POST | `/api/v1/strategies/{id}/optimize` | 参数优化（只给建议不改配置）：body `{inst_id,bar?,bars?,objective?,min_trades?,max_evals?,train_ratio?,seed?,min_oos_trades?,space?,initial_capital?,fee_rate_taker?,slippage_bps?,spread_bps?,position_pct?,leverage?,funding_rate_8h?}`；`objective ∈ expectancy|win_rate|profit_factor|net_return_pct`，`max_evals ≤60`；返回 `{baseline,best,results[],evaluated,qualified,total_combinations,split,data,qualified_rule,note,...}`，`qualified` 要求全样本交易数≥`min_trades`且净收益>0，`robust` 另需样本外≥`min_oos_trades`笔且净收益>0 |

## 5. 回测 `routes_backtests.py`

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v1/backtests` | `{items:[{...run,summary?}]}`（最新在前） |
| POST | `/api/v1/backtests` | body `{strategy_id,inst_id,bar,bars,initial_capital,leverage(≤5，SPOT=1),slippage_bps,fee_rate_taker,spread_bps,position_pct,funding_rate_8h,analyze,walk_forward,start,end,config,param_grid}` → `{backtest_id,status:"queued"}` |
| GET | `/api/v1/backtests/{id}` | `{run:{backtest_id,...,status,progress,error,config,params}, report:{strategy_id,strategy_version,config,params,data{inst_id,inst_type,bar,bars,start_ts,end_ts,start,end},metrics{net_return_pct,max_drawdown_pct,profit_factor,win_rate_pct,sharpe,sortino,total_fees,total_funding,total_slippage,buy_hold_return_pct,trades,expectancy,avg_win,avg_loss,payoff_ratio,largest_win,largest_loss,exposure_pct,avg_holding_bars,monthly_returns_pct,by_regime,...},splits{in_sample,validation,out_of_sample},walk_forward,stress{assumption,metrics},sensitivity[],quality_gates{passed,items,note},execution_audit{violations,checked},lookahead{passed,checks[]},skipped_entries,elapsed_ms}}` |
| POST | `/api/v1/backtests/{id}/cancel` | 取消 queued/running 回测 |
| GET | `/api/v1/backtests/{id}/trades` | 逐笔交易 `{items:[{trade_id,direction,entry_time,entry_price,exit_time,exit_price,qty,notional_entry,fee_entry,fee_exit,funding,slippage_cost,pnl,pnl_pct,exit_reason,bars_held,entry_regime,...}]}` |
| GET | `/api/v1/backtests/{id}/equity` | 权益曲线 `{items:[{ts,equity,cash,position,close,funding_rate_8h}]}` |
| GET | `/api/v1/backtests/{id}/export?format=json|csv|html` | `{format,filename,content}` |
| GET | `/api/v1/backtests/{id}/monte-carlo?simulations=1000&method=bootstrap&seed=42&ruin_dd_pct=20` | 交易序列压力测试：`method ∈ bootstrap|shuffle`，`simulations ≤5000`；返回 `{trades,simulations,method,seed,ruin_dd_pct,actual{final_return_pct,max_drawdown_pct},prob_profit_pct,prob_ruin_pct,final_return_pct{p5,p25,p50,mean,p75,p95,min,max},max_drawdown_pct{p50,p95,worst},final_equity{...},histogram[],note}`；仅重排/重采样历史逐笔净盈亏，不重算仓位与手续费 |

`quality_gates.items` 固定 7 项：`oos_net_return_positive`、`oos_profit_factor_gt_1_2`、`max_drawdown_within_15pct`、`oos_trades_at_least_100`、`lookahead_passed`、`fees_slippage_included`、`stress_net_return_positive`（观察门槛，不代表未来收益）。

## 6. 模拟盘 / 风控 / 实盘审批

### 6.1 `routes_paper.py`

| 方法 | 路径 | 说明 |
|---|---|---|
| GET / POST | `/api/v1/paper/accounts` | 列出 / 创建虚拟账户（初始资金、名称、策略标识） |
| GET | `/api/v1/paper/performance` | `{env:"LOCAL_PAPER",summary{total_initial,total_equity,total_balance,total_unrealized,total_realized,total_fees,total_return_pct,open_positions,accounts,fills},accounts[{id,name,strategy_id,initial_balance,balance,equity,unrealized_pnl,return_pct,currency,created_at,positions}],strategies,engine}` |
| GET | `/api/v1/paper/positions` | 当前持仓 `{items:[{id,account_id,strategy_id,inst_id,side,size,entry_price,margin,stop_loss?,take_profit?,mark_price,unrealized_pnl,unrealized_pct}]}` |
| GET | `/api/v1/paper/orders` | 委托 `{items:[{id,account_id,client_order_id,strategy_id,signal_id,inst_id,inst_type,side,ord_type,price,size,notional,status,reduce_only,reason,created_at,updated_at,env}]}` |
| GET | `/api/v1/paper/fills` | 成交 `{items:[{id,order_id,account_id,fill_price,fill_size,fee,fee_ccy,liquidity,realized_pnl,cash_delta,note,ts,env}]}` |
| POST | `/api/v1/paper/engine/pause` / `start` | 暂停 / 恢复模拟引擎 |
| POST | `/api/v1/paper/positions/{id}/close` | 按市价平仓 |
| GET | `/api/v1/okx-demo/status` | `{okx_demo:{env:"OKX_DEMO",connected,key_fingerprint,order_placement_enabled:false,...},local_paper}` |
| POST | `/api/v1/okx-demo/connect` | 仅接受模拟盘 API Key；提交实盘 key → 422 `VALIDATION_ERROR`；本版本仅保存内存指纹用于展示，**不下单** |

### 6.2 `routes_risk.py` — 风控（scope=PAPER_ONLY）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v1/risk/status` | `{status:"NORMAL"|"RISK_HALTED",halted,halt_reason,halted_at,halted_by,rules_version:"risk-rules-v1",scope:"PAPER_ONLY",equity,day,day_start_equity,day_pnl_pct,daily_loss_limit_pct,max_drawdown_pct,max_drawdown_alert_pct,consecutive_losses,max_consecutive_losses,risk_per_trade_pct,max_position_pct,open_positions,max_concurrent_positions,evaluated_at}` |
| GET / PUT | `/api/v1/risk/rules` | `{rules_version,rules:{risk_per_trade_pct:0.5,daily_loss_limit_pct:1.5,max_consecutive_losses:3,max_drawdown_alert_pct:8.0,max_concurrent_positions:1,max_ticker_age_sec:30,max_spread_bps:50,min_turnover_24h:100000,max_position_pct:25,default_leverage:1,max_leverage:2,paper_fee_rate:0.0005,paper_slippage_bps:5,allow_short_swap:true,funding_rate_8h:0.0001},scope,live_rules_editable:false}`；PUT 支持部分更新并写审计 |
| GET | `/api/v1/risk/alerts` | 风险事件 `{items:[{id,level,rule_id,message,payload,created_at}]}` |
| POST | `/api/v1/risk/halt` | body `{reason?}` 手动全局熔断 |
| POST | `/api/v1/risk/resume` | 条件不满足返回 409 `RISK_CONDITIONS_UNMET`，`details.blockers[]` 列出原因 |

### 6.3 `/api/v1/live/*` — 实盘逐笔人工审批（首期硬关闭）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/v1/live/status` | `{live_trading_enabled:false,live_enabled:false,authorized:false,hard_switch:"LIVE_TRADING_ENABLED=false",reason,requires_per_order_manual_confirm:true,ai_can_approve:false,scheduled_tasks_can_approve:false,withdraw_supported:false,api_permissions_required_when_enabled,api_permissions_forbidden,proposals_pending}` |
| GET / POST | `/api/v1/live/proposals` | POST body `{inst_id,side:"BUY"|"SELL",ord_type:"limit"|"market",price>0,size>0,strategy_id?,...}` → 只读提案 `{proposal_id, ..., sheet, status:"PENDING"}`（不发送任何订单） |
| GET | `/api/v1/live/proposals/{pid}` | 提案详情 |
| POST | `/api/v1/live/proposals/{pid}/approve` | **恒定返回 403 `LIVE_DISABLED`**，并写入审计 `live.approve_rejected` |
| POST | `/api/v1/live/proposals/{pid}/reject` | body `{reason}` → 状态改为 `REJECTED` |

## 7. 流式事件 `routes_stream.py`

- WebSocket：`ws://127.0.0.1:<port>/api/v1/stream?token=<token>`
- 连接后推送 `hello`（含 `system.status` 快照）；客户端发送 `ping` 得到 `pong`；业务事件包括扫描完成、异动、ticker 更新、策略信号、模拟盘成交、风控状态变化、AI 报告生成等（`bus` 序号单调递增）。
- 行情实时事件（2026-12-17 新增/完善，均按频道节流，缓存仍逐条更新）：
  - `market.ticker.updated`：`{inst_id,inst_type,last,bid_px,ask_px,open_24h,high_24h,low_24h,change_24h_pct,amplitude_pct,turnover_24h,spread_bps,ts,source:"ws",received_at}`，每个品种最多约 3 条/秒；
  - `market.candle.updated`：`{inst_id,bar,ts,time,open,high,low,close,volume,volume_ccy,volume_quote,confirm}`，未收盘与已收盘推送都会发，前端按 `inst_id+bar` 增量更新最后一根 K 线；
  - `market.candle.closed`：`confirm=1` 的 K 线收盘事件（同时触发策略引擎）；
  - `market.books.updated`：`{inst_id,ts,bids,asks,imbalance,received_at}`，盘口事件最多约 3 条/秒，`imbalance` 为完整盘口不平衡度对象；
  - `market.scan.completed`：每 10 秒全市场 L1 扫描完成后发布，页面据此刷新涨跌分布/异动/候选/排行。
- 实时订阅范围：自选全部品种（tickers + 多周期 K 线）、前 30 个 L3 候选（tickers + 15m/1H + books5）、以及前端页面通过 `/api/v1/market/focus` 注册的可见品种/K 线/盘口；所有可见数据实时推送，全市场 1000+ 品种由 10 秒 L1 REST 快照覆盖，不把全市场频道灌入浏览器。
- HTTP 轮询兜底：前端 `session store` 每 10s 请求 `/api/v1/system/status`，WS 断开自动重连；各行情页同时有 15–30s 低频快照兜底，防止事件丢失。

## 8. 枚举与命名

- 异动标签：`PRICE_PUMP`（≥ pump_pct，HIGH）、`PRICE_SURGE`（≥ surge_pct，MEDIUM）、`PRICE_DUMP`、`PRICE_DROP`、`VOLUME_SPIKE`、`HIGH_VOLATILITY`、`SPREAD_WIDE`、`NEW_LISTING`。扫描规则版本 `l1-scan-v1`。
- 策略状态：`RUNNING / PAUSED`；信号类型：`NO_TRADE / LONG_ENTRY / SHORT_ENTRY / EXIT ...`；执行模式恒为 `RESEARCH_AND_PAPER_ONLY`（`live_allowed=false`）。
- 回测状态：`queued / running / completed / failed / cancelled`。
- 模拟盘环境：`LOCAL_PAPER / OKX_DEMO`；实盘环境 `LIVE` 在首期不可用。

## 9. 冒烟验证结果（2026-12-16 / 实时同步补充 2026-12-17）

`scripts/smoke_okx.py` 对真实本地服务 + 真实 OKX 公开行情执行 17 项检查，全部通过并写入 `data/smoke_report.json`：

品种目录（1048：SPOT 493 / SWAP 555）、BTC-USDT ticker、K 线 120 根、全市场扫描（约 0.4–2s）、策略评估、AI 规则报告、真实 K 线回测（504 根 1H，15 笔，净收益 +3.90%，回撤 9.11%，门槛未通过）、模拟盘账户、风控状态、`live approve → 403 LIVE_DISABLED`、reject、WS hello/ping-pong、`/analysis/instruments` 等。

实时同步验证（2026-12-17）：`pytest` **110 passed**；`node scripts/realtime_sync_smoke.mjs`（Edge headless 1600×1000）真实页面验证：详情页最新价 0.9s 内变化、K 线未收盘收盘价 0.6s 内同步、盘口买一/不平衡度实时更新；自选首行 2.5s 内变化；市场总览成交额排行 2.5s 内变化；全市场扫描首行 2.8s 内变化；浏览器控制台 0 错误。后端流式事件 7s 采样（聚焦 SOL-USDT）：`market.ticker.updated` 16 条、`market.candle.updated` 12 条、`market.books.updated` 14 条。