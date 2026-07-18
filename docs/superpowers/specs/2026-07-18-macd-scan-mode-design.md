# MACD 选币模式（`macd`）设计

日期：2026-07-18
状态：设计已确认，待写实现计划

## 背景与目标

在现有纯扫描推荐系统（模式 `e0v1e` / `smc`）基础上，新增一个**日线趋势跟随选币模式 `macd`**，落地社媒帖子里那套"MACD 金叉 + 20 日均线纪律"的做多方法。系统不下单，只产出推荐信号（入场/生死线/止盈建议），并像现有模式一样支持回测验证胜率、`min_score` 过滤、钉钉推送。

**多头专用**（原方法只做多）。

## 信号定义

时间框架：**日线（1d）**。判定对象：最新一根**已收盘**日线。三条件同时满足才命中：

1. **零轴上刚金叉**：`dif[-1] > dea[-1]` 且 `dif[-2] <= dea[-2]`（最新根发生上穿）且 `dif[-1] > 0`（零轴之上）。
2. **站上生死线**：`close[-1] > SMA20[-1]`。
3. **当日放量**：`volume[-1] > vol_mult × SMA(volume, vol_ma_period)[-1]`，默认 `vol_mult=1.5`、`vol_ma_period=20`。

其中 MACD 采用标准参数 `fast=12 / slow=26 / signal=9`：
- `dif = EMA(close,12) − EMA(close,26)`（快线 / MACD 线）
- `dea = EMA(dif, 9)`（慢线 / 信号线）
- `hist = dif − dea`（MACD 柱；展示时可按国内习惯 ×2，逻辑判定用原值）

**BTC 全局门**：复用 `btc_gate`。门放行方向含多头（`long`/`both`）时才产出信号；`short`/`none` 则本轮不产出。

## 排序分 score ∈ [0,1]

仅用于排序与 `min_score` 过滤，各分项归一、权重与阈值写入 config：

```
vol_depth  = min(1, (volume/vol_ma − 1) / vol_depth_norm)      # 默认 vol_depth_norm=2 → 放量3倍封顶
dist_depth = min(1, (close/SMA20 − 1) / dist_norm)             # 默认 dist_norm=0.10 → 高于均线10%封顶
hist_depth = min(1, (dif − dea) / close / hist_norm)           # 默认 hist_norm=0.01（按价归一，跨币可比）
score = min(1, 0.5*vol_depth + 0.3*dist_depth + 0.2*hist_depth)
```

`min_score` 默认 0.0（三条件本身即门槛），可按回测结果调高。

## 展示点位（随信号附带，不执行）

- **入场**：最新收盘价 `close[-1]`。
- **生死线 / 止损**：`SMA20[-1]`（收盘破线次日走）。
- **止盈**：+40% 减一批、+80% 再减一批、跌破均线清仓 —— 仅作为 `breakdown` 文案提示，`tp1=0.40`、`tp2=0.80` 可配。
- `preset_tp` 字段填 `entry×(1+tp1)` 供展示（首档）。

## 回测出场模拟（`_run_macd_backtest` + `simulate_macd_exit`）

按原方法核心纪律模拟单仓单出场，统计真实胜率：

- **入场**：`entry_mask`（向量化三条件）命中的每根 bar，冷却去重（`cooldown_bars`）、BTC 门 asof 查询（防前视）。入场价 = 命中 bar 收盘价。
- **出场**：持有中，首个满足 `close[j] < SMA20[j]`（j>入场bar）的日线 → **次日开盘价出场**（`open[j+1]`；若 j 为末根则用 `close[j]`），`exit_reason="sma_break"`。
- 超过 `max_hold_bars`（默认 60 日）未破线 → `time` 出场（末根收盘）。
- 数据不足 → `no_data`，跳过。
- 分批止盈（+40/+80）**不进模拟**（单仓单出场只记一次 win/loss）；`exit_return` / `exit_reason` 为胜率口径，另附固定持有期对照，日线口径取 **3d / 7d / 14d**。

命中记录 `BacktestHit` 复用现有结构，`score` 记录真实排序分（与 e0v1e/smc 修复后一致）。

## 配置（`config.yaml` 新增段）

```yaml
macd:
  timeframe: "1d"
  macd_fast: 12
  macd_slow: 26
  macd_signal: 9
  sma_period: 20
  vol_ma_period: 20
  vol_mult: 1.5
  vol_depth_norm: 2.0
  dist_norm: 0.10
  hist_norm: 0.01
  tp1: 0.40
  tp2: 0.80
  min_score: 0.0
  top_n: 20
  hold_days: 7
  scan_bars: 400          # 日线 400 根 ≈ 13 个月，够 EMA26/SMA20 收敛
  cooldown_bars: 5        # 回测冷却去重
  max_hold_bars: 60       # 回测持仓上限（日）
```

## 集成点

- **`scanner/indicators.py`**：新增 `macd(series, fast, slow, signal) -> (dif, dea, hist)`，复用现有 `ema()`。
- **`scanner/macd_detector.py`**（新）：`DEFAULT_CFG`、`compute_macd_indicators(df, cfg)`、`entry_mask(ind, cfg) -> pd.Series[bool]`、`detect_macd(df, cfg, direction) -> MACDResult`（frozen dataclass：`matched/tag/score/entry_price/stop_loss_price/take_profit_price/signal_type/breakdown`）。`signal_type="MACD金叉"`。
- **`scanner/backtest.py`**：`MODE_MACD="macd"` 并入 `VALID_MODES`；`run_backtest` 分派；`_run_macd_backtest`；`simulate_macd_exit`（纯函数）。
- **`main.py`**：
  - `run_macd_scan(...)`（仿 `run_smc_scan`）：拉 1d K 线 → btc_gate（多头方向）→ 逐币 `detect_macd` → `rank_results` → `generate_signals` → `save_scan(mode="macd")` → 输出 `results/`。
  - scan 子命令 `--mode` 增加 `macd`；backtest 子命令已按 `VALID_MODES` 支持 `--mode macd`。
  - serve：新增 `macd_scan` cron job，**每天 08:03（Asia/Shanghai）** 触发；startup 扫描也带上 macd。
- **`tests/`**：`test_macd_detector.py`（合成 K 线：零轴上刚金叉+放量+站上SMA20 → matched；反例：零轴下金叉 / 不放量 / 破线 → 不中；score 单调性）；`test_backtest.py` 增 macd smoke（命中 + sma_break 出场 + btc_gate 拦截）。

## 非目标（YAGNI）

- 不做分批止盈的多段出场回测（单仓单出场即可衡量胜率）。
- 不做做空。
- 不改 e0v1e/smc 现有行为。
- 不引入 talib（`macd` 用纯 pandas EMA 实现，与仓库无 talib 约定一致）。

## 验收

1. `main.py scan --mode macd` 在服务器实跑产出信号（或明确 0 命中且日志合理）。
2. `main.py backtest --mode macd --days N` 跑通，输出按 `exit_reason` 分组的胜率 + 固定持有期对照，`score` 为真实分布（非写死）。
3. 新增测试全绿；e0v1e/smc 既有测试不受影响。
4. serve 每天 08:03 触发 macd 扫描，钉钉推送链路复用无报错。
