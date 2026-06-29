# 4h 筑底反弹模式（rebound）实现计划 — v2 序贯 Wyckoff

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 新增独立扫描模式 `rebound`，抓「放量主底 climax → 缩量 retest（更高低，跨多天/周）→ 4h 看涨反转 K」，并以 15m/30m/1h MSS 作 live 入场过滤。只做多。

**Architecture:** 4h 三段硬门跑在 4h 原生序列（720 根/120 天）；低周期 MSS 门跑在 15m（1500 根，重采样出 30m/1h）。`detect_rebound_setup(df_4h, df_15m=None, cfg)` —— `df_15m=None`（回测路径）跳过低周期门。逆势，**不**调用 EMA 趋势门。照 fib 接入 scan/backtest/optimize/config。

**Tech Stack:** Python 3.13, pandas, numpy, pytest。复用 `price_action`(pin/engulfing/MSS)、`signal.calculate_atr`、`fib_detector`(volume_ratio_score/apply_multipliers)、`scorer.rank_results`、`tracker.save_scan`。

**关键决策：** 序贯结构（放量 climax 段 + 缩量 retest 段，二者分处分析窗的前段/末段）；retest 是 climax_low 上方 band 内的更高低；放量与缩量都是硬门；数据 4h 原生(120天)+15m(15.5天) 两份；回测只在 4h 上跑结构、不套 15m 门。

---

## 文件结构
- **Create** `scanner/timeframe.py`、`scanner/rebound_detector.py`。
- **Create** `tests/test_timeframe.py`、`tests/test_rebound_detector.py`、`tests/test_run_rebound.py`、`tests/test_backtest_rebound.py`、`tests/test_config_rebound.py`。
- **Modify** `scanner/backtest.py`（MODE_REBOUND/VALID_MODES/分发/_run_rebound_backtest）、`main.py`（run_rebound + CLI/optimize 取数）、`config.yaml`（rebound 块）。

---

## Task 1: `resample_ohlcv` 周期无关重采样

**Files:** Create `scanner/timeframe.py`, `tests/test_timeframe.py`

- [ ] **Step 1: 写失败测试** — `tests/test_timeframe.py`

```python
import pandas as pd

from scanner.timeframe import resample_ohlcv, TF_RULE


def _make_15m(n: int) -> pd.DataFrame:
    ts = pd.date_range("2025-01-01", periods=n, freq="15min")
    c = [float(i) for i in range(1, n + 1)]
    return pd.DataFrame({
        "timestamp": ts, "open": c, "high": [x + 1 for x in c],
        "low": [x - 1 for x in c], "close": c, "volume": [100.0] * n,
    })


def test_resample_15m_to_1h_buckets():
    out = resample_ohlcv(_make_15m(8), "1h")   # 8 根 15m → 2 根 1h
    assert len(out) == 2
    first = out.iloc[0]
    assert first["open"] == 1 and first["close"] == 4
    assert first["high"] == 5 and first["low"] == 0 and first["volume"] == 400


def test_resample_15m_to_4h_single_bar():
    out = resample_ohlcv(_make_15m(16), "4h")  # 16 根 15m → 1 根 4h
    assert len(out) == 1
    bar = out.iloc[0]
    assert bar["open"] == 1 and bar["close"] == 16
    assert bar["high"] == 17 and bar["low"] == 0 and bar["volume"] == 1600


def test_tf_rule_labels():
    assert TF_RULE == {"15m": "15min", "30m": "30min", "1h": "1h", "4h": "4h"}
```

- [ ] **Step 2: 跑测试确认失败** — `.venv/bin/pytest tests/test_timeframe.py -v` → ModuleNotFoundError

- [ ] **Step 3: 实现** — `scanner/timeframe.py`

```python
import pandas as pd

# 周期标签 → pandas resample 规则
TF_RULE: dict[str, str] = {"15m": "15min", "30m": "30min", "1h": "1h", "4h": "4h"}


def resample_ohlcv(df: pd.DataFrame, rule: str) -> pd.DataFrame:
    """周期无关的 OHLCV 重采样。

    open=first, high=max, low=min, close=last, volume=sum。
    默认 origin='start_day' 把桶锚定到当天 00:00 UTC（适配 Binance 边界）。
    空桶（无成交）丢弃，index 重置。
    """
    s = df.set_index("timestamp").sort_index()
    agg = s.resample(rule, label="left", closed="left").agg(
        open=("open", "first"),
        high=("high", "max"),
        low=("low", "min"),
        close=("close", "last"),
        volume=("volume", "sum"),
    )
    return agg.dropna(subset=["close"]).reset_index()
```

- [ ] **Step 4: 跑测试确认通过** — `.venv/bin/pytest tests/test_timeframe.py -v` → 3 passed

- [ ] **Step 5: 提交**

```bash
git add scanner/timeframe.py tests/test_timeframe.py
git commit -m "feat(timeframe): 周期无关 OHLCV 重采样"
```

---

## Task 2: `_detect_wyckoff_base` 4h 三段硬门

**Files:** Create `scanner/rebound_detector.py`, `tests/test_rebound_detector.py`

- [ ] **Step 1: 写失败测试** — `tests/test_rebound_detector.py`

```python
import pandas as pd

from scanner.rebound_detector import _detect_wyckoff_base

# 小 cfg：分析窗 20 根，retest 段 4 根
_CFG = {"climax_lookback": 20, "retest_window": 4, "drop_pct": 0.10,
        "vol_spike": 2.0, "dryup_ratio": 0.7, "spring_pct": 0.03,
        "retest_band": 0.25, "near_low_pct": 0.05}


def _df(bars: list[tuple]) -> pd.DataFrame:
    n = len(bars)
    ts = pd.date_range("2025-01-01", periods=n, freq="4h")
    return pd.DataFrame({
        "timestamp": ts,
        "open": [b[0] for b in bars], "high": [b[1] for b in bars],
        "low": [b[2] for b in bars], "close": [b[3] for b in bars],
        "volume": [b[4] for b in bars],
    })


def _wyckoff_bars() -> list[tuple]:
    """20 根：放量 climax 砸到 80(bar8, vol 400) → 缩量 retest 在 85(bar16-19, vol 40)
    → 末根 bar19 看涨锤子(low=85)。baseline≈均量。"""
    bars = []
    # bars 0-7: 基底 ~100, vol 100
    for _ in range(8):
        bars.append((100, 102, 98, 100, 100))
    # bar 8: 放量 climax 低点 80
    bars.append((90, 91, 80, 82, 400))
    # bars 9-15: 自 climax 缓慢回升到 ~88, vol 100
    for p in [82, 84, 86, 87, 88, 88, 87]:
        bars.append((p, p + 1, p - 1, p, 100))
    # bars 16-18: 缩量回踩 ~86, vol 40
    for p in [87, 86, 86]:
        bars.append((p, p + 1, 85.5, p, 40))
    # bar 19: 缩量看涨锤子，low=85（retest 段最低），收阳
    bars.append((88, 90, 85, 89, 40))
    return bars


def test_wyckoff_base_matches():
    base = _detect_wyckoff_base(_df(_wyckoff_bars()), _CFG)
    assert base is not None
    assert base.pattern == "pin"
    assert base.climax_low == 80.0
    assert abs(base.retest_low - 85.0) < 1e-6
    assert base.climax_vol_ratio >= 2.0
    assert base.retest_vol_ratio <= 0.7


def test_wyckoff_rejected_without_climax_volume():
    bars = _wyckoff_bars()
    bars[8] = (90, 91, 80, 82, 110)   # climax 不放量
    assert _detect_wyckoff_base(_df(bars), _CFG) is None


def test_wyckoff_rejected_when_retest_not_dry():
    bars = _wyckoff_bars()
    for i in (16, 17, 18, 19):         # retest 段放量
        o, h, l, c, _ = bars[i]
        bars[i] = (o, h, l, c, 300)
    assert _detect_wyckoff_base(_df(bars), _CFG) is None


def test_wyckoff_rejected_when_retest_too_high():
    bars = _wyckoff_bars()
    # retest 抬到 105（> climax_low 80 × 1.25 = 100，超出 band）
    for i in (16, 17, 18):
        bars[i] = (106, 107, 105, 106, 40)
    bars[19] = (108, 110, 105, 109, 40)
    assert _detect_wyckoff_base(_df(bars), _CFG) is None


def test_wyckoff_rejected_without_reversal_candle():
    bars = _wyckoff_bars()
    bars[19] = (86, 87, 85, 85.5, 40)  # 末根非看涨反转 K（小阴/无下影主导）
    assert _detect_wyckoff_base(_df(bars), _CFG) is None
```

> 注：bar19 `(88,90,85,89)`：full=5, body=1, lower_wick=min(88,89)-85=3, close_pos=(89-85)/5=0.8 → bullish pin。retest 段 bars16-19 最低 low=85（bar19），在 [80×0.97, 80×1.25]=[77.6,100] 内 ✓。

- [ ] **Step 2: 跑测试确认失败** — `.venv/bin/pytest tests/test_rebound_detector.py -v` → ImportError

- [ ] **Step 3: 实现** — `scanner/rebound_detector.py`（imports + 默认 + `_cfg_get` + `_frame` + `_Base` + `_detect_wyckoff_base`）

```python
import math
from dataclasses import dataclass
from types import MappingProxyType

import numpy as np
import pandas as pd

from scanner.timeframe import resample_ohlcv, TF_RULE
from scanner.price_action import detect_pin_bar, detect_engulfing, detect_structure_break
from scanner.signal import calculate_atr
from scanner.fib_detector import volume_ratio_score, apply_multipliers


_DEFAULTS = MappingProxyType({
    "climax_lookback": 120,
    "retest_window": 12,
    "drop_pct": 0.10,
    "vol_spike": 2.0,
    "dryup_ratio": 0.7,
    "spring_pct": 0.03,
    "retest_band": 0.25,
    "near_low_pct": 0.03,
    "confirm_timeframes": ["1h", "30m", "15m"],
    "min_align": 2,
    "sl_atr_mult": 0.3,
    "tp_r": 2.0,
    "weights": {"capit": 0.30, "dryup": 0.20, "reversal": 0.25, "confirm": 0.25},
    "pattern_mult": {},
    "min_score": 0.6,
})


def _cfg_get(cfg: dict, key: str):
    return cfg.get(key, _DEFAULTS[key]) if cfg else _DEFAULTS[key]


def _frame(df_15m: pd.DataFrame, tf: str) -> pd.DataFrame:
    """取某周期：15m 恒等返回，其余重采样。"""
    if tf == "15m":
        return df_15m
    return resample_ohlcv(df_15m, TF_RULE[tf])


@dataclass(frozen=True)
class _Base:
    climax_low: float
    retest_low: float
    drop_pct: float
    climax_vol_ratio: float
    retest_vol_ratio: float
    pattern: str        # pin | engulfing
    pa_strength: float


def _detect_wyckoff_base(df_4h: pd.DataFrame, cfg: dict) -> "_Base | None":
    """4h 序贯筑底：放量 climax → 缩量 retest(更高低) → 看涨反转 K。不满足返回 None。"""
    lookback = int(_cfg_get(cfg, "climax_lookback"))
    rw = int(_cfg_get(cfg, "retest_window"))
    win = df_4h.iloc[-lookback:] if len(df_4h) > lookback else df_4h
    if len(win) <= rw + 1:
        return None
    baseline = float(win["volume"].values.astype(float).mean())
    if baseline <= 0:
        return None

    climax_part = win.iloc[:-rw]
    retest_part = win.iloc[-rw:]

    cp_lows = climax_part["low"].values.astype(float)
    cp_vols = climax_part["volume"].values.astype(float)
    ci = int(np.argmin(cp_lows))
    climax_low = float(cp_lows[ci])
    climax_vol_ratio = float(cp_vols[ci] / baseline)
    if climax_low <= 0 or climax_vol_ratio < float(_cfg_get(cfg, "vol_spike")):
        return None

    climax_high = float(climax_part["high"].max())
    if climax_high <= 0:
        return None
    drop = (climax_high - climax_low) / climax_high
    if drop < float(_cfg_get(cfg, "drop_pct")):
        return None

    retest_low = float(retest_part["low"].min())
    lo_band = climax_low * (1 - float(_cfg_get(cfg, "spring_pct")))
    hi_band = climax_low * (1 + float(_cfg_get(cfg, "retest_band")))
    if not (lo_band <= retest_low <= hi_band):
        return None
    retest_vol_ratio = float(retest_part["volume"].values.astype(float).mean() / baseline)
    if retest_vol_ratio > float(_cfg_get(cfg, "dryup_ratio")):
        return None

    last = df_4h.iloc[-1]
    pin = detect_pin_bar(last)
    eng = detect_engulfing(df_4h.iloc[-2], last)
    pattern, pa = "", 0.0
    if pin.matched and pin.direction == "bullish":
        pattern, pa = "pin", pin.strength
    elif eng.matched and eng.direction == "bullish":
        pattern, pa = "engulfing", eng.strength
    if not pattern:
        return None
    last_low = float(last["low"])
    if retest_low <= 0 or abs(last_low - retest_low) / retest_low > float(_cfg_get(cfg, "near_low_pct")):
        return None

    return _Base(climax_low, retest_low, drop, climax_vol_ratio, retest_vol_ratio, pattern, pa)
```

- [ ] **Step 4: 跑测试确认通过** — `.venv/bin/pytest tests/test_rebound_detector.py -v` → 5 passed

- [ ] **Step 5: 提交**

```bash
git add scanner/rebound_detector.py tests/test_rebound_detector.py
git commit -m "feat(rebound): 4h 序贯筑底硬门(放量climax+缩量retest+反转K)"
```

---

## Task 3: `_rebound_confirm` 低周期 MSS 门

**Files:** Modify `scanner/rebound_detector.py`, `tests/test_rebound_detector.py`

- [ ] **Step 1: 写失败测试** — APPEND to `tests/test_rebound_detector.py`

```python
import numpy as np
from scanner.rebound_detector import _rebound_confirm


def _make_15m_breakout(n: int = 80) -> pd.DataFrame:
    ts = pd.date_range("2025-01-01", periods=n, freq="15min")
    half = n // 2
    down = list(np.linspace(120, 90, half))
    up = list(np.linspace(90, 140, n - half))
    c = np.array(down + up, dtype=float)
    return pd.DataFrame({"timestamp": ts, "open": c, "high": c + 1, "low": c - 1,
                         "close": c, "volume": np.full(n, 100.0)})


def test_rebound_confirm_counts_bullish_mss():
    cfg = {"confirm_timeframes": ["1h", "30m", "15m"], "pivot_left": 2, "pivot_right": 2}
    count, detail = _rebound_confirm(_make_15m_breakout(80), cfg)
    assert count >= 2
    assert set(detail.keys()) == {"1h", "30m", "15m"}


def test_rebound_confirm_zero_when_downtrend():
    cfg = {"confirm_timeframes": ["1h", "30m", "15m"], "pivot_left": 2, "pivot_right": 2}
    ts = pd.date_range("2025-01-01", periods=80, freq="15min")
    c = np.linspace(140, 90, 80)
    df = pd.DataFrame({"timestamp": ts, "open": c, "high": c + 1,
                       "low": c - 1, "close": c, "volume": np.full(80, 100.0)})
    count, _ = _rebound_confirm(df, cfg)
    assert count == 0
```

> `_rebound_confirm` 用 `pivot_left`/`pivot_right`（默认 5/5）；测试传 2/2。需在 `_DEFAULTS` 补 `"pivot_left": 5, "pivot_right": 5`（若 Task 2 未含则此处补上）。

- [ ] **Step 2: 跑测试确认失败** — `.venv/bin/pytest tests/test_rebound_detector.py::test_rebound_confirm_counts_bullish_mss -v` → ImportError

- [ ] **Step 3: 实现** — APPEND to `scanner/rebound_detector.py`；并确保 `_DEFAULTS` 含 `"pivot_left": 5, "pivot_right": 5`（没有则加）

```python
def _rebound_confirm(df_15m: pd.DataFrame, cfg: dict) -> tuple[int, dict]:
    """对 confirm_timeframes 各跑 MSS，bullish 记一票。返回 (count, detail)。"""
    tfs = list(_cfg_get(cfg, "confirm_timeframes"))
    pl = int(_cfg_get(cfg, "pivot_left"))
    pr = int(_cfg_get(cfg, "pivot_right"))
    count = 0
    detail: dict = {}
    for tf in tfs:
        frame = _frame(df_15m, tf)
        mss = detect_structure_break(frame, pl, pr)
        ok = bool(mss.matched and mss.direction == "bullish")
        detail[tf] = {"mss": ok}
        if ok:
            count += 1
    return count, detail
```

- [ ] **Step 4: 跑测试确认通过** — `.venv/bin/pytest tests/test_rebound_detector.py -v` → 7 passed

- [ ] **Step 5: 提交**

```bash
git add scanner/rebound_detector.py tests/test_rebound_detector.py
git commit -m "feat(rebound): 低周期 MSS 确认门"
```

---

## Task 4: `detect_rebound_setup` 组装 + 评分 + 进出场（双周期，df_15m 可空）

**Files:** Modify `scanner/rebound_detector.py`, `tests/test_rebound_detector.py`

- [ ] **Step 1: 写失败测试** — APPEND to `tests/test_rebound_detector.py`

```python
from scanner.rebound_detector import detect_rebound_setup, ReboundSetup


def test_detect_rebound_no_match_on_flat():
    flat = pd.DataFrame({
        "timestamp": pd.date_range("2025-01-01", periods=200, freq="4h"),
        "open": 100.0, "high": 100.5, "low": 99.5, "close": 100.0, "volume": 100.0,
    })
    res = detect_rebound_setup(flat, None, cfg={})
    assert isinstance(res, ReboundSetup) and res.matched is False


def test_detect_rebound_backtest_path_skips_15m_gate():
    # df_15m=None 时不套低周期门；4h 三段过即命中，confirm_count=0
    df4 = _df(_wyckoff_bars())
    res = detect_rebound_setup(df4, None, cfg=_CFG)
    assert res.matched is True
    assert res.direction == "long"
    assert res.confirm_count == 0
    # 进出场不变量
    assert res.stop_loss_price < res.entry_price < res.take_profit_price
    r = res.entry_price - res.stop_loss_price
    assert abs(res.take_profit_price - (res.entry_price + 2.0 * r)) < 1e-6
    assert 0.0 <= res.score <= 1.0
    # stop = retest_low - 0.3*ATR
    from scanner.signal import calculate_atr
    atr = calculate_atr(df4, period=14)
    assert abs(res.stop_loss_price - (85.0 - 0.3 * atr)) < 1e-6


def test_detect_rebound_live_path_needs_confirm(monkeypatch):
    # df_15m 提供但 MSS 不足 min_align → _no_match
    df4 = _df(_wyckoff_bars())
    df15 = pd.DataFrame({  # 单边下行的 15m → MSS 计 0
        "timestamp": pd.date_range("2025-01-01", periods=80, freq="15min"),
        "open": np.linspace(140, 90, 80), "high": np.linspace(141, 91, 80),
        "low": np.linspace(139, 89, 80), "close": np.linspace(140, 90, 80),
        "volume": np.full(80, 100.0),
    })
    cfg = {**_CFG, "confirm_timeframes": ["1h", "30m", "15m"], "min_align": 2,
           "pivot_left": 2, "pivot_right": 2}
    res = detect_rebound_setup(df4, df15, cfg=cfg)
    assert res.matched is False
```

- [ ] **Step 2: 跑测试确认失败** — `.venv/bin/pytest tests/test_rebound_detector.py::test_detect_rebound_no_match_on_flat -v` → ImportError

- [ ] **Step 3: 实现** — APPEND to `scanner/rebound_detector.py`

```python
@dataclass(frozen=True)
class ReboundSetup:
    matched: bool
    direction: str      # "long" | "none"
    score: float
    entry_price: float
    stop_loss_price: float
    take_profit_price: float
    climax_low: float
    retest_low: float
    drop_pct: float
    climax_vol_ratio: float
    retest_vol_ratio: float
    reversal_pattern: str
    confirm_count: int
    breakdown: dict


def _no_match() -> ReboundSetup:
    return ReboundSetup(False, "none", 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, "", 0, {})


def detect_rebound_setup(df_4h: pd.DataFrame, df_15m: pd.DataFrame | None = None,
                         cfg: dict | None = None) -> ReboundSetup:
    """4h 序贯筑底反弹（只做多）。df_15m=None（回测）跳过低周期门。"""
    cfg = cfg or {}
    base = _detect_wyckoff_base(df_4h, cfg)
    if base is None:
        return _no_match()

    if df_15m is not None:
        count, confirm_detail = _rebound_confirm(df_15m, cfg)
        if count < int(_cfg_get(cfg, "min_align")):
            return _no_match()
    else:
        count, confirm_detail = 0, {}

    drop_thr = float(_cfg_get(cfg, "drop_pct"))
    spike_thr = float(_cfg_get(cfg, "vol_spike"))
    dry_thr = float(_cfg_get(cfg, "dryup_ratio"))
    capit_score = 0.5 * (min(1.0, base.drop_pct / (2 * drop_thr)) if drop_thr > 0 else 0.0) \
        + 0.5 * (min(1.0, base.climax_vol_ratio / (2 * spike_thr)) if spike_thr > 0 else 0.0)
    dryup_score = max(0.0, min(1.0, (dry_thr - base.retest_vol_ratio) / dry_thr)) if dry_thr > 0 else 0.0
    reversal_score = base.pa_strength
    n_tf = max(1, len(list(_cfg_get(cfg, "confirm_timeframes"))))
    confirm_score = count / n_tf

    w = {**_DEFAULTS["weights"], **(_cfg_get(cfg, "weights") or {})}
    bscore = (w["capit"] * capit_score + w["dryup"] * dryup_score
              + w["reversal"] * reversal_score + w["confirm"] * confirm_score)
    score = round(apply_multipliers(bscore, base.pattern, "rebound",
                                    _cfg_get(cfg, "pattern_mult"), None), 4)

    entry = float(df_4h["close"].iloc[-1])
    atr = calculate_atr(df_4h, period=14)
    atr = atr if math.isfinite(atr) else 0.0
    stop = base.retest_low - float(_cfg_get(cfg, "sl_atr_mult")) * atr
    take = entry + float(_cfg_get(cfg, "tp_r")) * (entry - stop)

    breakdown = {
        "mode": "rebound",
        "components": [
            {"name": "放量主底", "score": round(capit_score, 4), "weight": w["capit"]},
            {"name": "缩量retest", "score": round(dryup_score, 4), "weight": w["dryup"]},
            {"name": "反转K", "score": round(reversal_score, 4), "weight": w["reversal"]},
            {"name": "低周期确认", "score": round(confirm_score, 4), "weight": w["confirm"]},
        ],
        "pattern": base.pattern,
        "climax_low": base.climax_low,
        "retest_low": base.retest_low,
        "drop_pct": round(base.drop_pct, 4),
        "climax_vol_ratio": round(base.climax_vol_ratio, 3),
        "retest_vol_ratio": round(base.retest_vol_ratio, 3),
        "confirm": confirm_detail,
        "confirm_count": count,
        "total": score,
    }
    return ReboundSetup(
        matched=True, direction="long", score=score,
        entry_price=entry, stop_loss_price=stop, take_profit_price=take,
        climax_low=base.climax_low, retest_low=base.retest_low, drop_pct=base.drop_pct,
        climax_vol_ratio=base.climax_vol_ratio, retest_vol_ratio=base.retest_vol_ratio,
        reversal_pattern=base.pattern, confirm_count=count, breakdown=breakdown,
    )
```

- [ ] **Step 4: 跑测试确认通过** — `.venv/bin/pytest tests/test_rebound_detector.py -v` → 10 passed

- [ ] **Step 5: 提交**

```bash
git add scanner/rebound_detector.py tests/test_rebound_detector.py
git commit -m "feat(rebound): detect_rebound_setup 组装+评分+2R进出场(双周期)"
```

---

## Task 5: `run_rebound` + 模式接入

**Files:** Modify `scanner/backtest.py`、`main.py`；Test `tests/test_run_rebound.py`

- [ ] **Step 1: 写失败测试** — `tests/test_run_rebound.py`

```python
import numpy as np
import pandas as pd

import main as m
from scanner.signal import SignalConfig


def _matched():
    from scanner.rebound_detector import ReboundSetup
    return ReboundSetup(True, "long", 0.8, 95.0, 78.0, 129.0, 55.0, 63.0, 0.2,
                        9.7, 0.4, "pin", 2, {"mode": "rebound"})


def test_run_rebound_fetches_4h_and_15m(monkeypatch):
    calls = []

    def fake_batch(symbols, **kwargs):
        calls.append(kwargs.get("timeframe"))
        ts4 = pd.date_range("2025-01-01", periods=50, freq="4h")
        c = np.full(50, 100.0)
        return {"AAA/USDT": pd.DataFrame({"timestamp": ts4, "open": c, "high": c + 1,
                                          "low": c - 1, "close": c, "volume": np.full(50, 100.0)})}

    monkeypatch.setattr(m, "fetch_klines_batch", fake_batch)
    monkeypatch.setattr("scanner.rebound_detector.detect_rebound_setup",
                        lambda df4, df15=None, cfg=None: _matched())

    sigs = m.run_rebound({"rebound": {}}, SignalConfig(), symbols_override=["AAA/USDT"])
    assert "4h" in calls and "15m" in calls
    assert isinstance(sigs, list) and len(sigs) >= 1
```

- [ ] **Step 2: 跑测试确认失败** — `.venv/bin/pytest tests/test_run_rebound.py -v` → AttributeError: module 'main' has no attribute 'run_rebound'

- [ ] **Step 3a: 模式常量与分发** — `scanner/backtest.py`

`MODE_FIB = "fib"` 下方加 `MODE_REBOUND = "rebound"`；把 `VALID_MODES` 改为含 `MODE_REBOUND`：
```python
VALID_MODES = (MODE_ACCUMULATION, MODE_DIVERGENCE, MODE_FIB, MODE_REBOUND)
```
`run_backtest` 分发（`if mode == MODE_FIB: ...` 之后、`raise` 之前）加：
```python
    if mode == MODE_REBOUND:
        return _run_rebound_backtest(klines, config)
```
文件末尾加占位（Task 6 替换）：
```python
def _run_rebound_backtest(klines: dict, config: dict) -> list:
    """占位：Task 6 实现。"""
    return []
```

- [ ] **Step 3b: 实现 `run_rebound`** — `main.py`（`run_fib` 之后；先 READ `run_fib` 末段确认信号生成/落库的实际写法并照搬）

```python
def run_rebound(
    config: dict,
    signal_config: SignalConfig,
    top_n: int | None = None,
    symbols_override: list[str] | None = None,
) -> list[TradeSignal]:
    """4h 筑底反弹扫描（rebound）。逆势，只做多，不套趋势门。"""
    from scanner.rebound_detector import detect_rebound_setup

    rb_cfg = config.get("rebound", {}) if isinstance(config.get("rebound"), dict) else {}
    top_n = top_n or rb_cfg.get("top_n") or config.get("top_n", 20)
    rb_min_score = rb_cfg.get("min_score")
    if rb_min_score is not None and rb_min_score != signal_config.min_score:
        signal_config = replace(signal_config, min_score=rb_min_score)

    if symbols_override:
        symbols = symbols_override
        print(f"[1/3] 使用指定的 {len(symbols)} 个交易对")
    else:
        print("[1/3] 获取Binance U本位永续与现货交集列表...")
        symbols = fetch_futures_symbols()
        print(f"       共 {len(symbols)} 个合约交易对")
    if not symbols:
        print("没有找到交易对。")
        return []

    print(f"[2/3] 拉取 4h(720) 与 15m(1500) K线（{len(symbols)}个交易对）...")
    kl_4h = fetch_klines_batch(symbols, timeframe="4h", limit=720, delay=0.5)
    kl_15m = fetch_klines_batch(symbols, timeframe="15m", limit=1500, delay=0.5)
    print(f"       4h {len(kl_4h)} 个 / 15m {len(kl_15m)} 个")

    print("[3/3] 筑底反弹检测中...")
    matches = []
    for symbol, df4 in kl_4h.items():
        df15 = kl_15m.get(symbol)
        setup = detect_rebound_setup(df4, df15, cfg=rb_cfg)
        if not setup.matched:
            continue
        matches.append({
            "symbol": symbol,
            "price": float(df4["close"].iloc[-1]),
            "drop_pct": round(setup.drop_pct, 4),
            "volume_ratio": setup.climax_vol_ratio,
            "window_days": 0,
            "score": setup.score,
            "signal_type": "筑底反弹",
            "mode": "rebound",
            "atr": calculate_atr(df4, period=signal_config.atr_period),
            "fib_entry": setup.entry_price,
            "fib_sl": setup.stop_loss_price,
            "fib_tp": setup.take_profit_price,
            "market_cap_m": 0,
            "score_breakdown": setup.breakdown,
        })
    print(f"       筑底反弹命中 {len(matches)} 个")
    if not matches:
        print("\n未找到符合条件的筑底反弹形态。")
        return []

    ranked = rank_results(matches, top_n=top_n)
    signals = build_signals_from_matches(ranked, signal_config)
    save_scan(signals, mode="rebound")
    return signals
```

> `build_signals_from_matches` 仅为占位名：READ `run_fib`（约 733-790 行）看它实际怎样把 `ranked` → `TradeSignal` 列表并 `save_scan`，**照搬同款代码**（可能是内联循环或某 helper），不要新造抽象。

- [ ] **Step 4: 跑测试确认通过** — `.venv/bin/pytest tests/test_run_rebound.py -v` → pass

- [ ] **Step 5: 回归** — `.venv/bin/pytest tests/ -q` → 仅预存 `test_sentiment_telegram` 失败，余绿。

- [ ] **Step 6: 提交**

```bash
git add scanner/backtest.py main.py tests/test_run_rebound.py
git commit -m "feat(rebound): run_rebound(4h+15m) + 模式接入(MODE_REBOUND)"
```

---

## Task 6: `_run_rebound_backtest` + 回测/优化 CLI 取 4h

**Files:** Modify `scanner/backtest.py`、`main.py`；Test `tests/test_backtest_rebound.py`

- [ ] **Step 1: 写失败测试** — `tests/test_backtest_rebound.py`

```python
import numpy as np
import pandas as pd

import scanner.backtest as bt
from scanner.backtest import run_backtest, VALID_MODES
from scanner.rebound_detector import ReboundSetup, _no_match


def test_rebound_in_valid_modes():
    assert "rebound" in VALID_MODES


def _4h(n=160):
    ts = pd.date_range("2025-01-01", periods=n, freq="4h")
    c = np.full(n, 100.0)
    return pd.DataFrame({"timestamp": ts, "open": c, "high": c + 1,
                         "low": c - 1, "close": c, "volume": np.full(n, 100.0)})


def test_rebound_backtest_records_hit(monkeypatch):
    def fake_detect(df4, df15=None, cfg=None):
        if len(df4) >= 150:   # 仅末窗命中一次
            return ReboundSetup(True, "long", 0.8, 95.0, 78.0, 129.0, 55.0, 63.0,
                                0.2, 9.7, 0.4, "pin", 0, {"mode": "rebound"})
        return _no_match()
    monkeypatch.setattr("scanner.rebound_detector.detect_rebound_setup", fake_detect)
    hits = run_backtest({"AAA/USDT": _4h()},
                        config={"rebound": {"bt_min_history": 140, "bt_dedup_gap": 6}},
                        mode="rebound")
    assert len(hits) >= 1 and hits[0].mode == "rebound"


def test_rebound_backtest_empty_when_no_match(monkeypatch):
    monkeypatch.setattr("scanner.rebound_detector.detect_rebound_setup",
                        lambda df4, df15=None, cfg=None: _no_match())
    hits = run_backtest({"AAA/USDT": _4h()},
                        config={"rebound": {"bt_min_history": 140}}, mode="rebound")
    assert hits == []
```

- [ ] **Step 2: 跑测试确认失败** — `.venv/bin/pytest tests/test_backtest_rebound.py::test_rebound_backtest_records_hit -v` → 占位返回 [] → 失败

- [ ] **Step 3a: 实现 `_run_rebound_backtest`** — 替换 Task 5 占位为：

```python
def _run_rebound_backtest(klines: dict[str, pd.DataFrame], config: dict) -> list[BacktestHit]:
    """筑底反弹滑窗回测（klines 为 4h 序列；不套 15m 门；逆势，不套趋势门）。"""
    from scanner.rebound_detector import detect_rebound_setup

    rb_cfg = config.get("rebound", {}) if isinstance(config.get("rebound"), dict) else {}
    min_history = int(rb_cfg.get("bt_min_history", 130))
    dedup_gap = int(rb_cfg.get("bt_dedup_gap", 6))

    def detect(slice_4h: pd.DataFrame):
        setup = detect_rebound_setup(slice_4h, None, cfg=rb_cfg)
        if not setup.matched:
            return None
        return True, setup.score, 0, {
            "signal_type": "筑底反弹",
            "pattern": setup.reversal_pattern,
            "climax_vol_ratio": float(setup.climax_vol_ratio),
            "retest_vol_ratio": float(setup.retest_vol_ratio),
            "volume_ratio": float(setup.climax_vol_ratio),
        }

    return _sliding_backtest(klines, detect_fn=detect, dedup_gap=dedup_gap,
                             min_history=min_history, mode_label=MODE_REBOUND)
```

- [ ] **Step 3b: 回测/优化 CLI 加 rebound 的 4h 取数** — `main.py`

`run_backtest_cli` 取数分支加 `elif`（在 fib 分支之后、`else` 之前）：
```python
    elif mode == "rebound":
        print(f"[2/3] 从Binance拉取 4h K线（120天≈720根，{len(symbols)}个交易对）...")
        klines = fetch_klines_batch(symbols, timeframe="4h", limit=720, delay=0.5)
```
对 optimize 取数分支做相同 `elif mode == "rebound"` 处理。

- [ ] **Step 4: 跑测试确认通过** — `.venv/bin/pytest tests/test_backtest_rebound.py -v` → pass

- [ ] **Step 5: 回归** — `.venv/bin/pytest tests/ -q` → 仅预存 telegram 失败，余绿。

- [ ] **Step 6: 提交**

```bash
git add scanner/backtest.py main.py tests/test_backtest_rebound.py
git commit -m "feat(rebound): 4h 回测滑窗 + CLI/optimize 4h 取数"
```

---

## Task 7: `config.yaml` rebound 块

**Files:** Modify `config.yaml`；Test `tests/test_config_rebound.py`

- [ ] **Step 1: 写失败测试** — `tests/test_config_rebound.py`

```python
import yaml


def test_config_has_rebound_block():
    d = yaml.safe_load(open("config.yaml"))
    rb = d.get("rebound")
    assert isinstance(rb, dict)
    assert rb["vol_spike"] == 2.0 and rb["dryup_ratio"] == 0.7
    assert rb["tp_r"] == 2.0 and rb["min_align"] == 2
    assert rb["confirm_timeframes"] == ["1h", "30m", "15m"]
```

- [ ] **Step 2: 跑测试确认失败** — `.venv/bin/pytest tests/test_config_rebound.py -v` → None/KeyError

- [ ] **Step 3: 加 `rebound:` 块到 `config.yaml`**（顶层，与 `fib:` 同级）

```yaml
rebound:
  climax_lookback: 120
  retest_window: 12
  drop_pct: 0.10
  vol_spike: 2.0
  dryup_ratio: 0.7
  spring_pct: 0.03
  retest_band: 0.25
  near_low_pct: 0.03
  confirm_timeframes: ["1h", "30m", "15m"]
  min_align: 2
  pivot_left: 5
  pivot_right: 5
  sl_atr_mult: 0.3
  tp_r: 2.0
  weights: {capit: 0.30, dryup: 0.20, reversal: 0.25, confirm: 0.25}
  min_score: 0.6
  top_n: 20
```

校验：`.venv/bin/python -c "import yaml; print(yaml.safe_load(open('config.yaml'))['rebound'])"`

- [ ] **Step 4: 跑测试确认通过** — `.venv/bin/pytest tests/test_config_rebound.py -v` → pass

- [ ] **Step 5: 提交**

```bash
git add config.yaml tests/test_config_rebound.py
git commit -m "feat(rebound): config.yaml 新增 rebound 配置块"
```

---

## Task 8（手动，非代码）：rebound 参数标定

- [ ] **Step 1: 跑回测看命中/胜率** — `.venv/bin/python main.py backtest --mode rebound --days 180`（4h 序贯结构，15m 门不套）。确认命中量非 0、逆势胜率可接受。
- [ ] **Step 2: 调 `vol_spike`/`dryup_ratio`/`drop_pct`/`retest_band`/`climax_lookback`/`min_align`**，必要时接 Optuna。
- [ ] **Step 3: 记录命中/胜率/参数**到 commit 或 handoff。

---

## Self-Review 记录
- **Spec 覆盖**：resample→T1；4h 三段门(放量climax/缩量retest/反转K)→T2；低周期门→T3；组装/评分/进出场/df_15m可空→T4；数据 4h+15m→T5；回测 4h 不套门→T6；CLI/optimize 4h→T6；config→T7；标定→T8。无遗漏。
- **类型一致**：`ReboundSetup`(matched/direction/score/entry_price/stop_loss_price/take_profit_price/climax_low/retest_low/drop_pct/climax_vol_ratio/retest_vol_ratio/reversal_pattern/confirm_count/breakdown)、`_Base`(climax_low/retest_low/drop_pct/climax_vol_ratio/retest_vol_ratio/pattern/pa_strength)、`detect_rebound_setup(df_4h, df_15m=None, cfg=None)`、`_detect_wyckoff_base(df_4h,cfg)`、`_rebound_confirm(df_15m,cfg)->(count,detail)`、`_frame(df_15m,tf)`、`resample_ohlcv`/`TF_RULE` 全程一致。`_no_match()` 11 字段顺序与 ReboundSetup 对齐。
- **复用而非新造**：评分用 `apply_multipliers`；信号生成/落库照搬 `run_fib`（T5 Step3b 明确）。
- **不套趋势门 / 不碰 BTC map**：run_rebound 与 _run_rebound_backtest 均不引用 `trend_gate`/`_build_btc_bullish_map`。
- **回测/live 数据差异**：回测仅 4h（df_15m=None 跳门）；live 4h+15m。已在 T4/T5/T6 体现。
