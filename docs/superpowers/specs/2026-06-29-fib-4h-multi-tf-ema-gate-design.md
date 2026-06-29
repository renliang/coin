# Fib 模式改造：4h 主周期 + 多周期 EMA 方向门

**日期：** 2026-06-29
**状态：** 已批准，待实现
**作者：** Coin Quant

## 背景

当前 fib 模式（`scanner/fib_detector.py`）跑在**日线**上（`run_fib` 通过 `fetch_klines_batch` 拉 90 天日 K），单周期检测：摆动腿（swing leg）→ 斐波回调位 → 价格行为（pin/engulfing）+ 量 + 结构突破，交易方向由摆动腿方向决定。没有任何 EMA、也没有多周期参考。全局方向控制仅有一个 `btc_filter`（BTC 跌破 EMA 时屏蔽多单）。

目标：把主周期换到 4h，并引入**逐币多周期 EMA 趋势方向门**——价格站上所有周期均线只做多、跌破所有周期均线只做空，否则不交易。

## 设计决策（已与用户确认）

| 决策点 | 结论 |
|---|---|
| EMA 在策略中的角色 | **只做方向门（过滤层）**，保留现有 fib 入场引擎，算法一行不改 |
| "所有均线"的口径 | **每个周期一根 EMA**（跨周期趋势对齐），非单周期多 EMA 堆叠 |
| 周期集 | **4h（主）/ 8h / 12h / 日线**，日线封顶，不用周线 |
| EMA 周期 | **四周期统一 EMA25**（各自周期的 EMA25） |
| 对齐严格度 | **可配参数** `min_align`，默认 4（严格全对齐），可调松 |
| BTC 全局门 | **去掉**，由逐币多周期 EMA 门替代（BTC 自身也走同一套门） |
| 扫描频率 | **改为每 4h 一次** |
| 多周期数据来源 | 只拉一份 4h K 线，**本地重采样**出 8h/12h/日线 |

## 架构

### 不变的部分
- `scanner/fib_detector.py` 的 `detect_fib_setup` / `_detect_breakout_retrace` 检测算法**完全不动**。它已支持 `direction=long_only/short_only/both`，方向门通过这个参数注入。
- 评分、信号生成、`FibSetup` 数据结构不变。

### 新增模块 `scanner/trend_gate.py`（单一职责，高内聚）

```python
@dataclass(frozen=True)
class GateResult:
    allow: str          # "long" | "short" | "none"
    aligned_count: int  # 同向命中的周期数
    detail: dict        # 每周期 {timeframe: {"close": x, "ema": y, "above": bool}}，写入 breakdown

def resample_4h(df_4h: pd.DataFrame, rule: str) -> pd.DataFrame:
    """4h → 8h/12h/1d。OHLCV 正确聚合：
       open=first, high=max, low=min, close=last, volume=sum。
       需对齐 Binance UTC 边界（8h: 00/08/16；12h: 00/12；1d: 00）。
       保留最后一根未收盘 bar（其 running close = 最新价），趋势门用最新价比较。"""

def ema_alignment(df_4h: pd.DataFrame, cfg: dict) -> GateResult:
    """对 timeframes（默认 4h/8h/12h/1d）各算 EMA(ema_period=25)，
       比较该周期最新收盘 vs 其 EMA：
         全部在上 → 候选 long；全部在下 → 候选 short。
       同向命中数 >= min_align（默认=len(timeframes)=4）则放行该方向；
       否则 allow="none"。
       某周期历史不足以稳定算 EMA25 → 该周期判为不满足；
       严格模式下自然导致 allow="none"（保守跳过）。"""
```

设计要点：
- 8h/12h/日线全部由这一份 4h 重采样得到，**只拉一次 4h**，API 压力几乎不增加。
- 比较用各周期"最新收盘"（含未收盘 bar 的 running close = 最新价），保证实时性。
- `detail` 写进 `FibSetup.breakdown` / 信号，供晨报展示"4h↑ 8h↑ 12h↑ 1d↑"之类的明细。

## 数据流改动

### `run_fib`（main.py）
1. `fetch_klines_batch(symbols, timeframe="4h", limit≈720)` 取代日线 90 天。
2. 逐币先过 `ema_alignment`：
   - `allow == "none"` → skip。
   - 否则用 gate 方向调 `detect_fib_setup(df_4h, direction="long_only"/"short_only", cfg=fib_cfg)`。
3. **删除 `btc_filter` 分支**（含 `btc_ema` 读取与逆势屏蔽逻辑）。
4. gate 明细并入 `score_breakdown`。

### `fetch_klines_batch`（scanner/kline.py）
- 新增 `timeframe: str = "1d"` 参数（当前写死 `"1d"`），向下传给 `fetch_klines`/底层 `fetch_ohlcv`。
- 改用 bar 数（`limit`）而非 `days` 控制深度，或保留 `days` 同时支持 `timeframe`——实现时择一，确保能取到约 720 根 4h（≈120 天）。

## 回测 / 优化迁移

### `_run_fib_backtest`（scanner/backtest.py）
- 回测拉 4h 历史。`_sliding_backtest` 在 4h bar 上滑窗。
- **替换 BTC 门那段**（行 306-318）：每个滑窗内对 `slice_df` 调 `ema_alignment`，`allow=="none"` 或方向不符的命中一律丢弃。这样优化结果才反映真实方向门。
- `min_history` / `dedup_gap` 语义从"天"变为"4h 根"，需相应放大（例：原 `dedup_gap=10` 天 → 视情况换算/重设）。

### Optuna（scanner/optimize/fib_optimizer.py）
- 可选：把 `ema_period`、`min_align` 纳入搜索空间。
- **上线前必须用 4h 数据重跑 Optuna**（见风险）。

## 调度

- serve 模式 cron 从每日触发改为**每 4h 触发**一次（扫描 + fib top N 下单 + 晚报）。
- 下单 / 晚报逻辑适配 4h 节奏（信号时效从"天"变"4h"）。

## 配置（`config.yaml` 的 `fib` 块）

```yaml
fib:
  trend_gate:
    enabled: true
    source_timeframe: "4h"
    timeframes: ["4h", "8h", "12h", "1d"]
    ema_period: 25
    min_align: 4        # = len(timeframes) 严格全对齐；调小 = 容忍大级别滞后一拍
  # btc_filter / btc_ema  → 废弃删除
```

默认值在代码内有 sensible defaults，YAML 可逐字段覆盖（沿用现有约定）。

## 错误处理 / 边界

- **历史不足**：新币 4h 根数不够算日线 EMA25 → 该周期判"不满足"，严格门下 `allow="none"`，保守跳过。不抛异常。
- **重采样边界**：必须对齐 Binance UTC K 线边界，否则 8h/12h/1d 聚合错位。最后一根未收盘 bar 保留（趋势门要最新价）。
- **gate 禁用**：`trend_gate.enabled=false` 时退化为旧行为（不加方向门，方向沿用 `fib.direction`），便于灰度与回归对比。

## 风险

1. **检测参数需重调（最大不确定项）**：`min_swing_pct=0.10`、`pivot_left/right=5` 是按日线调的；4h 上 10% 摆动更少见，信号可能骤减。算法结构不变，但**上线前必须用 4h 数据重跑 Optuna 并回测**，确认命中量与胜率。
2. **严格全对齐信号稀疏**：4 周期全对齐本就少，叠加 fib 形态更少。`min_align` 可调松（如 3）兜底。
3. **4h 数据量**：~720 根/币 × 数百币，单次 fetch（Binance limit≤1500 一次够），可控。

## 测试计划（TDD）

### 单元
- `resample_4h`：构造 4h 合成序列，验证 8h/12h/1d 的 OHLCV 聚合与边界对齐正确；未收盘 bar 保留。
- `ema_alignment`：
  - 全周期收盘在 EMA 上 → `allow="long"`。
  - 全周期收盘在 EMA 下 → `allow="short"`。
  - 混乱 → `allow="none"`。
  - `min_align` 容忍（5 中 4 等价场景）按阈值放行。
  - 某周期历史不足 → 保守 `none`。

### 集成
- `run_fib`：gate 正确约束方向调 `detect_fib_setup`；`allow="none"` 的币被 skip；删除 BTC 门后无回归。
- `_run_fib_backtest`：滑窗内方向门生效，方向不符命中被丢；BTC 门移除不破坏既有 hit 结构。

### 约定
- 测试用合成 DataFrame（`_make_klines` 风格），无外部 API 调用。
- 覆盖率目标 80%+。

## 落地顺序建议

1. `scanner/trend_gate.py` + 单测（纯函数，先行 TDD）。
2. `fetch_klines_batch` 加 `timeframe` 参数 + 测试。
3. `run_fib` 接入 gate、删 BTC 门 + 集成测试。
4. `_run_fib_backtest` 接入 gate、删 BTC 门 + 测试。
5. 调度改 4h。
6. 用 4h 数据重跑 Optuna / 回测，定参数后上线。
