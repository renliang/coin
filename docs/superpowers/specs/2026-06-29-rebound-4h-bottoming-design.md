# 4h 筑底反弹模式（rebound）设计

**日期：** 2026-06-29
**状态：** 已批准核心逻辑，待 spec 复审
**作者：** Coin Quant

## 背景

灵感来自 BASED 最近的 4h 反弹（注：BASED 不在 Binance 现货/合约，仅作形态参照；扫描盘仍是 Binance USDM 永续）。目标：新增一个 **4h 跳水筑底 + 反弹**的扫描模式，专门抓**急跌后的反转**。它与现有 fib/divergence/accumulation 并列，且**逆势**——与刚上线的 EMA 趋势门（`scanner/trend_gate.py`，只在均线多头时做多）完全解耦、互不调用。

## 设计决策（已与用户确认）

| 决策点 | 结论 |
|---|---|
| 落地形式 | **全新独立扫描模式 `rebound`**，不套趋势门 |
| 方向 | **只做多**（筑底反弹=看涨；顶部对称反转留作后续） |
| 4h 主触发 | **跳水捆绑 + 反转形态**（急跌放量砸到摆动低点 → 看涨反转 K） |
| 成交量 | **跳水放量=硬条件**；反弹 K 放量=加分（软） |
| 低周期角色 | 15m/30m/1h = **反弹启动确认门（硬条件）** |
| 启动信号 | **MSS 结构突破向上**（复用 `detect_structure_break`） |
| 确认个数 | **可配 `min_align`，默认 3 中 2** |
| 止盈 | **固定 R 倍数，默认 2R**（`tp_r` 可配） |
| 止损 | 捆绑/摆动低点 − k×ATR（k 默认 0.3） |
| 数据获取 | **只拉一份 15m**（≈1500 根≈15.6 天），本地重采样出 30m/1h/4h |

## 架构

### 新增模块

- **`scanner/timeframe.py`** — 抽出周期无关的 `resample_ohlcv(df, rule) -> pd.DataFrame`（OHLCV 聚合：open=first/high=max/low=min/close=last/volume=sum，默认 `origin="start_day"` 对齐 UTC 边界，丢弃空桶）。逻辑等同现有 `trend_gate.resample_4h`，但命名周期无关，供 rebound 与未来复用。`trend_gate` 暂不改（避免动已上线代码）。
- **`scanner/rebound_detector.py`** — 核心检测：
  - `ReboundSetup`（frozen dataclass）：`matched, direction("long"|"none"), score, entry_price, stop_loss_price, take_profit_price, capit_drop_pct, reversal_pattern, vol_spike_ratio, confirm_count, breakdown`。
  - `detect_rebound_setup(df_15m: pd.DataFrame, cfg: dict) -> ReboundSetup`：内部把 15m 重采样成 4h/1h/30m，跑三层与门 + 评分 + 进出场。
  - 私有助手：`_detect_capitulation(df_4h, cfg)`（跳水筑底+反转 K+捆绑放量）、`_rebound_confirm(frames, cfg)`（低周期 MSS + min_align）、`_score(...)`。
- 复用：`scanner/price_action.py`（`detect_pin_bar`/`detect_engulfing`/`detect_structure_break`）、`scanner/signal.py`（`calculate_atr`）、`scanner/fib_detector.py`（`volume_ratio_score`/`apply_multipliers` 评分骨架）。

### 三层与门（全部满足才 `matched=True`）

**① 4h 跳水筑底（setup）** — `_detect_capitulation(df_4h, cfg)`
- 取近 `lookback` 根 4h 窗口（默认 12 ≈ 2 天）。`recent_high` = 窗口最高 high；`capit_low` = 窗口最低 low。
- 跌幅守门：`(recent_high - capit_low)/recent_high >= drop_pct`（默认 0.12）。不满足 → `_no_match`。
- 反转 K（硬）：最后一根已收盘 4h bar 为看涨 `detect_pin_bar` 或 `detect_engulfing`（direction=bullish），且其最低价距 `capit_low` ≤ `near_low_pct`（默认 0.03，即反转 K 就发生在窗口最低处——保证是 V 反转而非反弹后追高）。无 → `_no_match`。
- **跳水放量（硬）**：跳水窗口内最大单根量 / 窗口之前 `vol_avg_period` 根均量 `>= vol_spike`（默认 2.0）。不满足 → `_no_match`。

> 设计说明：不用 `find_swing_leg`——其摆动低点需右侧 `pivot_right` 根确认，低点至少在倒数第 `pivot_right+1` 根，与"反转 K=最后一根且在低点处"的新鲜 V 反转冲突。改用 lookback 窗口度量跳水，无确认滞后。

**② 低周期反弹启动确认门（硬）** — `_rebound_confirm(frames, cfg)`
- 对 `confirm_timeframes`（默认 ["1h","30m","15m"]）各跑 `detect_structure_break`，方向 bullish 记一票。
- 票数 `>= min_align`（默认 2）→ 通过；否则 `_no_match`。
- 返回 `confirm_count` 与每周期明细写入 breakdown。

**③ 量能加分（软）**
- 反转 K 自身放量（`vol_ratio` via 现有量比打分）→ 计入评分，不作硬门。

### 进出场
- **入场** `entry`：反转 K 收盘价（`df_4h["close"].iloc[-1]`）。
- **止损** `stop`：`capit_low - k*ATR`（k=`sl_atr_mult` 默认 0.3，ATR=14 周期 4h）。
- **止盈** `take`：`entry + tp_r * (entry - stop)`（`tp_r` 默认 2.0）。
- 仅多单：`direction="long"`。

### 评分（[0,1] 加权和 × 乘子，复用 fib 评分骨架）
权重默认（`weights`，可 Optuna 调）：
- `capit` 0.35 — 跳水强度：跌幅相对 drop_pct 的超额 + 捆绑放量相对 vol_spike 的超额，归一到 [0,1]。
- `reversal` 0.30 — 反转 K 强度（pin/engulfing strength）。
- `confirm` 0.25 — 低周期确认占比 `confirm_count / len(confirm_timeframes)`。
- `vol` 0.10 — 反弹 K 放量打分（软加分）。
- 形态乘子 `pattern_mult`（pin/engulfing）缺省 1.0，结果钳到 [0,1]。

## 数据获取
- `run_rebound` 用 `fetch_klines_batch(symbols, timeframe="15m", limit=1500, delay=0.5)`（复用 Task 4 的多周期取数）。
- 检测器内部 `resample_ohlcv(df_15m, rule)` 出 4h/1h/30m；15m 用原序列。
- 单次拉取覆盖：4h≈93 根（足够近期跳水+摆动+ATR14）、1h≈375、30m≈750、15m≈1500。
- 历史不足（新币 15m 不够算 4h 摆动/ATR）→ 该币 `_no_match`，不抛异常。

## 模式接入（照 fib 的样子）
- `scanner/backtest.py`：`MODE_REBOUND = "rebound"` 加入 `VALID_MODES`；`run_backtest` 分发加 `if mode == MODE_REBOUND: return _run_rebound_backtest(...)`。
- `main.py`：新增 `run_rebound(config, signal_config, top_n, symbols_override)`（结构同 `run_fib`：取 15m → 逐币 `detect_rebound_setup` → matches → rank → signals → save_scan(mode="rebound") → results 输出）。
- CLI/optimize：`run_backtest_cli` 与 optimize 的取数分支增加 `mode == "rebound"` → `timeframe="15m", limit=1500`（与 fib 的 4h 分支并列）。
- 调度：复用现有每 4h cron（rebound 4h 节奏与之一致）；serve 是否同时跑 rebound 留待接入时决定，本期先打通 scan/backtest 手动入口。

## 回测
- `_run_rebound_backtest(klines, config)`：`klines` 为 15m 序列；用通用 `_sliding_backtest`，`detect_fn(slice_15m)` 内部重采样到 4h/1h/30m 跑 `detect_rebound_setup`。
- `min_history`/`dedup_gap` 以 **15m 根**计（默认 `min_history=384`≈4 天 15m，保证 4h 有≥24 根可算摆动/ATR；`dedup_gap=16`≈1 个 4h）。
- 逆势模式，**不套趋势门**。
- `_build_btc_bullish_map` 等不涉及。

## 配置（`config.yaml` 新增 `rebound:` 块）
```yaml
rebound:
  lookback: 12              # 跳水度量窗口（4h 根）
  drop_pct: 0.12            # 跳水窗口最小跌幅
  vol_spike: 2.0            # 捆绑放量阈值（窗口最大量/窗口前均量）
  vol_avg_period: 20        # 4h 均量回看
  near_low_pct: 0.03        # 反转 K 贴近窗口最低容差
  confirm_timeframes: ["1h", "30m", "15m"]
  min_align: 2              # 低周期 MSS 确认门槛（3 中 2）
  sl_atr_mult: 0.3
  tp_r: 2.0
  weights: {capit: 0.35, reversal: 0.30, confirm: 0.25, vol: 0.10}
  min_score: 0.6
  top_n: 20
```

## 错误处理 / 边界
- 任一周期重采样后根数不足（如 4h<摆动+ATR 所需、低周期<MSS 所需）→ 该币 `_no_match`，不抛异常。
- 重采样保持 UTC 边界对齐（与 trend_gate 一致）。
- 检测只用已收盘 15m（`fetch_klines` 已丢未收盘 bar）；重采样最后一个高周期桶可能未满，但用已收盘 15m 派生，确定性可控。
- 找不到下跌腿 / 无反转 K / 确认不足 → 静默 `_no_match`。

## 风险
1. **逆势抄底假信号多**：跳水后继续跌（接飞刀）是固有风险。三层与门（跳水放量 + 反转 K + 低周期 MSS）即为压制假信号而设；`drop_pct`/`vol_spike`/`min_align`/`tp_r` 均可回测调。
2. **15 天 4h 上下文较短**：单份 15m 只给 ~93 根 4h。对“近期跳水”足够，但若需更深结构需改双拉（已评估，暂不采用）。
3. **参数需回测标定**：默认值为先验，上线前用 `backtest --mode rebound` 校准命中量/胜率（同 fib 的 Task 8 思路）。

## 测试计划（TDD）
### 单元
- `resample_ohlcv`：15m→30m/1h/4h 边界与 OHLCV 聚合正确；跨日；空桶丢弃。
- `_detect_capitulation`：构造跳水放量+看涨 pin 贴近低点→命中；跌幅不足/无放量/反转 K 缺失/远离低点→不命中。
- `_rebound_confirm`：低周期 MSS 票数≥min_align→通过；不足→拒；某周期数据不足→不计票。
- `detect_rebound_setup`：三层全过→matched，entry/stop/take 数值正确（stop=leg.low−0.3ATR，take=entry+2R）；任一层不过→_no_match。
- 评分：加权和×乘子∈[0,1]，分项与权重一致。
### 集成
- `run_rebound`：取 15m、逐币检测、命中入 matches、mode="rebound" 落库。
- `_run_rebound_backtest`：滑窗在 15m 上、4h 边界重采样检测；不套趋势门。
- CLI/optimize：mode="rebound" 取 15m（`timeframe=="15m", limit==1500`）。
### 约定
- 合成 DataFrame，无外部 API；覆盖率 80%+。

## 落地顺序建议
1. `scanner/timeframe.py` `resample_ohlcv` + 单测。
2. `_detect_capitulation`（4h 跳水筑底+反转 K+放量）+ 单测。
3. `_rebound_confirm`（低周期 MSS + min_align）+ 单测。
4. `detect_rebound_setup` 组装 + 评分 + 进出场 + 单测。
5. `run_rebound` + mode 接入 + 集成测试。
6. `_run_rebound_backtest` + CLI/optimize 取数分支 + 测试。
7. `config.yaml` `rebound:` 块。
8. 手动：`backtest --mode rebound` 标定参数。
