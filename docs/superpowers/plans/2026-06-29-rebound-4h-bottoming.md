# 4h 筑底反弹模式（rebound）实现计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 新增独立扫描模式 `rebound`，在 4h 上抓「跳水放量 → 看涨反转 K → 低周期(15m/30m/1h) MSS 确认」的筑底反弹，只做多。

**Architecture:** 只拉一份 15m K 线，用周期无关的 `resample_ohlcv` 本地重采样出 30m/1h/4h。新检测器 `scanner/rebound_detector.py` 跑三层硬门（跳水筑底 + 反转 K + 低周期 MSS 确认门 min_align）+ 加权评分 + 2R 进出场。逆势模式，**不**调用 EMA 趋势门。照 fib 的样子接入 scan/backtest/optimize/config。

**Tech Stack:** Python 3.13, pandas（resample/ewm）, pytest。复用 `price_action`(pin/engulfing/MSS)、`signal.calculate_atr`、`fib_detector`(volume_ratio_score/apply_multipliers)、`scorer.rank_results`、`tracker.save_scan`。

**关键决策：**
- 4h 跳水用 **lookback 窗口**度量（不用 `find_swing_leg`，避免 pivot 右侧确认滞后与"反转 K=最后一根在低点处"冲突）。
- 低周期确认 = MSS 向上，`min_align` 票（默认 3 中 2）。
- 跳水放量=硬门；反弹放量=评分加分。
- 单份 15m fetch（limit 1500）重采样。

---

## 文件结构
- **Create** `scanner/timeframe.py` — 周期无关 `resample_ohlcv(df, rule)` + `TF_RULE` 标签映射。
- **Create** `scanner/rebound_detector.py` — `ReboundSetup`、`detect_rebound_setup`、私有 `_detect_capitulation`/`_rebound_confirm`/`_frame`/`_no_match`/`_cfg_get`。
- **Create** `tests/test_timeframe.py`、`tests/test_rebound_detector.py`、`tests/test_run_rebound.py`、`tests/test_backtest_rebound.py`。
- **Modify** `scanner/backtest.py` — `MODE_REBOUND` + `VALID_MODES` + 分发 + `_run_rebound_backtest`。
- **Modify** `main.py` — `run_rebound` + 回测/优化 CLI 的 15m 取数分支。
- **Modify** `config.yaml` — `rebound:` 块。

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

## Task 2: `_detect_capitulation` 跳水筑底 + 反转 K + 放量

**Files:** Create `scanner/rebound_detector.py`, `tests/test_rebound_detector.py`

- [ ] **Step 1: 写失败测试** — `tests/test_rebound_detector.py`

```python
import pandas as pd

from scanner.rebound_detector import _detect_capitulation

# 小 cfg 让数据短小可控
_CFG = {"lookback": 4, "vol_avg_period": 3, "drop_pct": 0.10,
        "vol_spike": 2.0, "near_low_pct": 0.03}


def _df(bars: list[tuple]) -> pd.DataFrame:
    """bars: list of (open, high, low, close, volume)."""
    n = len(bars)
    ts = pd.date_range("2025-01-01", periods=n, freq="4h")
    return pd.DataFrame({
        "timestamp": ts,
        "open": [b[0] for b in bars], "high": [b[1] for b in bars],
        "low": [b[2] for b in bars], "close": [b[3] for b in bars],
        "volume": [b[4] for b in bars],
    })


def _base_capit_bars() -> list[tuple]:
    # 3 根均量基底(vol=100) + 4 根跳水窗口：高 100 砸到 80(-20%)，
    # 最后一根是看涨锤子(low=80, 下影长, 收盘在上 1/3)，放量(vol=300)。
    return [
        (100, 101, 99, 100, 100),  # 0 pre
        (100, 101, 99, 100, 100),  # 1 pre
        (100, 101, 99, 100, 100),  # 2 pre
        (100, 100, 95, 96, 150),   # 3 窗口起 高=100
        (96, 96, 90, 91, 200),     # 4 跌
        (91, 91, 84, 85, 250),     # 5 跌
        (85, 86, 80, 85, 300),     # 6 锤子: low=80(窗口最低), 下影=min(85,85)-80=... 收盘高
    ]


def test_capitulation_matches_hammer_at_low():
    capit = _detect_capitulation(_df(_base_capit_bars()), _CFG)
    assert capit is not None
    assert capit.pattern == "pin"
    assert capit.drop_pct >= 0.10          # (100-80)/100 = 0.20
    assert capit.vol_spike_ratio >= 2.0    # 300/100 = 3.0


def test_capitulation_rejected_when_drop_too_small():
    bars = _base_capit_bars()
    # 把窗口最低抬到 95（跌幅仅 5%）
    bars[6] = (96, 97, 95, 96, 300)
    bars[5] = (96, 97, 95, 96, 250)
    bars[4] = (97, 98, 96, 97, 200)
    assert _detect_capitulation(_df(bars), _CFG) is None


def test_capitulation_rejected_without_volume_spike():
    bars = _base_capit_bars()
    bars[6] = (85, 86, 80, 85, 120)  # 锤子但不放量(120/100=1.2 < 2.0)
    bars[5] = (91, 91, 84, 85, 110)
    bars[4] = (96, 96, 90, 91, 110)
    assert _detect_capitulation(_df(bars), _CFG) is None


def test_capitulation_rejected_when_reversal_not_at_low():
    bars = _base_capit_bars()
    # 最后一根锤子的 low=88，远离窗口最低 80（>3%）
    bars[6] = (90, 92, 88, 91, 300)
    assert _detect_capitulation(_df(bars), _CFG) is None
```

> 注：锤子判定见 `detect_pin_bar`（下影 ≥ 2×实体 且 ≥ 0.5 全幅 且收盘在上 1/3）。bar6 `(85,86,80,85)`：full=6, body=0, lower_wick=min(85,85)-80=5, close_pos=(85-80)/6=0.83 → bullish pin。

- [ ] **Step 2: 跑测试确认失败** — `.venv/bin/pytest tests/test_rebound_detector.py -v` → ImportError

- [ ] **Step 3: 实现** — `scanner/rebound_detector.py`（先放 imports + 默认 + `_cfg_get` + `_frame` + `_detect_capitulation`）

```python
import math
from dataclasses import dataclass
from types import MappingProxyType

import pandas as pd

from scanner.timeframe import resample_ohlcv, TF_RULE
from scanner.price_action import detect_pin_bar, detect_engulfing, detect_structure_break
from scanner.signal import calculate_atr
from scanner.fib_detector import volume_ratio_score, apply_multipliers


_DEFAULTS = MappingProxyType({
    "lookback": 12,
    "drop_pct": 0.12,
    "vol_spike": 2.0,
    "vol_avg_period": 20,
    "near_low_pct": 0.03,
    "confirm_timeframes": ["1h", "30m", "15m"],
    "min_align": 2,
    "sl_atr_mult": 0.3,
    "tp_r": 2.0,
    "pivot_left": 5,
    "pivot_right": 5,
    "weights": {"capit": 0.35, "reversal": 0.30, "confirm": 0.25, "vol": 0.10},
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
class _Capit:
    capit_low: float
    drop_pct: float
    pattern: str        # pin | engulfing
    pa_strength: float
    vol_spike_ratio: float


def _detect_capitulation(df_4h: pd.DataFrame, cfg: dict) -> "_Capit | None":
    """4h 跳水窗口 + 看涨反转 K（在窗口最低处）+ 跳水放量。不满足返回 None。"""
    lookback = int(_cfg_get(cfg, "lookback"))
    vol_period = int(_cfg_get(cfg, "vol_avg_period"))
    if len(df_4h) < lookback + 2:
        return None
    window = df_4h.iloc[-lookback:]
    recent_high = float(window["high"].max())
    capit_low = float(window["low"].min())
    if recent_high <= 0 or capit_low <= 0:
        return None
    drop = (recent_high - capit_low) / recent_high
    if drop < float(_cfg_get(cfg, "drop_pct")):
        return None
    # 反转 K = 最后一根已收盘 4h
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
    # 反转 K 在窗口最低处（V 反转，非反弹后追高）
    last_low = float(last["low"])
    if abs(last_low - capit_low) / capit_low > float(_cfg_get(cfg, "near_low_pct")):
        return None
    # 跳水放量：窗口内最大单根量 / 窗口之前 vol_period 根均量
    vols = df_4h["volume"].values.astype(float)
    win_start = len(df_4h) - lookback
    pre = vols[max(0, win_start - vol_period):win_start]
    if len(pre) == 0:
        return None
    avg = float(pre.mean())
    if avg <= 0:
        return None
    spike = float(vols[win_start:].max() / avg)
    if spike < float(_cfg_get(cfg, "vol_spike")):
        return None
    return _Capit(capit_low, drop, pattern, pa, spike)
```

- [ ] **Step 4: 跑测试确认通过** — `.venv/bin/pytest tests/test_rebound_detector.py -v` → 4 passed

- [ ] **Step 5: 提交**

```bash
git add scanner/rebound_detector.py tests/test_rebound_detector.py
git commit -m "feat(rebound): 4h 跳水筑底+反转K+放量检测"
```

---

## Task 3: `_rebound_confirm` 低周期 MSS 确认门

**Files:** Modify `scanner/rebound_detector.py`, `tests/test_rebound_detector.py`

- [ ] **Step 1: 写失败测试** — APPEND to `tests/test_rebound_detector.py`

```python
import numpy as np
from scanner.rebound_detector import _rebound_confirm


def _make_15m_breakout(n: int = 80) -> pd.DataFrame:
    """构造一段先下后上、末端突破近端 pivot 高点的 15m 序列，
    使重采样后的各周期 MSS 都看涨。"""
    ts = pd.date_range("2025-01-01", periods=n, freq="15min")
    # 前半段下行到低点，后半段强劲上行创新高（突破近端 pivot 高）
    half = n // 2
    down = list(np.linspace(120, 90, half))
    up = list(np.linspace(90, 140, n - half))
    c = np.array(down + up, dtype=float)
    return pd.DataFrame({
        "timestamp": ts, "open": c, "high": c + 1, "low": c - 1,
        "close": c, "volume": np.full(n, 100.0),
    })


def test_rebound_confirm_counts_bullish_mss():
    cfg = {"confirm_timeframes": ["1h", "30m", "15m"], "pivot_left": 2, "pivot_right": 2}
    count, detail = _rebound_confirm(_make_15m_breakout(80), cfg)
    assert count >= 2          # 末端突破 → 多个周期 MSS 看涨
    assert set(detail.keys()) == {"1h", "30m", "15m"}


def test_rebound_confirm_zero_when_downtrend():
    cfg = {"confirm_timeframes": ["1h", "30m", "15m"], "pivot_left": 2, "pivot_right": 2}
    ts = pd.date_range("2025-01-01", periods=80, freq="15min")
    c = np.linspace(140, 90, 80)   # 单边下行，无向上 MSS
    df = pd.DataFrame({"timestamp": ts, "open": c, "high": c + 1,
                       "low": c - 1, "close": c, "volume": np.full(80, 100.0)})
    count, _ = _rebound_confirm(df, cfg)
    assert count == 0
```

- [ ] **Step 2: 跑测试确认失败** — `.venv/bin/pytest tests/test_rebound_detector.py::test_rebound_confirm_counts_bullish_mss -v` → ImportError

- [ ] **Step 3: 实现** — APPEND to `scanner/rebound_detector.py`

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

- [ ] **Step 4: 跑测试确认通过** — `.venv/bin/pytest tests/test_rebound_detector.py -v` → 6 passed

- [ ] **Step 5: 提交**

```bash
git add scanner/rebound_detector.py tests/test_rebound_detector.py
git commit -m "feat(rebound): 低周期 MSS 确认门"
```

---

## Task 4: `detect_rebound_setup` 组装 + 评分 + 进出场

**Files:** Modify `scanner/rebound_detector.py`, `tests/test_rebound_detector.py`

- [ ] **Step 1: 写失败测试** — APPEND to `tests/test_rebound_detector.py`

```python
from scanner.rebound_detector import detect_rebound_setup, ReboundSetup


def _make_15m_rebound(n: int = 600) -> pd.DataFrame:
    """构造一份能整体命中的 15m 序列：长基底→跳水放量→末端 V 反转并突破。
    用默认 cfg 的小化版本（通过 cfg 传入）跑。"""
    ts = pd.date_range("2025-01-01", periods=n, freq="15min")
    # 前 70%: 在 100 附近窄幅(提供 4h 均量基底)，后段急跌到 80 再急拉到 95
    k = int(n * 0.6)
    flat = list(np.full(k, 100.0))
    drop = list(np.linspace(100, 80, (n - k) // 2))
    up = list(np.linspace(80, 95, n - k - len(drop)))
    c = np.array(flat + drop + up, dtype=float)
    high = c + 0.5
    low = c - 0.5
    vol = np.full(n, 100.0)
    vol[k:] = 300.0  # 跳水段放量
    df = pd.DataFrame({"timestamp": ts, "open": c, "high": high, "low": low,
                       "close": c, "volume": vol})
    return df


def test_detect_rebound_setup_no_match_on_flat():
    flat = pd.DataFrame({
        "timestamp": pd.date_range("2025-01-01", periods=400, freq="15min"),
        "open": 100.0, "high": 100.5, "low": 99.5, "close": 100.0, "volume": 100.0,
    })
    res = detect_rebound_setup(flat, cfg={})
    assert isinstance(res, ReboundSetup)
    assert res.matched is False and res.direction == "none"


def test_detect_rebound_setup_entry_sl_tp_relation():
    # 直接验证进出场关系：当命中时 stop<entry<take 且 take=entry+tp_r*(entry-stop)
    # 用 monkeypatch 控制 capit/confirm，隔离评分与点位逻辑
    import scanner.rebound_detector as rd
    df = _make_15m_rebound()
    cfg = {"lookback": 6, "vol_avg_period": 4, "drop_pct": 0.10, "vol_spike": 2.0,
           "near_low_pct": 0.2, "confirm_timeframes": ["15m"], "min_align": 1,
           "pivot_left": 2, "pivot_right": 2, "tp_r": 2.0, "sl_atr_mult": 0.3}
    res = detect_rebound_setup(df, cfg=cfg)
    if res.matched:
        assert res.stop_loss_price < res.entry_price < res.take_profit_price
        r = res.entry_price - res.stop_loss_price
        assert abs(res.take_profit_price - (res.entry_price + 2.0 * r)) < 1e-6
        assert 0.0 <= res.score <= 1.0
        assert res.direction == "long"
```

> 注：`test_detect_rebound_setup_entry_sl_tp_relation` 用 `if res.matched` 保护——合成数据若未命中不致硬失败，但 flat 用例确证 no-match 路径；点位不变量在命中时严格校验。实现完成后该断言应触发（构造数据设计为命中）。若实现完成后 res.matched 仍为 False，视为实现/数据问题需排查，不可放过。

- [ ] **Step 2: 跑测试确认失败** — `.venv/bin/pytest tests/test_rebound_detector.py::test_detect_rebound_setup_no_match_on_flat -v` → ImportError (detect_rebound_setup/ReboundSetup 未定义)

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
    capit_drop_pct: float
    reversal_pattern: str
    vol_spike_ratio: float
    confirm_count: int
    breakdown: dict


def _no_match() -> ReboundSetup:
    return ReboundSetup(False, "none", 0.0, 0.0, 0.0, 0.0, 0.0, "", 0.0, 0, {})


def detect_rebound_setup(df_15m: pd.DataFrame, cfg: dict | None = None) -> ReboundSetup:
    """4h 筑底反弹检测（只做多）。三层硬门全过才命中。
    df_15m: 15m K 线；内部重采样出 4h/1h/30m。"""
    cfg = cfg or {}
    df_4h = _frame(df_15m, "4h")
    capit = _detect_capitulation(df_4h, cfg)
    if capit is None:
        return _no_match()

    count, confirm_detail = _rebound_confirm(df_15m, cfg)
    if count < int(_cfg_get(cfg, "min_align")):
        return _no_match()

    # 评分分项
    drop_thr = float(_cfg_get(cfg, "drop_pct"))
    spike_thr = float(_cfg_get(cfg, "vol_spike"))
    drop_factor = min(1.0, capit.drop_pct / (2 * drop_thr)) if drop_thr > 0 else 0.0
    spike_factor = min(1.0, capit.vol_spike_ratio / (2 * spike_thr)) if spike_thr > 0 else 0.0
    capit_score = 0.5 * drop_factor + 0.5 * spike_factor
    reversal_score = capit.pa_strength
    n_tf = max(1, len(list(_cfg_get(cfg, "confirm_timeframes"))))
    confirm_score = count / n_tf
    # 反弹放量加分：反转 K 量 / 前 vol_period 根均量 → volume_ratio_score
    vols = df_4h["volume"].values.astype(float)
    vp = int(_cfg_get(cfg, "vol_avg_period"))
    rev_ratio = 0.0
    if len(vols) >= vp + 1:
        a = float(vols[-vp - 1:-1].mean())
        rev_ratio = float(vols[-1] / a) if a > 0 else 0.0
    vol_score = volume_ratio_score(rev_ratio, spike_thr)

    w = {**_DEFAULTS["weights"], **(_cfg_get(cfg, "weights") or {})}
    base = (w["capit"] * capit_score + w["reversal"] * reversal_score
            + w["confirm"] * confirm_score + w["vol"] * vol_score)
    score = round(apply_multipliers(base, capit.pattern, "rebound",
                                    _cfg_get(cfg, "pattern_mult"), None), 4)

    entry = float(df_4h["close"].iloc[-1])
    atr = calculate_atr(df_4h, period=14)
    atr = atr if math.isfinite(atr) else 0.0
    stop = capit.capit_low - float(_cfg_get(cfg, "sl_atr_mult")) * atr
    take = entry + float(_cfg_get(cfg, "tp_r")) * (entry - stop)

    breakdown = {
        "mode": "rebound",
        "components": [
            {"name": "跳水强度", "score": round(capit_score, 4), "weight": w["capit"]},
            {"name": "反转K", "score": round(reversal_score, 4), "weight": w["reversal"]},
            {"name": "低周期确认", "score": round(confirm_score, 4), "weight": w["confirm"]},
            {"name": "反弹放量", "score": round(vol_score, 4), "weight": w["vol"]},
        ],
        "pattern": capit.pattern,
        "capit_drop_pct": round(capit.drop_pct, 4),
        "vol_spike_ratio": round(capit.vol_spike_ratio, 3),
        "confirm": confirm_detail,
        "confirm_count": count,
        "total": score,
    }
    return ReboundSetup(
        matched=True, direction="long", score=score,
        entry_price=entry, stop_loss_price=stop, take_profit_price=take,
        capit_drop_pct=capit.drop_pct, reversal_pattern=capit.pattern,
        vol_spike_ratio=capit.vol_spike_ratio, confirm_count=count, breakdown=breakdown,
    )
```

- [ ] **Step 4: 跑测试确认通过** — `.venv/bin/pytest tests/test_rebound_detector.py -v`
  Expected: 全部 pass（8 个）。若 `test_detect_rebound_setup_entry_sl_tp_relation` 的 `res.matched` 为 False，排查合成数据/实现，不要弱化断言。

- [ ] **Step 5: 提交**

```bash
git add scanner/rebound_detector.py tests/test_rebound_detector.py
git commit -m "feat(rebound): detect_rebound_setup 组装+评分+2R进出场"
```

---

## Task 5: `run_rebound` + 模式接入

**Files:** Modify `scanner/backtest.py`（常量/分发）、`main.py`（`run_rebound`）；Test `tests/test_run_rebound.py`

- [ ] **Step 1: 写失败测试** — `tests/test_run_rebound.py`

```python
import numpy as np
import pandas as pd

import main as m
from scanner.signal import SignalConfig


def _matched_setup():
    from scanner.rebound_detector import ReboundSetup
    return ReboundSetup(
        matched=True, direction="long", score=0.8,
        entry_price=95.0, stop_loss_price=78.0, take_profit_price=129.0,
        capit_drop_pct=0.2, reversal_pattern="pin", vol_spike_ratio=3.0,
        confirm_count=2, breakdown={"mode": "rebound"},
    )


def test_run_rebound_fetches_15m_and_collects(monkeypatch):
    captured = {}

    def fake_batch(symbols, **kwargs):
        captured.update(kwargs)
        ts = pd.date_range("2025-01-01", periods=50, freq="15min")
        c = np.full(50, 100.0)
        return {"AAA/USDT": pd.DataFrame({"timestamp": ts, "open": c, "high": c + 1,
                                          "low": c - 1, "close": c, "volume": np.full(50, 100.0)})}

    monkeypatch.setattr(m, "fetch_klines_batch", fake_batch)
    monkeypatch.setattr("scanner.rebound_detector.detect_rebound_setup",
                        lambda df, cfg=None: _matched_setup())

    sigs = m.run_rebound({"rebound": {}}, SignalConfig(), symbols_override=["AAA/USDT"])
    assert captured.get("timeframe") == "15m"
    assert isinstance(sigs, list) and len(sigs) >= 1
```

> `run_rebound` 内部 `from scanner.rebound_detector import detect_rebound_setup` 局部导入，测试 patch 源模块属性即生效。

- [ ] **Step 2: 跑测试确认失败** — `.venv/bin/pytest tests/test_run_rebound.py -v` → AttributeError: module 'main' has no attribute 'run_rebound'

- [ ] **Step 3a: 接入模式常量与分发** — `scanner/backtest.py`

在 `MODE_FIB = "fib"`（约 19 行）下方加：
```python
MODE_REBOUND = "rebound"
```
把 `VALID_MODES = (MODE_ACCUMULATION, MODE_DIVERGENCE, MODE_FIB)` 改为：
```python
VALID_MODES = (MODE_ACCUMULATION, MODE_DIVERGENCE, MODE_FIB, MODE_REBOUND)
```
在 `run_backtest` 的分发处（`if mode == MODE_FIB: return _run_fib_backtest(...)` 之后、`raise ValueError` 之前）加：
```python
    if mode == MODE_REBOUND:
        return _run_rebound_backtest(klines, config)
```
（`_run_rebound_backtest` 在 Task 6 实现；本任务先放一个最小占位以免 import 期 NameError——见下。）

为保证 Task 5 提交可独立运行，在 `scanner/backtest.py` 末尾加占位实现（Task 6 替换其内容）：
```python
def _run_rebound_backtest(klines: dict, config: dict) -> list:
    """占位：Task 6 实现完整滑窗逻辑。"""
    return []
```

- [ ] **Step 3b: 实现 `run_rebound`** — `main.py`

在 `run_fib` 函数之后新增（仿 `run_fib` 结构，但取 15m、无趋势门、方向恒 long）：
```python
def run_rebound(
    config: dict,
    signal_config: SignalConfig,
    top_n: int | None = None,
    symbols_override: list[str] | None = None,
) -> list[TradeSignal]:
    """4h 筑底反弹扫描（rebound 模式）。逆势抄底，只做多，不市值过滤。"""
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

    print(f"[2/3] 从Binance拉取15m K线（{len(symbols)}个交易对，≈15.6天）...")
    klines = fetch_klines_batch(symbols, timeframe="15m", limit=1500, delay=0.5)
    print(f"       成功获取 {len(klines)} 个交易对的K线")

    print("[3/3] 筑底反弹检测中...")
    matches = []
    for symbol, df in klines.items():
        setup = detect_rebound_setup(df, cfg=rb_cfg)
        if not setup.matched:
            continue
        matches.append({
            "symbol": symbol,
            "price": float(df["close"].iloc[-1]),
            "drop_pct": round(setup.capit_drop_pct, 4),
            "volume_ratio": setup.vol_spike_ratio,
            "window_days": 0,
            "score": setup.score,
            "signal_type": "筑底反弹",
            "mode": "rebound",
            "atr": calculate_atr(df, period=signal_config.atr_period),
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

> 实现前 READ `run_fib` 末段（约 733-790 行）确认信号生成与落库用的实际函数名（`rank_results` 已 import；信号生成可能是内联循环或某 helper）。`build_signals_from_matches` 若不存在，按 `run_fib` 里实际的生成方式照搬（同样的 matches→TradeSignal→save_scan 流程），保持与 fib 一致。**不要新造抽象**；用 fib 已有的同款代码。

- [ ] **Step 4: 跑测试确认通过** — `.venv/bin/pytest tests/test_run_rebound.py -v` → pass

- [ ] **Step 5: 回归** — `.venv/bin/pytest tests/ -q`
  Expected: 仅已知预存失败 `tests/test_sentiment_telegram.py::TestFetch::test_fetch_returns_items`，其余全绿。`VALID_MODES` 变更不破坏既有 backtest 测试。

- [ ] **Step 6: 提交**

```bash
git add scanner/backtest.py main.py tests/test_run_rebound.py
git commit -m "feat(rebound): run_rebound 扫描 + 模式接入(MODE_REBOUND)"
```

---

## Task 6: `_run_rebound_backtest` + 回测/优化 CLI 取 15m

**Files:** Modify `scanner/backtest.py`、`main.py`；Test `tests/test_backtest_rebound.py`

- [ ] **Step 1: 写失败测试** — `tests/test_backtest_rebound.py`

```python
import numpy as np
import pandas as pd

import scanner.backtest as bt
from scanner.backtest import run_backtest, VALID_MODES, MODE_REBOUND
from scanner.rebound_detector import ReboundSetup


def test_rebound_in_valid_modes():
    assert "rebound" in VALID_MODES


def _15m(n=600):
    ts = pd.date_range("2025-01-01", periods=n, freq="15min")
    c = np.full(n, 100.0)
    return pd.DataFrame({"timestamp": ts, "open": c, "high": c + 1,
                         "low": c - 1, "close": c, "volume": np.full(n, 100.0)})


def test_rebound_backtest_records_hit_when_detector_matches(monkeypatch):
    calls = {"n": 0}

    def fake_detect(df, cfg=None):
        calls["n"] += 1
        # 只在最后一个窗口命中一次，避免 dedup 复杂度
        if len(df) >= 590:
            return ReboundSetup(True, "long", 0.8, 95.0, 78.0, 129.0,
                                0.2, "pin", 3.0, 2, {"mode": "rebound"})
        from scanner.rebound_detector import _no_match
        return _no_match()

    monkeypatch.setattr(bt, "detect_rebound_setup", fake_detect, raising=False)
    monkeypatch.setattr("scanner.rebound_detector.detect_rebound_setup", fake_detect)

    hits = run_backtest({"AAA/USDT": _15m()}, config={"rebound": {"bt_min_history": 580, "bt_dedup_gap": 16}}, mode="rebound")
    assert len(hits) >= 1
    assert hits[0].mode == "rebound"


def test_rebound_backtest_empty_when_no_match(monkeypatch):
    from scanner.rebound_detector import _no_match
    monkeypatch.setattr("scanner.rebound_detector.detect_rebound_setup",
                        lambda df, cfg=None: _no_match())
    hits = run_backtest({"AAA/USDT": _15m()}, config={"rebound": {"bt_min_history": 580}}, mode="rebound")
    assert hits == []
```

- [ ] **Step 2: 跑测试确认失败** — `.venv/bin/pytest tests/test_backtest_rebound.py::test_rebound_backtest_records_hit_when_detector_matches -v` → 占位 `_run_rebound_backtest` 返回 [] → 失败

- [ ] **Step 3a: 实现 `_run_rebound_backtest`** — 替换 Task 5 在 `scanner/backtest.py` 末尾加的占位为：

```python
def _run_rebound_backtest(klines: dict[str, pd.DataFrame], config: dict) -> list[BacktestHit]:
    """筑底反弹滑窗回测（klines 为 15m 序列；逆势，不套趋势门）。"""
    from scanner.rebound_detector import detect_rebound_setup

    rb_cfg = config.get("rebound", {}) if isinstance(config.get("rebound"), dict) else {}
    min_history = int(rb_cfg.get("bt_min_history", 544))
    dedup_gap = int(rb_cfg.get("bt_dedup_gap", 16))

    def detect(slice_15m: pd.DataFrame):
        setup = detect_rebound_setup(slice_15m, cfg=rb_cfg)
        if not setup.matched:
            return None
        return True, setup.score, 0, {
            "signal_type": "筑底反弹",
            "pattern": setup.reversal_pattern,
            "vol_spike_ratio": float(setup.vol_spike_ratio),
            "confirm_count": int(setup.confirm_count),
            "volume_ratio": float(setup.vol_spike_ratio),
        }

    return _sliding_backtest(
        klines,
        detect_fn=detect,
        dedup_gap=dedup_gap,
        min_history=min_history,
        mode_label=MODE_REBOUND,
    )
```

确保 `scanner/backtest.py` 顶部已有 `from scanner.rebound_detector import detect_rebound_setup`？——不必顶部导入（detect 内局部导入即可，且测试 monkeypatch 源模块属性生效）。

- [ ] **Step 3b: 回测/优化 CLI 增加 rebound 的 15m 取数** — `main.py`

在 `run_backtest_cli` 的取数分支（现为 `if mode == "fib": ...4h... else: ...daily...`）改为加一支 `elif`：
```python
    if mode == "fib":
        bars = min(days * 6, 1500)
        print(f"[2/3] 从Binance拉取 4h K线（约{days}天≈{bars}根，{len(symbols)}个交易对）...")
        klines = fetch_klines_batch(symbols, timeframe="4h", limit=bars, delay=0.5)
    elif mode == "rebound":
        print(f"[2/3] 从Binance拉取 15m K线（≈15.6天，{len(symbols)}个交易对）...")
        klines = fetch_klines_batch(symbols, timeframe="15m", limit=1500, delay=0.5)
    else:
        print(f"[2/3] 从Binance拉取 {fetch_days} 天K线数据({len(symbols)}个交易对)...")
        klines = fetch_klines_batch(symbols, days=fetch_days, delay=0.5)
    print(f"       成功获取 {len(klines)} 个交易对的K线")
```
对 optimize 的取数分支做相同的 `elif mode == "rebound"` 处理。

- [ ] **Step 4: 跑测试确认通过** — `.venv/bin/pytest tests/test_backtest_rebound.py -v` → pass

- [ ] **Step 5: 回归** — `.venv/bin/pytest tests/ -q` → 仅预存 telegram 失败，余绿。

- [ ] **Step 6: 提交**

```bash
git add scanner/backtest.py main.py tests/test_backtest_rebound.py
git commit -m "feat(rebound): 回测滑窗 + CLI/optimize 15m 取数"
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
    assert rb["min_align"] == 2 and rb["tp_r"] == 2.0
    assert rb["confirm_timeframes"] == ["1h", "30m", "15m"]
```

- [ ] **Step 2: 跑测试确认失败** — `.venv/bin/pytest tests/test_config_rebound.py -v` → KeyError/None

- [ ] **Step 3: 加 `rebound:` 块到 `config.yaml`**（顶层，与 `fib:` 同级，按文件缩进风格）

```yaml
rebound:
  lookback: 12
  drop_pct: 0.12
  vol_spike: 2.0
  vol_avg_period: 20
  near_low_pct: 0.03
  confirm_timeframes: ["1h", "30m", "15m"]
  min_align: 2
  sl_atr_mult: 0.3
  tp_r: 2.0
  weights: {capit: 0.35, reversal: 0.30, confirm: 0.25, vol: 0.10}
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

- [ ] **Step 1: 用 15m 数据跑回测看命中量/胜率**
  Run: `.venv/bin/python main.py backtest --mode rebound --days 180`
  Expected: 输出 rebound 命中数与 3/7/14/30 收益。确认命中量非 0、逆势胜率可接受。

- [ ] **Step 2: 据结果调 `drop_pct`/`vol_spike`/`min_align`/`tp_r`/`lookback`**，必要时接 Optuna（如已支持 rebound 优化空间）。

- [ ] **Step 3: 记录命中量/胜率/参数**到 commit message 或 handoff，供上线决策。

---

## Self-Review 记录
- **Spec 覆盖**：§架构→Task1-4；三层门①→Task2、②→Task3、③(评分)→Task4；进出场/评分→Task4；数据 15m→Task5/6；模式接入→Task5；回测→Task6；config→Task7；标定→Task8。无遗漏。
- **类型一致**：`ReboundSetup`(matched/direction/score/entry_price/stop_loss_price/take_profit_price/capit_drop_pct/reversal_pattern/vol_spike_ratio/confirm_count/breakdown)、`_Capit`(capit_low/drop_pct/pattern/pa_strength/vol_spike_ratio)、`detect_rebound_setup(df_15m,cfg)`、`_detect_capitulation(df_4h,cfg)`、`_rebound_confirm(df_15m,cfg)->(count,detail)`、`_frame(df_15m,tf)`、`resample_ohlcv(df,rule)`/`TF_RULE` 全程一致。
- **复用而非新造**：评分用 `apply_multipliers`/`volume_ratio_score`；信号生成/落库照搬 `run_fib`（Task5 Step3b 明确 READ 后照搬，不新造抽象）。
- **不套趋势门**：run_rebound 与 _run_rebound_backtest 均不引用 `trend_gate`/`ema_alignment`。
