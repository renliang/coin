# MACD 选币模式实现计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 新增日线趋势跟随做多选币模式 `macd`（MACD 零轴上金叉 + 站上 SMA20 + 放量），接入现有扫描/回测/定时链路。

**Architecture:** 完全对齐 e0v1e/smc 现有模式：新增纯 pandas `macd()` 指标 + `macd_detector.py`（DEFAULT_CFG / compute / entry_mask / detect）+ backtest 分支（SMA20 生死线出场）+ config 段 + main/cli 分派 + serve 每天 08:03 定时。纯扫描推荐，不下单，多头专用，复用 btc_gate。

**Tech Stack:** Python 3.11、pandas（无 talib）、ccxt、pytest。

## Global Constraints

- 纯 pandas 指标，禁止引入 talib（仓库既有约定）。
- 检测器返回 frozen dataclass，`matched=True` 表示命中；score ∈ [0,1] 仅用于排序/过滤。
- 多头专用；BTC 门 `allow in ("short","none")` 时不产出任何信号。
- 时间框架日线 `1d`；MACD 标准参数 12/26/9；SMA/量均线周期 20；放量倍数 1.5。
- 测试用合成 DataFrame，无外部 API 调用。
- 参考实现：`scanner/e0v1e_detector.py`（检测器模板）、`scanner/backtest.py::_run_e0v1e_backtest`（向量化回测模板）、`main.py::run_smc`（扫描函数模板，多空版）、设计 spec `docs/superpowers/specs/2026-07-18-macd-scan-mode-design.md`。

---

## File Structure

- `scanner/indicators.py` — 新增 `macd()`（复用既有 `ema()`）。
- `scanner/macd_detector.py`（新）— 检测器全部逻辑。
- `scanner/backtest.py` — 注册 `MODE_MACD`、`MACD_HORIZONS`、`simulate_macd_exit`、`_run_macd_backtest`、`run_backtest` 分派。
- `config.yaml` — 新增 `macd:` 段。
- `main.py` — 新增 `run_macd()`；serve 注册每天 08:03 `macd_scan` job。
- `cli/__init__.py` — scan/backtest 的 `--mode` 增加 `macd`，scan 分派到 `run_macd`。
- `tests/test_indicators.py`、`tests/test_macd_detector.py`（新）、`tests/test_backtest.py` — 测试。

---

### Task 1: MACD 指标

**Files:**
- Modify: `scanner/indicators.py`（在 `ema` 之后追加）
- Test: `tests/test_indicators.py`

**Interfaces:**
- Produces: `macd(series: pd.Series, fast=12, slow=26, signal=9) -> tuple[pd.Series, pd.Series, pd.Series]`，返回 `(dif, dea, hist)`，`dif=EMA(close,fast)-EMA(close,slow)`、`dea=EMA(dif,signal)`、`hist=dif-dea`。

- [ ] **Step 1: 写失败测试**

在 `tests/test_indicators.py` 末尾追加（若文件不存在则新建，顶部加 `import pandas as pd` 与 `from scanner.indicators import macd`）：

```python
def test_macd_golden_cross_above_zero():
    # 先跌后强升：制造 dif 上穿 dea 且 dif>0 的金叉
    closes = pd.Series([100.0]*30 + list(range(100, 140)))
    dif, dea, hist = macd(closes, fast=12, slow=26, signal=9)
    # 末端上升趋势：dif 应 > dea（金叉后）且 > 0（零轴上）
    assert dif.iloc[-1] > dea.iloc[-1]
    assert dif.iloc[-1] > 0
    # hist = dif - dea 一致性
    assert abs(hist.iloc[-1] - (dif.iloc[-1] - dea.iloc[-1])) < 1e-9

def test_macd_length_matches_input():
    closes = pd.Series(range(1, 101), dtype=float)
    dif, dea, hist = macd(closes)
    assert len(dif) == len(dea) == len(hist) == 100
```

- [ ] **Step 2: 运行确认失败**

Run: `.venv/bin/pytest tests/test_indicators.py -k macd -v`
Expected: FAIL（`ImportError: cannot import name 'macd'`）

- [ ] **Step 3: 实现 macd**

在 `scanner/indicators.py` 的 `ema()` 之后追加：

```python
def macd(
    series: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9
) -> tuple[pd.Series, pd.Series, pd.Series]:
    """MACD（DIF/DEA/柱）。dif=EMA(fast)-EMA(slow)，dea=EMA(dif,signal)，hist=dif-dea。"""
    dif = ema(series, fast) - ema(series, slow)
    dea = ema(dif, signal)
    hist = dif - dea
    return dif, dea, hist
```

- [ ] **Step 4: 运行确认通过**

Run: `.venv/bin/pytest tests/test_indicators.py -k macd -v`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add scanner/indicators.py tests/test_indicators.py
git commit -m "feat(indicators): 新增纯 pandas MACD 指标"
```

---

### Task 2: macd_detector 检测器

**Files:**
- Create: `scanner/macd_detector.py`
- Test: `tests/test_macd_detector.py`

**Interfaces:**
- Consumes: `scanner.indicators.macd/sma`。
- Produces:
  - `DEFAULT_CFG: dict`、`MIN_BARS: int`、常量 `SIGNAL_TYPE_LONG="MACD金叉"`。
  - `MACDResult`（frozen dataclass：`matched:bool, tag:str, score:float, entry_price:float, stop_loss_price:float, take_profit_price:float, signal_type:str, breakdown:dict`）。
  - `compute_macd_indicators(df, cfg=None) -> pd.DataFrame`（追加列 `dif,dea,hist,sma20,vol_ma`）。
  - `entry_mask(ind, cfg=None) -> pd.Series[bool]`（三条件金叉+站上SMA20+放量，索引对齐）。
  - `_macd_score(row, c) -> tuple[float, dict]`。
  - `detect_macd(df, cfg=None, direction="both") -> MACDResult`（`direction in ("short","none")` 直接返回空结果）。

- [ ] **Step 1: 写失败测试**

创建 `tests/test_macd_detector.py`：

```python
import numpy as np
import pandas as pd

from scanner.macd_detector import detect_macd, entry_mask, compute_macd_indicators, MACDResult


def _klines(closes: list[float], vols: list[float]) -> pd.DataFrame:
    n = len(closes)
    s = pd.Series(closes, dtype=float)
    return pd.DataFrame({
        "timestamp": pd.date_range("2026-01-01", periods=n, freq="1D"),
        "open": s, "high": s * 1.01, "low": s * 0.99, "close": s,
        "volume": pd.Series(vols, dtype=float),
    })


def _dip_then_rebound():
    """上涨→浅回调→再上放量：制造干净的“零轴上刚金叉 + 站上SMA20 + 放量”。
    深跌后回升会在零轴【下】金叉（dif<0），不满足零轴上；故用浅回调保持 dif>0。"""
    closes = (
        [100.0]*10
        + list(np.linspace(100, 135, 30))
        + list(np.linspace(135, 128, 7))
        + list(np.linspace(128, 150, 15))
    )
    n = len(closes)
    vols = [1.0]*n
    for k in range(47, n):
        vols[k] = 3.0
    return _klines(closes, vols)


def _first_signal_bar(df):
    """返回三条件齐备的首个 bar 下标（entry_mask 命中），无则 -1。"""
    ind = compute_macd_indicators(df)
    idxs = np.flatnonzero(entry_mask(ind).values)
    return int(idxs[0]) if idxs.size else -1


def test_detect_hits_on_golden_cross_volume_above_sma():
    df = _dip_then_rebound()
    j = _first_signal_bar(df)
    assert j >= 0, "构造数据应至少有一个三条件齐备的 bar"
    sub = df.iloc[: j + 1].reset_index(drop=True)     # 截到命中 bar 为最后一根（指标因果，值不变）
    res = detect_macd(sub, direction="long")
    assert res.matched is True
    assert res.signal_type == "MACD金叉"
    assert res.entry_price == sub["close"].iloc[-1]
    assert res.stop_loss_price < res.entry_price < res.take_profit_price  # 多头点位方向
    assert 0.0 <= res.score <= 1.0


def test_no_hit_when_volume_flat():
    df = _dip_then_rebound()
    j = _first_signal_bar(df)
    sub = df.iloc[: j + 1].reset_index(drop=True)
    sub.loc[sub.index[-1], "volume"] = 1.0            # 命中根不放量 → 不中
    assert detect_macd(sub, direction="long").matched is False


def test_no_hit_when_below_sma():
    df = _dip_then_rebound()
    j = _first_signal_bar(df)
    sub = df.iloc[: j + 1].reset_index(drop=True)
    sub.loc[sub.index[-1], "close"] = 80.0            # 命中根收盘砸到 SMA 之下 → 不中
    assert detect_macd(sub, direction="long").matched is False


def test_direction_short_blocks_long_signal():
    df = _dip_then_rebound()
    j = _first_signal_bar(df)
    sub = df.iloc[: j + 1].reset_index(drop=True)
    assert detect_macd(sub, direction="short").matched is False


def test_entry_mask_is_boolean_series():
    df = _dip_then_rebound()
    ind = compute_macd_indicators(df)
    mask = entry_mask(ind)
    assert mask.dtype == bool
    assert len(mask) == len(df)
```

- [ ] **Step 2: 运行确认失败**

Run: `.venv/bin/pytest tests/test_macd_detector.py -v`
Expected: FAIL（`ModuleNotFoundError: No module named 'scanner.macd_detector'`）

- [ ] **Step 3: 实现检测器**

创建 `scanner/macd_detector.py`：

```python
"""MACD 选币检测器 — 日线趋势跟随做多。

信号（最新已收盘日线三条件齐备）：
  ① MACD 零轴上刚金叉：dif 上穿 dea 且 dif>0
  ② 收盘站上 SMA20
  ③ 当日放量：volume > vol_mult × SMA(volume, vol_ma_period)
纯扫描推荐，出场模拟在 scanner/backtest.py（收盘跌破 SMA20 次日走）。
score 仅用于排序：放量深度 + 距均线幅度 + MACD 柱强度。
"""

from dataclasses import dataclass, field

import pandas as pd

from scanner.indicators import macd, sma

SIGNAL_TYPE_LONG = "MACD金叉"

DEFAULT_CFG = {
    "timeframe": "1d",
    "macd_fast": 12,
    "macd_slow": 26,
    "macd_signal": 9,
    "sma_period": 20,
    "vol_ma_period": 20,
    "vol_mult": 1.5,
    "vol_depth_norm": 2.0,
    "dist_norm": 0.10,
    "hist_norm": 0.01,
    "tp1": 0.40,
    "tp2": 0.80,
}

MIN_BARS = 35  # EMA26 + SMA20 预热


@dataclass(frozen=True)
class MACDResult:
    matched: bool = False
    tag: str = ""
    score: float = 0.0
    entry_price: float = 0.0
    stop_loss_price: float = 0.0
    take_profit_price: float = 0.0
    signal_type: str = ""
    breakdown: dict = field(default_factory=dict)


def compute_macd_indicators(df: pd.DataFrame, cfg: dict | None = None) -> pd.DataFrame:
    """一次性计算 MACD 全部列（供扫描与向量化回测共用）。"""
    c = {**DEFAULT_CFG, **(cfg or {})}
    close = df["close"].astype(float)
    out = df.copy()
    dif, dea, hist = macd(close, c["macd_fast"], c["macd_slow"], c["macd_signal"])
    out["dif"] = dif
    out["dea"] = dea
    out["hist"] = hist
    out["sma20"] = sma(close, c["sma_period"])
    out["vol_ma"] = df["volume"].astype(float).rolling(c["vol_ma_period"]).mean()
    return out


def entry_mask(ind: pd.DataFrame, cfg: dict | None = None) -> pd.Series:
    """向量化三条件入场。返回 bool Series，索引与 ind 对齐。"""
    c = {**DEFAULT_CFG, **(cfg or {})}
    golden = (ind["dif"] > ind["dea"]) & (ind["dif"].shift(1) <= ind["dea"].shift(1)) & (ind["dif"] > 0)
    above = ind["close"].astype(float) > ind["sma20"]
    volup = ind["volume"].astype(float) > c["vol_mult"] * ind["vol_ma"]
    return (golden & above & volup).fillna(False)


def _macd_score(row: pd.Series, c: dict) -> tuple[float, dict]:
    close = float(row["close"])
    vol_ratio = float(row["volume"]) / float(row["vol_ma"]) if row["vol_ma"] else 0.0
    vol_depth = min(1.0, max(0.0, (vol_ratio - 1.0) / c["vol_depth_norm"]))
    dist_depth = min(1.0, max(0.0, (close / float(row["sma20"]) - 1.0) / c["dist_norm"]))
    hist_depth = min(1.0, max(0.0, (float(row["dif"]) - float(row["dea"])) / close / c["hist_norm"]))
    score = min(1.0, 0.5 * vol_depth + 0.3 * dist_depth + 0.2 * hist_depth)
    breakdown = {
        "vol_ratio": round(vol_ratio, 2),
        "dist_above_sma20": round(close / float(row["sma20"]) - 1.0, 4),
        "vol_depth": round(vol_depth, 4),
        "dist_depth": round(dist_depth, 4),
        "hist_depth": round(hist_depth, 4),
    }
    return round(score, 4), breakdown


def detect_macd(df: pd.DataFrame, cfg: dict | None = None, direction: str = "both") -> MACDResult:
    """检测最新日线是否触发 MACD 做多信号。direction 为 short/none 时不产出。"""
    if direction in ("short", "none"):
        return MACDResult()
    c = {**DEFAULT_CFG, **(cfg or {})}
    if df is None or len(df) < MIN_BARS:
        return MACDResult()

    ind = compute_macd_indicators(df, c)
    mask = entry_mask(ind, c)
    i = len(ind) - 1
    if not bool(mask.iloc[i]):
        return MACDResult()

    row = ind.iloc[i]
    score, breakdown = _macd_score(row, c)
    entry = float(row["close"])
    sl = float(row["sma20"])
    breakdown.update({
        "dif": round(float(row["dif"]), 6),
        "dea": round(float(row["dea"]), 6),
        "exit_rule": (
            f"生死线 SMA20 收盘破线次日走；止盈 +{c['tp1']:.0%} 减一批 / "
            f"+{c['tp2']:.0%} 再减 / 跌破均线清仓"
        ),
    })
    return MACDResult(
        matched=True,
        tag="macd_golden",
        score=score,
        entry_price=entry,
        stop_loss_price=sl,
        take_profit_price=entry * (1 + c["tp1"]),
        signal_type=SIGNAL_TYPE_LONG,
        breakdown=breakdown,
    )
```

- [ ] **Step 4: 运行确认通过**

Run: `.venv/bin/pytest tests/test_macd_detector.py -v`
Expected: PASS（5 passed）

- [ ] **Step 5: 提交**

```bash
git add scanner/macd_detector.py tests/test_macd_detector.py
git commit -m "feat(macd): 新增 MACD 选币检测器（金叉+SMA20+放量）"
```

---

### Task 3: backtest MACD 分支

**Files:**
- Modify: `scanner/backtest.py`
- Test: `tests/test_backtest.py`

**Interfaces:**
- Consumes: `scanner.macd_detector.{DEFAULT_CFG,MIN_BARS,compute_macd_indicators,entry_mask,SIGNAL_TYPE_LONG}`、`_build_btc_allow`、`ExitSim`、`_fixed_horizon_returns`、`BacktestHit`、`_macd_score`。
- Produces: `MODE_MACD="macd"` 并入 `VALID_MODES`；`MACD_HORIZONS`；`simulate_macd_exit(closes, sma20, opens, entry_price, max_hold_bars) -> ExitSim`；`_run_macd_backtest(klines, config) -> list[BacktestHit]`；`run_backtest` 支持 `mode="macd"`。

- [ ] **Step 1: 写失败测试**

在 `tests/test_backtest.py` 末尾追加（顶部确认已 `from scanner.backtest import run_backtest`；并加 `from scanner.backtest import MODE_MACD, simulate_macd_exit`）：

```python
import numpy as np
import pandas as pd


def _macd_klines():
    # 横盘→下跌→强反弹(制造零轴上金叉)→回落跌破SMA(触发 sma_break 出场)
    closes = [100.0]*20 + list(np.linspace(100, 88, 12)) + list(np.linspace(88, 125, 20)) + list(np.linspace(125, 108, 12))
    n = len(closes)
    vols = [1.0]*n
    for k in range(32, 52):     # 反弹段放量 3×
        vols[k] = 3.0
    s = pd.Series(closes, dtype=float)
    return pd.DataFrame({
        "timestamp": pd.date_range("2026-01-01", periods=n, freq="1D"),
        "open": s, "high": s*1.01, "low": s*0.99, "close": s, "volume": pd.Series(vols),
    })


def test_simulate_macd_exit_sma_break():
    # 入场后价格跌破 SMA20 → 次日开盘出场
    closes = np.array([100.0, 101.0, 95.0, 96.0])
    sma20 = np.array([98.0, 98.0, 98.0, 98.0])
    opens = np.array([100.0, 101.0, 95.0, 94.0])
    sim = simulate_macd_exit(closes, sma20, opens, entry_price=100.0, max_hold_bars=10)
    assert sim.exit_reason == "sma_break"
    assert sim.exit_price == 94.0            # closes[2]<sma → 次日 opens[3]

def test_run_backtest_macd_smoke():
    klines = {"AAA/USDT": _macd_klines()}
    hits = run_backtest(klines, {"btc_gate": {"enabled": False}}, mode=MODE_MACD)
    assert len(hits) >= 1                      # 构造数据应至少 1 次命中
    assert all(h.mode == MODE_MACD for h in hits)
    assert all(h.signal_type == "MACD金叉" for h in hits)
    assert any(h.exit_reason == "sma_break" for h in hits)   # 回落跌破SMA → 生死线出场

def test_run_backtest_macd_btc_gate_blocks_long():
    # BTC<EMA → 禁多，macd(纯多)应 0 命中
    btc_bear = pd.DataFrame({
        "timestamp": pd.date_range("2026-01-01", periods=60, freq="1D"),
        "open":[50000.0]*40+list(np.linspace(50000,46000,20)),
        "high":[50500.0]*60, "low":[49500.0]*60,
        "close":[50000.0]*40+list(np.linspace(50000,46000,20)),
        "volume":[1.0]*60,
    })
    klines = {"BTC/USDT": btc_bear, "AAA/USDT": _macd_klines()}
    hits = run_backtest(klines, {"btc_gate": {"enabled": True}}, mode=MODE_MACD)
    assert all(h.symbol != "AAA/USDT" for h in hits) or hits == []
```

- [ ] **Step 2: 运行确认失败**

Run: `.venv/bin/pytest tests/test_backtest.py -k macd -v`
Expected: FAIL（`ImportError: cannot import name 'MODE_MACD'`）

- [ ] **Step 3: 实现 backtest 分支**

3a. 在 `scanner/backtest.py` 顶部模式常量处修改：

```python
MODE_E0V1E = "e0v1e"
MODE_SMC = "smc"
MODE_MACD = "macd"
VALID_MODES = (MODE_E0V1E, MODE_SMC, MODE_MACD)
```

3b. 在 `SMC_HORIZONS` 定义之后追加：

```python
MACD_HORIZONS = {"3d": 3, "7d": 7, "14d": 14}        # 日线 bar
```

3c. 在 `_run_smc_backtest` 之后、`run_backtest` 之前追加出场模拟与回测：

```python
def simulate_macd_exit(
    closes: np.ndarray, sma20: np.ndarray, opens: np.ndarray,
    entry_price: float, max_hold_bars: int,
) -> ExitSim:
    """做多 SMA20 生死线出场：收盘跌破 SMA20 → 次日开盘出场；超时按末根收盘。
    入参均为入场 bar 之后（i+1 起）的前向切片。"""
    n = min(len(closes), len(sma20), len(opens), max_hold_bars)
    if n == 0:
        return ExitSim(0, entry_price, "no_data", 0.0)
    for k in range(n):
        if closes[k] < sma20[k]:
            if k + 1 < len(opens):
                px, idx = float(opens[k + 1]), k + 2
            else:
                px, idx = float(closes[k]), k + 1
            return ExitSim(idx, px, "sma_break", (px - entry_price) / entry_price)
    px = float(closes[n - 1])
    return ExitSim(n, px, "time", (px - entry_price) / entry_price)


def _run_macd_backtest(
    klines: dict[str, pd.DataFrame], config: dict,
) -> list[BacktestHit]:
    from scanner.macd_detector import (
        DEFAULT_CFG, MIN_BARS, SIGNAL_TYPE_LONG,
        compute_macd_indicators, entry_mask, _macd_score,
    )

    m_cfg = {**DEFAULT_CFG, **(config.get("macd") or {})}
    gate_cfg = config.get("btc_gate") or {}
    gate_enabled = gate_cfg.get("enabled", True)
    cooldown = int(m_cfg.get("cooldown_bars", 5))
    max_hold = int(m_cfg.get("max_hold_bars", 60))

    btc_allow = _build_btc_allow(klines, gate_cfg) if gate_enabled else None

    hits: list[BacktestHit] = []
    for symbol, df in klines.items():
        if len(df) < MIN_BARS + 1:
            continue
        ind = compute_macd_indicators(df, m_cfg)
        mask = entry_mask(ind, m_cfg).values
        closes = ind["close"].values.astype(float)
        opens = ind["open"].values.astype(float)
        sma20 = ind["sma20"].values.astype(float)
        ts = pd.to_datetime(ind["timestamp"]).values
        n = len(ind)

        last_entry = -cooldown
        for i in np.flatnonzero(mask):
            if i - last_entry < cooldown or i >= n - 1:
                continue
            if btc_allow is not None:
                pos = btc_allow.index.searchsorted(ts[i], side="right") - 1
                if pos >= 0 and btc_allow.iloc[pos] in ("short", "none"):
                    continue
            last_entry = i
            entry = closes[i]
            sim = simulate_macd_exit(
                closes[i + 1:], sma20[i + 1:], opens[i + 1:], entry, max_hold,
            )
            score, _ = _macd_score(ind.iloc[i], m_cfg)
            hits.append(BacktestHit(
                symbol=symbol,
                detect_date=str(pd.Timestamp(ts[i])),
                score=score,
                signal_type=SIGNAL_TYPE_LONG,
                mode=MODE_MACD,
                exit_reason=sim.exit_reason,
                exit_return=sim.return_pct if sim.exit_reason != "no_data" else None,
                bars_held=sim.exit_idx,
                returns=_fixed_horizon_returns(closes, i, MACD_HORIZONS),
            ))
    return hits
```

3d. 在 `run_backtest` 分派中增加 macd：

```python
def run_backtest(
    klines: dict[str, pd.DataFrame],
    config: dict,
    mode: str = MODE_E0V1E,
) -> list[BacktestHit]:
    if mode == MODE_E0V1E:
        return _run_e0v1e_backtest(klines, config)
    if mode == MODE_SMC:
        return _run_smc_backtest(klines, config)
    if mode == MODE_MACD:
        return _run_macd_backtest(klines, config)
    raise ValueError(f"unknown backtest mode: {mode}; valid={VALID_MODES}")
```

- [ ] **Step 4: 运行确认通过**

Run: `.venv/bin/pytest tests/test_backtest.py -k macd -v`
Expected: PASS（3 passed）

- [ ] **Step 5: 全量回归 + 提交**

Run: `.venv/bin/pytest tests/ -q`
Expected: 全绿（新增测试通过，e0v1e/smc 既有测试不受影响）

```bash
git add scanner/backtest.py tests/test_backtest.py
git commit -m "feat(macd): 回测分支（SMA20 生死线出场）"
```

---

### Task 4: config 段 + main.run_macd 扫描函数

**Files:**
- Modify: `config.yaml`（在 `smc:` 段之后、`btc_gate:` 之前）
- Modify: `main.py`（在 `run_smc` 之后新增 `run_macd`）

**Interfaces:**
- Consumes: `_fetch_btc_gate`、`_resolve_symbols`、`fetch_klines_batch`、`detect_macd`、`rank_results`、`generate_signals`、`_output_signals`、`calculate_atr`、`SignalConfig`。
- Produces: `run_macd(config, signal_config, top_n=None, symbols_override=None) -> list[TradeSignal]`。

- [ ] **Step 1: 加 config 段**

在 `config.yaml` 的 `smc:` 段之后追加：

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
  scan_bars: 400
  cooldown_bars: 5
  max_hold_bars: 60
```

- [ ] **Step 2: 实现 run_macd**

在 `main.py` 的 `run_smc` 函数之后追加（`_fetch_btc_gate` 已存在，用其做多头门；纯多头，`allow in ("short","none")` 即不产出）：

```python
def run_macd(
    config: dict,
    signal_config: SignalConfig,
    top_n: int | None = None,
    symbols_override: list[str] | None = None,
) -> list[TradeSignal]:
    """MACD 日线做多选币：零轴上金叉 + 站上 SMA20 + 放量。纯多头，受 BTC 门约束。"""
    from scanner.macd_detector import DEFAULT_CFG, detect_macd

    m_cfg = {**DEFAULT_CFG, **(config.get("macd") or {})}
    top_n = top_n or m_cfg.get("top_n") or config.get("top_n", 20)
    signal_config = replace(
        signal_config,
        min_score=m_cfg.get("min_score", 0.0),
        hold_days=int(m_cfg.get("hold_days", 7)),
    )

    gate = _fetch_btc_gate(config)
    if gate.allow in ("short", "none"):
        print("[macd] BTC 全局保护触发（禁多），本轮不产出多头信号。")
        return []

    symbols = _resolve_symbols(symbols_override)
    if not symbols:
        print("没有找到交易对。")
        return []

    timeframe = m_cfg.get("timeframe", "1d")
    scan_bars = int(m_cfg.get("scan_bars", 400))
    print(f"[2/3] 拉取 {timeframe} K线（{len(symbols)}个交易对，{scan_bars}根）...")
    klines = fetch_klines_batch(symbols, timeframe=timeframe, limit=scan_bars, delay=0.5)
    print(f"       成功获取 {len(klines)} 个交易对的K线")

    print("[3/3] MACD 金叉检测中...")
    matches = []
    for symbol, df in klines.items():
        res = detect_macd(df, cfg=m_cfg, direction=gate.allow)
        if not res.matched:
            continue
        matches.append({
            "symbol": symbol,
            "price": float(df["close"].iloc[-1]),
            "drop_pct": 0,
            "volume_ratio": 0,
            "window_days": 0,
            "score": res.score,
            "signal_type": res.signal_type,
            "mode": "macd",
            "atr": calculate_atr(df, period=signal_config.atr_period),
            "preset_entry": res.entry_price,
            "preset_sl": res.stop_loss_price,
            "preset_tp": res.take_profit_price,
            "score_breakdown": res.breakdown,
        })
    print(f"       MACD 命中 {len(matches)} 个")
    if not matches:
        print("\n未找到符合 MACD 条件的币种。")
        return []

    ranked = rank_results(matches, top_n=top_n)
    signals = generate_signals(ranked, signal_config, klines_map=klines)
    print(f"[信号] 评分≥{signal_config.min_score} 过滤: {len(ranked)} -> {len(signals)} 个")
    if not signals:
        print("\n没有达到信号门槛的币种。")
        return []

    _output_signals(signals, "macd", signal_config)
    return signals
```

- [ ] **Step 3: 冒烟验证（导入无误）**

Run: `.venv/bin/python -c "from main import run_macd; print('ok')"`
Expected: 输出 `ok`（无 import 错误）

- [ ] **Step 4: 提交**

```bash
git add config.yaml main.py
git commit -m "feat(macd): config 段 + run_macd 扫描函数"
```

---

### Task 5: CLI 分派（scan/backtest 支持 macd）

**Files:**
- Modify: `cli/__init__.py`

**Interfaces:**
- Consumes: `main.run_macd`。

- [ ] **Step 1: scan 子命令加 macd**

在 `cli/__init__.py` 中 scan 的 `--mode` argument（`choices=["e0v1e", "smc"]`）改为：

```python
        "--mode", "-m",
        choices=["e0v1e", "smc", "macd"],
        default="e0v1e",
        help="扫描模式 (默认: e0v1e)",
```

- [ ] **Step 2: backtest 子命令加 macd**

同文件 backtest 的 `--mode`（`choices=["e0v1e", "smc"]`）改为：

```python
        "--mode", "-m",
        choices=["e0v1e", "smc", "macd"],
        default="e0v1e",
        help="回测模式 (默认: e0v1e)",
```

- [ ] **Step 3: import 与 scan 分派**

在延迟导入块 `from main import (... run_smc, ...)` 中加入 `run_macd,`。将 scan 分派改为：

```python
    if args.command == "scan":
        # CLI 手动扫描只刷数据。全系统只推荐，不下单。
        if args.mode == "smc":
            run_smc(config, signal_config, top_n=args.top, symbols_override=args.symbols)
        elif args.mode == "macd":
            run_macd(config, signal_config, top_n=args.top, symbols_override=args.symbols)
        else:
            run_e0v1e(config, signal_config, top_n=args.top, symbols_override=args.symbols)
```

（backtest 分派已按 `args.mode` 透传 `run_backtest_cli`，无需改。）

- [ ] **Step 4: 冒烟验证**

Run: `.venv/bin/python main.py backtest --mode macd --help`
Expected: 打印 backtest 帮助，`--mode` 含 `macd`，无报错。

- [ ] **Step 5: 提交**

```bash
git add cli/__init__.py
git commit -m "feat(macd): CLI scan/backtest 支持 --mode macd"
```

---

### Task 6: serve 每天 08:03 定时

**Files:**
- Modify: `main.py`（`run_serve` 内的调度注册段）

**Interfaces:**
- Consumes: `run_macd`、`schedule_config.scan_time`（"08:03" → minute）、apscheduler。

- [ ] **Step 1: 定义 macd_scan job**

在 `main.py` `run_serve` 内、`smc_digest_scan` 定义之后追加：

```python
    def macd_scan():
        logger.info("=== macd 日线扫描开始 ===")
        try:
            run_macd(config, signal_config)
        except Exception as e:
            logger.error("macd 扫描异常: %s", e)
        logger.info("=== macd 日线扫描结束 ===")
```

- [ ] **Step 2: 注册每天 08:03 cron**

在 `scheduler.add_job(smc_digest_scan, ...)` 之后追加（`hour=8` 固定每天一次，`minute` 复用 scan_time 的分钟）：

```python
    scheduler.add_job(macd_scan, "cron",
                      hour="8", minute=minute,
                      id="macd_scan")
```

并在其后的 `logger.info("定时扫描已注册: ...")` 一行末尾补充说明 macd（示例）：

```python
    logger.info("... ; macd 每天 08:%02d", minute)
```

- [ ] **Step 3: 启动扫描带上 macd（可选一致性）**

将 `_scan_all_modes` 的模式元组加入 macd，使启动即扫一次：

```python
        for name, fn in (("e0v1e", run_e0v1e), ("smc", run_smc), ("macd", run_macd)):
```

- [ ] **Step 4: 冒烟验证（serve 可构建调度，不实际长跑）**

Run: `.venv/bin/python -c "import main; print('serve import ok')"`
Expected: `serve import ok`（无语法/引用错误）

- [ ] **Step 5: 提交**

```bash
git add main.py
git commit -m "feat(macd): serve 每天 08:03 定时扫描 + 启动扫描纳入 macd"
```

---

### Task 7: 服务器部署与实盘验证

**Files:** 无（部署 + 验证）

- [ ] **Step 1: 同步源码到服务器（逐文件，勿整体覆盖 config）**

```bash
KEY=/c/Users/mailr/Downloads/windows.pem; HOST=ubuntu@140.143.168.131
for f in scanner/indicators.py scanner/macd_detector.py scanner/backtest.py main.py cli/__init__.py; do
  scp -i "$KEY" -o StrictHostKeyChecking=no "$f" "$HOST:/home/ubuntu/coin/$f"
done
```

- [ ] **Step 2: 服务器 config.yaml 用 sed/手工只追加 macd 段（勿改 proxy 行）**

在服务器 `/home/ubuntu/coin/config.yaml` 的 smc 段后插入 Task 4 Step 1 的 `macd:` 段（用 `python`/`sed` 插入，切勿 scp 整文件覆盖——服务器 proxy 为 `http://proxy:7890`，与本地不同）。

- [ ] **Step 3: 重建镜像 + 重启**

```bash
ssh -i "$KEY" "$HOST" 'cd /home/ubuntu/coin && docker compose build worker && docker compose up -d worker'
```

- [ ] **Step 4: 实跑一次 macd 扫描 + 回测验证**

```bash
ssh -i "$KEY" "$HOST" "docker exec coin-worker sh -lc 'cd /app && python main.py scan --mode macd'"
ssh -i "$KEY" "$HOST" "docker exec coin-worker sh -lc 'cd /app && python main.py backtest --mode macd --days 200'"
```
Expected: scan 产出信号或合理 0 命中（BTC 门放行时）；backtest 输出按 exit_reason 分组胜率 + 3d/7d/14d 对照，score 为真实分布（非全 0.5）。

- [ ] **Step 5: 确认 serve 已注册 macd job**

```bash
ssh -i "$KEY" "$HOST" "docker logs --tail 40 coin-worker 2>&1 | grep -E 'macd|定时扫描已注册'"
```
Expected: 日志含 "macd 每天 08:xx" 注册行。

---

## 验收对照（Self-Review 已核）

- 信号三条件 → Task 2 `entry_mask`/`detect_macd`；BTC 门做多约束 → Task 4 `run_macd` + Task 3 回测 `btc_allow`。
- 排序分 → Task 2 `_macd_score`（回测同用）。
- 展示点位（entry/SMA20 生死线/tp）→ Task 2 `detect_macd`。
- 回测 SMA20 出场 + 3d/7d/14d 对照 → Task 3。
- config 段 → Task 4；scan/backtest CLI → Task 5；每天 08:03 定时 → Task 6；部署验证 → Task 7。
