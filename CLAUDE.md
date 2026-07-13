# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Commands

```bash
# Run — subcommand style (requires proxy for Binance API access from China)
.venv/bin/python main.py scan                      # e0v1e mode (default)
.venv/bin/python main.py scan --mode smc            # SMC structure mode
.venv/bin/python main.py backtest --mode e0v1e --days 30   # exit-simulation backtest
.venv/bin/python main.py backtest --mode smc --days 120 --no-btc-gate
.venv/bin/python main.py track                      # show tracked symbols
.venv/bin/python main.py history ZIL/USDT           # single symbol history
.venv/bin/python main.py serve                      # daemon mode with scheduler
.venv/bin/python main.py stats                      # performance stats
.venv/bin/python main.py digest                     # daily markdown report
.venv/bin/python main.py levels SOL                 # S/R levels for one symbol
.venv/bin/python main.py positioning SOL            # long/short ratio structure

# Portfolio (组合管理)
.venv/bin/python main.py portfolio status            # 查看策略权重
.venv/bin/python main.py portfolio rebalance         # 手动再平衡
.venv/bin/python main.py portfolio report            # 生成绩效报告

# Test
.venv/bin/pytest tests/ -v                         # all tests
.venv/bin/pytest tests/test_e0v1e_detector.py -v   # single file

# Install
.venv/bin/pip install -r requirements.txt
```

## Architecture

Binance crypto scanner，纯扫描推荐系统（不下单）。2026-07-10 起策略全面切换为开源方案，自研策略（fib/divergence/rebound/accumulation）已删除：

- **e0v1e** — 移植自 [ssssi/freqtrade_strs](https://github.com/ssssi/freqtrade_strs) 的 E0V1E 策略（币安实盘跟单验证）。均值回归做多：`rsi_slow 下降 & rsi_fast<40 & rsi>42 & close<SMA15×0.973 & cti<0.69`。胜率来自出场结构：fastk>84 获利即走 + 跟踪止盈（+3% 启动、回撤 0.2%）+ cci 早停。原版 5m 在当前市场触发率为 0（close<SMA×0.973 与 rsi>42 互斥），默认已换 1h（条件语义不变）。
- **smc** — 基于 [joshyattridge/smart-money-concepts](https://github.com/joshyattridge/smart-money-concepts) 库（4h）。BOS/CHoCH 结构确认 + Order Block 回踩入场（entry=信号 bar 收盘价；回踩=价格从区外首次进入未击穿的 OB 区间），SL=OB 对侧，TP=RR 2，止损距离 <min_sl_dist(2.5%) 的薄止损信号过滤。⚠️ smc.ob 的 MitigatedIndex 语义是「OB 被击穿失效」（bullish: low<Bottom / bearish: high>Top），未击穿时为 0 而非 NaN——绝不能当"回踩触及"用，回踩时点需自行检测。
- **btc_gate** — NostalgiaForInfinity 式 BTC 全局保护：BTC(4h)<EMA50 或 48h 急跌 ≥6% → 禁多；EMA 上方急涨 → 禁空。

**Data pipeline (both modes):**
```
config.yaml → load_config()
  → btc_gate                     # BTC 全局方向门（NFI 思想）
  → fetch_futures_symbols()      # Binance USDM ∩ spot intersection
  → fetch_klines_batch()         # e0v1e:1h / smc:4h via ccxt (>1500 根自动分页)
  → detect_e0v1e / detect_smc    # 开源策略检测
  → rank_results() → generate_signals()  # preset entry/SL/TP 优先
  → save_scan() + results/       # SQLite + JSON/TXT output
```

**scanner/ module responsibilities:**
- `kline.py` — Binance API gateway (ccxt)。`fetch_klines` limit>1500 时自动分页。Proxy via `httpsProxy` (ccxt 4.x)。
- `indicators.py` — 纯 pandas 指标（RSI Wilder / CTI / STOCHF fastk / CCI / SMA / EMA），无 talib 依赖。
- `e0v1e_detector.py` — E0V1E 入场检测 + 排序分。`compute_e0v1e_indicators` + `entry_mask` 供扫描与向量化回测共用。
- `smc_detector.py` — SMC 结构回踩检测（扫描用逐窗版）。
- `btc_gate.py` — BTC 全局保护门。`precompute_btc_allow` 供回测逐 bar 查询（asof 语义防前视）。
- `backtest.py` — 按策略真实出场规则逐 bar 模拟（e0v1e: trailing+fastk+cci+硬止损；smc: SL/TP bracket）。统计按 exit_reason 分组，另附固定持有期对照。SMC 回测为单遍扫描（自行检测 OB 首次回踩 bar 为入场时点，回踩 bar 收盘价入场）。
- `signal.py` — `SignalConfig` + `TradeSignal`。检测器 preset_entry/sl/tp 优先，SL 超过 max_stop_loss 时收紧展示。
- `exit.py` — 通用跟踪止盈模拟纯函数（历史遗留，e0v1e 有专用版本）。
- `tracker.py` — SQLite (`scanner.db`)；`levels.py`/`positioning.py` — 单币工具命令。

**portfolio/** — CVaR 权重优化 + 风控 + QuantStats 报告（未变）。

## Key Conventions

- All exchange data flows through `scanner/kline.py` global singleton pattern (`_exchange`, `_usdm`). Call `set_proxy()` before any API use.
- ccxt 4.x uses `httpsProxy` (not the old `proxies` dict).
- 检测器返回 frozen dataclass（`E0V1EResult`/`SMCResult`），`matched=True` 表示命中。
- Scores are floats in [0, 1]，仅用于排序：e0v1e 条件本身即门槛（min_score=0）；smc min_score 默认 0.5。
- 回测胜率以出场模拟为准（`exit_return`/`exit_reason`），固定持有期仅作对照——旧系统按固定持有期评估胜率是胜率低的元凶之一。
- Tests use synthetic DataFrames (`_make_klines` helpers)。No external API calls in tests。E0V1E 触发形态：陡升(+0.6%/bar×120) + 短促急跌(5 bar -6%)。
- Config has sensible defaults in code; YAML overrides are optional per-field.
- Results output to `results/` directory as timestamped JSON + TXT pairs.

## Language

User prefers Chinese (Simplified) for all communication.
