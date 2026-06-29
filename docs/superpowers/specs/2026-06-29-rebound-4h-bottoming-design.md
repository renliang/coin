# 4h 筑底反弹模式（rebound）设计 — v2 序贯 Wyckoff

**日期：** 2026-06-29
**状态：** v2 已批准核心，待 spec 复审
**作者：** Coin Quant

## 背景与数据验证

灵感来自 BASED 最近的 4h 反弹。BASED 不在 Binance（在 gateio/mexc/bybit/okx 等），仅作形态参照；扫描盘仍是 Binance USDM 永续。

用 ccxt 拉 gateio `BASED/USDT:USDT` 4h 实测（300 根，回溯到 05-10）确认了**序贯筑底结构**：

| 阶段 | 时间 | 低点 | 低点量/全均 | 性质 |
|---|---|---|---|---|
| **放量主底 climax** | 06-04 | 0.0556 | **9.73x** | 放量恐慌砸底 |
| 缩量 retest | 06-26/27 | 0.063（比 climax 高 13%） | ~0.5x | 缩量更高低（供给枯竭） |
| 反弹 | 06-28 | → 0.081 | — | +22% |

**结论**：真实结构是「**放量砸出主底 → 缩量回踩（更高低）→ 反转反弹**」（Wyckoff 卖出高潮 + 二次测试）。climax 与 retest 可隔数日/数周（BASED 隔 22 天）。本设计据此而建，**放量(climax) 与 缩量(retest) 都要**。

## 设计决策（已与用户确认）

| 决策点 | 结论 |
|---|---|
| 落地形式 | 全新独立扫描模式 `rebound`，逆势，**不套** EMA 趋势门 |
| 方向 | 只做多 |
| 底部结构 | **序贯**：放量主底 climax → 缩量 retest（更高低，跨多天/周）→ 反转 K |
| 放量(climax) | **硬门**：climax 低点那根量 ≥ `vol_spike`×基线（默认 2.0） |
| 缩量(retest) | **硬门**：retest 段均量 ≤ `dryup_ratio`×基线（默认 0.7） |
| retest 位置 | 在 climax_low 上方一个 band 内（允许小幅 spring 下穿）：`climax_low×(1-spring_pct) ≤ retest_low ≤ climax_low×(1+retest_band)`（默认 spring 0.03 / band 0.25） |
| 反转 K | 最后一根 4h 看涨 pin/engulfing，贴近 retest 低点 |
| 低周期门 | 15m/30m/1h MSS 向上，`min_align` 默认 2/3 —— **入场时机过滤** |
| 止盈/止损 | 2R（`tp_r`）/ retest_low − k×ATR |
| 数据 | **4h 原生 720 根（120 天）** + **15m 1500 根（15.5 天）** 两份 |
| 回测拆分 | 4h 序贯结构在 4h 原生上**完整回测**；15m 门为 **live 择时增强**，回测默认不套 |

## 架构

### 新增模块
- **`scanner/timeframe.py`** — `resample_ohlcv(df, rule)`（周期无关 OHLCV 聚合，origin 默认 start_day 对齐 UTC，空桶丢弃）+ `TF_RULE` 标签映射。用于把 15m 重采样成 30m/1h（供低周期门）。
- **`scanner/rebound_detector.py`**：
  - `ReboundSetup`（frozen dataclass）：`matched, direction("long"|"none"), score, entry_price, stop_loss_price, take_profit_price, climax_low, retest_low, drop_pct, climax_vol_ratio, retest_vol_ratio, reversal_pattern, confirm_count, breakdown`。
  - `_Base`（私有 frozen dataclass）：`climax_low, retest_low, drop_pct, climax_vol_ratio, retest_vol_ratio, pattern, pa_strength`。
  - `_detect_wyckoff_base(df_4h, cfg) -> _Base | None`：4h 三段硬门（放量 climax + 缩量 retest + 反转 K）。
  - `_rebound_confirm(df_15m, cfg) -> (count, detail)`：低周期 MSS 计票。
  - `detect_rebound_setup(df_4h, df_15m=None, cfg=None) -> ReboundSetup`：组装 + 评分 + 进出场。`df_15m=None` 时跳过低周期门（回测路径）。
- 复用：`price_action`（pin/engulfing/MSS）、`signal.calculate_atr`、`fib_detector`（`volume_ratio_score`/`apply_multipliers`）。

### 4h 三段硬门 — `_detect_wyckoff_base(df_4h, cfg)`
取最近 `climax_lookback`（默认 120 根 4h≈20 天）根为分析窗，`baseline = 窗内均量`：
1. **切分**：climax 段 = 窗内除最近 `retest_window`（默认 12 根）根；retest 段 = 最近 `retest_window` 根。
2. **放量主底 climax（硬）**：climax 段最低 low 的那根 = `climax_low`，其量 / baseline ≥ `vol_spike`。否则 None。
3. **跌幅守门**：`(climax 段最高 high − climax_low)/最高 high ≥ drop_pct`（默认 0.10）。否则 None。
4. **缩量 retest（硬）**：`retest_low = retest 段最低 low`；位置 `climax_low×(1−spring_pct) ≤ retest_low ≤ climax_low×(1+retest_band)`；且 `retest 段均量 / baseline ≤ dryup_ratio`。任一不满足 → None。
5. **反转 K（硬）**：最后一根 4h 为看涨 `detect_pin_bar`/`detect_engulfing`，且其最低价距 `retest_low ≤ near_low_pct`（默认 0.03）。否则 None。

### 低周期 MSS 确认门 — `_rebound_confirm(df_15m, cfg)`
对 `confirm_timeframes`（默认 ["1h","30m","15m"]，15m 用原序列、其余 `resample_ohlcv`）各跑 `detect_structure_break`，bullish 计一票；返回 `(count, detail)`。门槛 `min_align`（默认 2）在 `detect_rebound_setup` 里比较。

### 进出场
- **入场** `entry` = 反转 K 收盘 `df_4h["close"].iloc[-1]`。
- **止损** `stop` = `retest_low − sl_atr_mult×ATR`（ATR=14 周期 4h，默认 k=0.3）。
- **止盈** `take` = `entry + tp_r×(entry − stop)`（默认 2.0）。
- `direction="long"`。

### 评分（[0,1] 加权和 × 乘子，复用 fib 骨架）
- `capit`（默认 0.30）：放量强度 = `min(1, climax_vol_ratio/(2×vol_spike))` 与跌幅 `min(1, drop_pct/(2×drop_thr))` 各半。
- `dryup`（默认 0.20）：缩量强度 = `min(1, (dryup_ratio−retest_vol_ratio)/dryup_ratio)` 钳到 [0,1]（越枯竭越高）。
- `reversal`（默认 0.25）：反转 K strength。
- `confirm`（默认 0.25）：`confirm_count / len(confirm_timeframes)`（`df_15m=None` 时记 0）。
- 形态乘子 `pattern_mult`（pin/engulfing）缺省 1.0，结果钳 [0,1]。

## 数据获取
- **`run_rebound`（live）**：`fetch_klines_batch(symbols, timeframe="4h", limit=720)` 与 `fetch_klines_batch(symbols, timeframe="15m", limit=1500)` 各一份；对两份都存在的 symbol 调 `detect_rebound_setup(df_4h, df_15m, cfg)`。
- **回测/优化**：只拉 `timeframe="4h", limit=720`；`detect_rebound_setup(slice_4h, None, cfg)` → 跳过 15m 门，回测 4h 序贯结构。
- 历史不足（4h<climax_lookback、或低周期重采样不足以判 MSS）→ 该币/该窗 `_no_match`，不抛异常。

## 模式接入（照 fib）
- `scanner/backtest.py`：`MODE_REBOUND="rebound"` 入 `VALID_MODES`；`run_backtest` 分发加 `if mode==MODE_REBOUND: return _run_rebound_backtest(klines, config)`。
- `main.py`：新增 `run_rebound`；回测/优化 CLI 取数分支加 `elif mode=="rebound": timeframe="4h", limit=720`。
- 调度：复用每 4h cron（本期先打通 scan/backtest 手动入口，serve 接入留待）。

## 回测
- `_run_rebound_backtest(klines_4h, config)`：`klines` 为 4h 序列；通用 `_sliding_backtest`，`detect_fn(slice_4h)=detect_rebound_setup(slice_4h, None, cfg)`（不套 15m 门）。
- `min_history`/`dedup_gap` 以 **4h 根**计：默认 `min_history=130`（≥climax_lookback+retest），`dedup_gap=6`。可经 `rebound.bt_min_history`/`bt_dedup_gap` 覆盖（便于测试缩小）。
- 逆势，不套趋势门；不涉及 `_build_btc_bullish_map`。

## 配置（`config.yaml` 新增 `rebound:` 块）
```yaml
rebound:
  climax_lookback: 120      # 分析窗（4h 根，≈20 天）
  retest_window: 12         # retest 段（4h 根）
  drop_pct: 0.10            # climax 段最小跌幅
  vol_spike: 2.0            # 放量主底阈值（climax 量/基线）
  dryup_ratio: 0.7          # 缩量 retest 阈值（retest 均量/基线）
  spring_pct: 0.03          # retest 允许下穿 climax_low 幅度
  retest_band: 0.25         # retest 允许高于 climax_low 幅度
  near_low_pct: 0.03        # 反转 K 贴近 retest_low 容差
  confirm_timeframes: ["1h", "30m", "15m"]
  min_align: 2              # 低周期 MSS 门槛
  sl_atr_mult: 0.3
  tp_r: 2.0
  weights: {capit: 0.30, dryup: 0.20, reversal: 0.25, confirm: 0.25}
  min_score: 0.6
  top_n: 20
```

## 错误处理 / 边界
- 4h 不足 `climax_lookback`（取可得全部）或 `len ≤ retest_window+1` → None。
- baseline≤0、climax_high≤0、retest_low≤0 → None。
- `df_15m=None` 或某低周期重采样后不足以判 MSS → 该周期不计票（回测路径 confirm_count=0、门不套）。
- 只用已收盘 K（`fetch_klines` 已丢未收盘 bar）。

## 风险
1. **逆势抄底假信号**：三段硬门（放量 climax + 缩量 retest + 反转 K）+ 低周期门即为压制假信号。参数全可回测调。
2. **形态较严、信号稀疏**：序贯结构本就少见。`vol_spike`/`dryup_ratio`/`drop_pct`/`retest_band`/`min_align` 均可调。
3. **单 climax 用单根量近似**：放量高潮有时分散多根；v2 用 climax 段最低 low 那根的量近似，必要时后续改"段内最大量"。
4. **回测不含 15m 门**：回测胜率反映 4h 结构；live 加 15m 门会进一步过滤、命中更少。上线前 `backtest --mode rebound` 标定。

## 测试计划（TDD）
### 单元
- `resample_ohlcv`：15m→30m/1h/4h 边界与聚合；跨日；空桶丢弃。
- `_detect_wyckoff_base`：
  - 放量 climax + 缩量更高低 retest + 反转 K → 命中，字段正确。
  - climax 不放量 / 跌幅不足 / retest 超出 band / retest 不缩量 / 无反转 K / 反转 K 远离 retest_low → None。
- `_rebound_confirm`：低周期 MSS 计票；下行→0。
- `detect_rebound_setup`：4h+15m 全过→matched，stop=retest_low−0.3ATR、take=entry+2R、score∈[0,1]；`df_15m=None`→跳过门仍可命中（confirm_score=0）；任一 4h 段不过→_no_match。
### 集成
- `run_rebound`：拉 4h+15m 两份、对交集 symbol 检测、mode="rebound" 落库。
- `_run_rebound_backtest`：4h 滑窗、不套 15m 门。
- CLI/optimize：mode="rebound" 取 4h（`timeframe=="4h", limit==720`）。
### 约定
- 合成 DataFrame，无外部 API；覆盖率 80%+。

## 落地顺序
1. `resample_ohlcv` + 单测。
2. `_detect_wyckoff_base`（4h 三段门）+ 单测。
3. `_rebound_confirm`（15m MSS 门）+ 单测。
4. `detect_rebound_setup` 组装+评分+进出场（双周期，df_15m 可空）+ 单测。
5. `run_rebound`（4h+15m 两份）+ 模式接入 + 集成测试。
6. `_run_rebound_backtest`（4h，不套门）+ CLI/optimize 4h 取数 + 测试。
7. `config.yaml` `rebound:` 块。
8. 手动：`backtest --mode rebound --days 120` 标定。
