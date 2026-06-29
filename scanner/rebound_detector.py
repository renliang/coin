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
    "pivot_left": 5,
    "pivot_right": 5,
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
