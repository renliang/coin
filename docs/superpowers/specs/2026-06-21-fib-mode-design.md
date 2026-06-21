# 斐波那契价格行为扫描模式 (`fib` mode) 设计

**日期**: 2026-06-21
**状态**: 设计已确认，待实现

## 核心逻辑

> **价格行为 + 成交量 = 信号**（判断是否真的发生了反转/动作）
> **斐波那契 = 入场点**（决定在哪里进场）

新增扫描模式 `fib`，与现有 `accumulation` / `divergence` 并列。日线单周期，双向（多/空）。

## 范围

### v1（本设计）—— 核心档

价格行为形态：
- **Pin Bar 家族**（单K）：看涨锤子 / 看跌流星
- **吞没**（双K）：看涨 / 看跌
- **结构破坏 MSS**（多K）：收盘突破/跌破前波段高低点

两个 setup 家族：
- **斐波回调反转**（场景A）：趋势中回调到斐波位 + Pin Bar/吞没反转 + 成交量确认 → 入场在斐波位
- **结构突破回踩**（场景B）：MSS 放量突破结构 → 价格回踩到突破腿的斐波位 + 确认K → 入场

### v2（不在本设计范围）
- Inside Bar（蓄势/突破方向，场景C）
- 双顶/双底 W/M
- 日线定方向 + 4h 找入场的多周期模式

## 架构与管线接入

复用现有扫描管线，不改主流程骨架：

```
检测(新) → rank_results → confirm_signal → generate_signals(扩展) → 舆情加成 → save_scan
```

**不做市值过滤**：所有币都在候选范围内（与 divergence 一致）。复用全局 `scanner.skip_market_cap_filter: true`，fib 模式继承同一份 `scanner_cfg`，管线中的市值过滤步骤自动跳过。无 fib 专属市值配置。

### 模块划分（多个小文件、单一职责）

| 文件 | 职责 | 复用 |
|------|------|------|
| `scanner/price_action.py`（新） | 纯函数形态检测：`detect_pin_bar` / `detect_engulfing` / `detect_structure_break` | — |
| `scanner/fib.py`（新） | 斐波数学：定位摆动腿 + 算回调位/扩展位 | 复用 `levels.py` 的 `find_pivot_highs/lows` |
| `scanner/fib_detector.py`（新） | 编排器 `detect_fib_setup(df, direction)` | 调用 price_action + fib + `calculate_atr` |
| `scanner/signal.py`（扩展） | 新增 `_try_fib_entry`；`is_bearish` 集合加入 fib 做空类型 | 与 `_try_sr_entry` 并列 |
| `scanner/backtest.py`（扩展） | `VALID_MODES` 加 `fib`，注册 detect 分支 | — |
| `main.py`（扩展） | scan 的 mode 调度加 `fib` 分支，产出兼容 matches dict | — |

## 检测逻辑

### 价格行为形态（`price_action.py`，纯函数 + 可单测）

每个检测函数返回 `(matched, direction, strength)`。

**Pin Bar** `detect_pin_bar(candle)`
- 看涨锤子：`下影 ≥ 2×实体` 且 `实体 ≤ 全幅×0.35` 且 `收盘在K线上 1/3`
- 看跌流星：`上影 ≥ 2×实体` 且 实体小 且 `收盘在下 1/3`
- `strength` = 影线/实体比归一化（封顶 1.0）

**吞没** `detect_engulfing(prev, curr)`
- 看涨：`prev 阴线` + `curr 阳线` + `curr 实体完全覆盖 prev 实体` + `curr 收盘 > prev 实体中段`
- 看跌：镜像
- `strength` = 覆盖比例（curr 实体 / prev 实体，封顶）

**结构破坏 MSS** `detect_structure_break(df)`
- 看涨结构：最近收盘向上突破前一个显著 pivot 高点
- 看跌结构：最近收盘向下跌破前一个显著 pivot 低点
- 用于结构突破 setup 触发 + 给回调反转 setup 做趋势对齐校验

### 成交量验证（`fib_detector.py` 内小函数）
- **反转放量**：触发K成交量 ≥ N 日均量 × `volume_spike_ratio`（默认 1.2）
- **回调缩量**：回调段均量持续低于前一段
- 两者满足其一即通过；都满足 volume 子分更高

### 滤镜（硬门槛，不通过直接丢弃）
1. **位置滤镜**：价格行为必须发生在斐波位 ±`fib_tolerance`（默认 1.5%）内 —— "斐波=入场点"的咬合
2. **收盘滤镜**：吞没 / MSS 以收盘价判定（内置于形态定义）
3. **趋势滤镜**：回调反转 setup 要求摆动腿方向与做单方向一致

## 评分（`score ∈ [0,1]`，加权和，对齐 `scorer.py` 风格）

| 维度 | 权重 | 说明 |
|------|------|------|
| 价格行为强度 | 0.35 | pin 影线比 / 吞没覆盖比 / 收盘位置 |
| 斐波位精度 | 0.25 | 离理想斐波位（0.618 最优）越近越高；0.5–0.618 黄金区加权 |
| 成交量配合 | 0.25 | 反转放量倍数 + 回调缩量程度 |
| 趋势/结构对齐 | 0.15 | 是否有 HH/HL（多）或 LH/LL（空）结构支撑 |

`score_breakdown` 字典：`pattern`(pin/engulfing/mss)、`fib_level`、`volume_ratio`、`structure_aligned`。

`signal_type` 取值：`斐波回调多` / `斐波回调空` / `结构突破多` / `结构突破空`。做空类型加入 `signal.py` 的 `is_bearish` 集合。

## 出入场 · 止损 · 止盈（`signal.py` 新增 `_try_fib_entry`）

检测器把关键价位写入 match dict，`_try_fib_entry` 据此生成：

**斐波回调多**（镜像用于做空）：
- **入场**：斐波位价格（如 0.618 处）
- **止损**：`min(pin 下影最低, 摆动腿起点 swing low) − 0.3×ATR` 缓冲；做空对称
- **止盈**：斐波扩展位 1.272 / 1.618，或摆动腿高点（取先到者）

**结构突破多**：
- 入场=突破腿的斐波回踩位；止损=被突破结构位之外；止盈=突破腿等距扩展

复用现有保护：`max_stop_loss`、`_cap_take_profit`、`sl_capped`。`_try_fib_entry` 失败时降级到 `_try_sr_entry` → ATR 折扣兜底，保证永远有点位输出。

## 配置（`config.yaml` 新增 `fib` 段，全部有代码默认值）

```yaml
fib:
  direction: both                 # both | long_only | short_only
  retracement_levels: [0.382, 0.5, 0.618, 0.786]
  extension_levels: [1.272, 1.618]
  golden_zone: [0.5, 0.618]       # 加权黄金区
  fib_tolerance: 0.015            # 价格行为离斐波位的容差
  pivot_left: 5
  pivot_right: 5
  min_swing_pct: 0.10             # 摆动腿最小幅度，过滤噪音
  pin_wick_body_ratio: 2.0
  pin_body_max_ratio: 0.35
  volume_spike_ratio: 1.2         # 反转放量倍数
  volume_avg_period: 20
  weights: {price_action: 0.35, fib: 0.25, volume: 0.25, structure: 0.15}
```

## 测试方案（TDD，合成数据 `_make_klines()`，无外部 API）

| 测试文件 | 覆盖 |
|---------|------|
| `tests/test_price_action.py` | pin bar（看涨/看跌/不合格）、吞没（覆盖/不覆盖）、MSS（突破/未破）边界 |
| `tests/test_fib.py` | 摆动腿定位、回调位/扩展位计算、min_swing_pct 过滤、数据不足 |
| `tests/test_fib_detector.py` | 端到端：合成"回调到0.618+锤子+放量"应命中；位置/趋势滤镜拦截；评分权重 |
| `tests/test_signal.py`（扩充） | `_try_fib_entry` 多/空点位、扩展位止盈、降级路径、`is_bearish` 新类型 |

目标覆盖率 ≥ 80%。回测：`backtest --mode fib --days 180` 走 `VALID_MODES` 新分支验证历史命中。

## 命令

```bash
.venv/bin/python main.py scan --mode fib
.venv/bin/python main.py backtest --mode fib --days 180
```
