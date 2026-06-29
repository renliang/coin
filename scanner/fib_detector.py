import math
from dataclasses import dataclass
from types import MappingProxyType

import pandas as pd

from scanner.fib import find_swing_leg, compute_fib_levels, nearest_retracement
from scanner.price_action import detect_pin_bar, detect_engulfing, detect_structure_break
from scanner.signal import calculate_atr


@dataclass(frozen=True)
class FibSetup:
    matched: bool
    signal_type: str   # 斐波回调多/空 | 结构突破多/空 | ""
    direction: str     # "long" | "short" | "none"
    score: float
    entry_price: float
    stop_loss_price: float
    take_profit_price: float
    fib_ratio: float
    pattern: str       # pin | engulfing | mss
    volume_ratio: float
    structure_aligned: bool
    breakdown: dict


def _fib_score(ratio: float, golden_zone: tuple[float, float]) -> float:
    """落在黄金区 [lo, hi] 得 1.0；区外按到最近边界的距离线性衰减，下限 0.4。"""
    lo, hi = golden_zone
    if lo <= ratio <= hi:
        return 1.0
    dist = (lo - ratio) if ratio < lo else (ratio - hi)
    return max(0.4, 1.0 - dist * 1.5)


def apply_multipliers(
    base: float,
    pattern: str,
    signal_type: str,
    pattern_mult: dict | None = None,
    type_mult: dict | None = None,
) -> float:
    """线性加权分 × 形态乘子 × 信号类型乘子；缺省键取 1.0。
    结果钳制到 [0, 1]，守住评分区间不变量（乘子可 >1.0，故需上限）。"""
    pm = (pattern_mult or {}).get(pattern, 1.0)
    tm = (type_mult or {}).get(signal_type, 1.0)
    return min(1.0, base * pm * tm)


def volume_ratio_score(ratio: float, spike_ratio: float) -> float:
    """纯量比打分：放量(ratio>=spike_ratio)从 0.5 起升，达 1.5×spike_ratio 记 1.0；
    缩量(ratio<spike_ratio)给部分分(<0.5)。"""
    if spike_ratio <= 0:
        return 0.0
    if ratio >= spike_ratio:
        return min(1.0, 0.5 + 0.5 * (ratio - spike_ratio) / (spike_ratio * 0.5))
    return max(0.0, ratio / spike_ratio) * 0.5


def _volume_score(df: pd.DataFrame, period: int, spike_ratio: float) -> tuple[float, float]:
    """返回 (ratio, score)。ratio = 末根量 / 前 period 根均量。"""
    if period <= 0:
        return 0.0, 0.0
    vols = df["volume"].astype(float)
    if len(vols) < period + 1:
        return 0.0, 0.0
    last = float(vols.iloc[-1])
    avg = float(vols.iloc[-period - 1:-1].mean())
    if avg <= 0:
        return 0.0, 0.0
    ratio = last / avg
    return ratio, volume_ratio_score(ratio, spike_ratio)


def _no_match() -> FibSetup:
    return FibSetup(False, "", "none", 0.0, 0.0, 0.0, 0.0, 0.0, "", 0.0, False, {})


_DEFAULTS = MappingProxyType({
    "retracement_levels": [0.382, 0.5, 0.618, 0.786],
    "extension_levels": [1.272, 1.618],
    "golden_zone": [0.5, 0.618],
    "fib_tolerance": 0.015,
    "pivot_left": 5,
    "pivot_right": 5,
    "min_swing_pct": 0.10,
    "max_retracement": 0.65,  # 硬过滤：fib_ratio 超过此阈值（如 0.786 深回撤）一律拒绝
    "volume_spike_ratio": 1.2,
    "volume_avg_period": 20,
    "structure_lookback": 10,
    "weights": {"price_action": 0.35, "fib": 0.25, "volume": 0.25, "structure": 0.15},
    "pattern_mult": {},
    "type_mult": {},
})


def _cfg_get(cfg: dict, key: str) -> object:
    return cfg.get(key, _DEFAULTS[key]) if cfg else _DEFAULTS[key]


_OPTIMIZED_CFG: dict | None = None  # None = 尚未加载；进程内文件不变，故可缓存


def _load_optimized_cfg() -> dict:
    """读取 fib_optimized.json，转成 cfg 片段；无则空 dict（回退代码默认）。
    进程内缓存，避免回测数万次重复读盘。测试用 _clear_optimized_cfg_cache() 重置。"""
    global _OPTIMIZED_CFG
    if _OPTIMIZED_CFG is None:
        from scanner.optimize.fib_optimizer import load_fib_params, is_healthy
        p = load_fib_params()
        # 止血（守卫C）：未通过样本外验收的过拟合废参一律忽略，回退代码默认。
        if p is not None and not is_healthy(p):
            p = None
        _OPTIMIZED_CFG = {} if p is None else {
            "weights": {"price_action": p.w_pa, "fib": p.w_fib,
                        "volume": p.w_vol, "structure": p.w_struct},
            "golden_zone": [p.golden_zone_lo, p.golden_zone_hi],
            "volume_spike_ratio": p.volume_spike_ratio,
            "pattern_mult": p.pattern_mult,
            "type_mult": p.type_mult,
            "min_score": p.min_score,
        }
    return _OPTIMIZED_CFG


def _clear_optimized_cfg_cache() -> None:
    """仅测试用：重置缓存，使 monkeypatch 生效。"""
    global _OPTIMIZED_CFG
    _OPTIMIZED_CFG = None


def detect_fib_setup(
    df: pd.DataFrame,
    direction: str = "both",
    cfg: dict | None = None,
) -> FibSetup:
    """斐波回调反转 setup（场景A）。
    价格行为(pin/engulfing)+成交量=信号；斐波回调位=入场点。
    direction: both | long_only | short_only。
    """
    cfg = {**_load_optimized_cfg(), **(cfg or {})}
    if direction not in {"both", "long_only", "short_only"}:
        raise ValueError(f"direction must be both/long_only/short_only, got {direction!r}")
    leg = find_swing_leg(
        df,
        pivot_left=_cfg_get(cfg, "pivot_left"),
        pivot_right=_cfg_get(cfg, "pivot_right"),
        min_swing_pct=_cfg_get(cfg, "min_swing_pct"),
    )
    if leg is None:
        return _no_match()

    cand_dir = "long" if leg.direction == "up" else "short"
    if direction == "long_only" and cand_dir != "long":
        return _no_match()
    if direction == "short_only" and cand_dir != "short":
        return _no_match()

    fib = compute_fib_levels(
        leg,
        _cfg_get(cfg, "retracement_levels"),
        _cfg_get(cfg, "extension_levels"),
    )
    price = float(df["close"].iloc[-1])
    hit = nearest_retracement(fib, price, _cfg_get(cfg, "fib_tolerance"))
    if hit is None:
        return _no_match()
    fib_ratio, fib_level = hit
    # 硬过滤：深回撤（fib_ratio > max_retracement，默认 0.65）胜率最差，
    # 回调/突破两条路径均拒绝（此处在 _detect_breakout_retrace 调用之前，一闸通杀）。
    if fib_ratio > _cfg_get(cfg, "max_retracement"):
        return _no_match()

    want = "bullish" if cand_dir == "long" else "bearish"
    pin = detect_pin_bar(df.iloc[-1])
    eng = detect_engulfing(df.iloc[-2], df.iloc[-1]) if len(df) >= 2 else None
    pattern = ""
    pa_strength = 0.0
    if pin.matched and pin.direction == want:
        pattern, pa_strength = "pin", pin.strength
    elif eng is not None and eng.matched and eng.direction == want:
        pattern, pa_strength = "engulfing", eng.strength
    if not pattern:
        return _detect_breakout_retrace(df, leg, fib, hit, cand_dir, direction, cfg)

    vol_ratio, vol_score = _volume_score(
        df,
        _cfg_get(cfg, "volume_avg_period"),
        _cfg_get(cfg, "volume_spike_ratio"),
    )

    mss = detect_structure_break(df, _cfg_get(cfg, "pivot_left"), _cfg_get(cfg, "pivot_right"))
    structure_aligned = mss.matched and mss.direction == want
    struct_score = 1.0 if structure_aligned else 0.5

    signal_type = "斐波回调多" if cand_dir == "long" else "斐波回调空"
    w = {**_DEFAULTS["weights"], **_cfg_get(cfg, "weights")}
    fib_sub = _fib_score(fib_ratio, tuple(_cfg_get(cfg, "golden_zone")))
    base = (
        w["price_action"] * pa_strength
        + w["fib"] * fib_sub
        + w["volume"] * vol_score
        + w["structure"] * struct_score
    )
    score = round(
        apply_multipliers(base, pattern, signal_type,
                          _cfg_get(cfg, "pattern_mult"), _cfg_get(cfg, "type_mult")),
        4,
    )

    atr = calculate_atr(df, period=14)
    atr = atr if math.isfinite(atr) else 0.0
    last_low = float(df["low"].iloc[-1])
    last_high = float(df["high"].iloc[-1])
    entry = fib_level
    if cand_dir == "long":
        stop = min(last_low, leg.low) - 0.3 * atr
        take = leg.high
    else:
        stop = max(last_high, leg.high) + 0.3 * atr
        take = leg.low

    breakdown = {
        "mode": "fib",
        "setup": "pullback",
        "components": [
            {"name": "价格行为", "score": pa_strength, "weight": w["price_action"]},
            {"name": "斐波精度", "score": fib_sub, "weight": w["fib"]},
            {"name": "成交量", "score": vol_score, "weight": w["volume"]},
            {"name": "结构对齐", "score": struct_score, "weight": w["structure"]},
        ],
        "pattern": pattern,
        "fib_ratio": fib_ratio,
        "volume_ratio": round(vol_ratio, 3),
        "structure_aligned": structure_aligned,
        "total": score,
    }
    return FibSetup(
        matched=True,
        signal_type=signal_type,
        direction=cand_dir,
        score=score,
        entry_price=entry,
        stop_loss_price=stop,
        take_profit_price=take,
        fib_ratio=fib_ratio,
        pattern=pattern,
        volume_ratio=vol_ratio,
        structure_aligned=structure_aligned,
        breakdown=breakdown,
    )


def _detect_breakout_retrace(df, leg, fib, hit, cand_dir, direction, cfg) -> FibSetup:
    """场景B：近 structure_lookback 根内发生 MSS，且当前回踩到斐波位。"""
    lookback = _cfg_get(cfg, "structure_lookback")
    want = "bullish" if cand_dir == "long" else "bearish"
    pl = _cfg_get(cfg, "pivot_left")
    pr = _cfg_get(cfg, "pivot_right")
    broke = False
    for k in range(1, min(lookback, len(df) - pl - pr) + 1):
        sub = df.iloc[: len(df) - k + 1] if k > 1 else df
        mss = detect_structure_break(sub, pl, pr)
        if mss.matched and mss.direction == want:
            broke = True
            break
    if not broke:
        return _no_match()

    fib_ratio, fib_level = hit
    vol_ratio, vol_score = _volume_score(
        df, _cfg_get(cfg, "volume_avg_period"), _cfg_get(cfg, "volume_spike_ratio"),
    )
    signal_type = "结构突破多" if cand_dir == "long" else "结构突破空"
    w = {**_DEFAULTS["weights"], **_cfg_get(cfg, "weights")}
    fib_sub = _fib_score(fib_ratio, tuple(_cfg_get(cfg, "golden_zone")))
    pa_strength = 0.7  # 结构突破本身作为价格行为信号的基准强度
    struct_score = 1.0
    base = (
        w["price_action"] * pa_strength + w["fib"] * fib_sub
        + w["volume"] * vol_score + w["structure"] * struct_score
    )
    score = round(
        apply_multipliers(base, "mss", signal_type,
                          _cfg_get(cfg, "pattern_mult"), _cfg_get(cfg, "type_mult")),
        4,
    )
    atr = calculate_atr(df, period=14)
    atr = atr if math.isfinite(atr) else 0.0
    entry = fib_level
    if cand_dir == "long":
        stop = leg.low - 0.3 * atr
        take = fib.extensions.get(1.272, leg.high)
    else:
        stop = leg.high + 0.3 * atr
        take = fib.extensions.get(1.272, leg.low)
    breakdown = {
        "mode": "fib", "setup": "breakout",
        "components": [
            {"name": "价格行为", "score": pa_strength, "weight": w["price_action"]},
            {"name": "斐波精度", "score": fib_sub, "weight": w["fib"]},
            {"name": "成交量", "score": vol_score, "weight": w["volume"]},
            {"name": "结构对齐", "score": struct_score, "weight": w["structure"]},
        ],
        "pattern": "mss", "fib_ratio": fib_ratio,
        "volume_ratio": round(vol_ratio, 3), "structure_aligned": True, "total": score,
    }
    return FibSetup(
        matched=True, signal_type=signal_type, direction=cand_dir, score=score,
        entry_price=entry, stop_loss_price=stop, take_profit_price=take,
        fib_ratio=fib_ratio, pattern="mss", volume_ratio=vol_ratio,
        structure_aligned=True, breakdown=breakdown,
    )
