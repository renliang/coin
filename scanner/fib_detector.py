from dataclasses import dataclass

import pandas as pd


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


def _volume_score(df: pd.DataFrame, period: int, spike_ratio: float) -> tuple[float, float]:
    """返回 (ratio, score)。ratio = 末根量 / 前 period 根均量。
    放量(ratio>=spike_ratio)从 0.5 起连续上升，达 1.5×spike_ratio 时记 1.0；
    缩量(ratio<spike_ratio)给部分分(<0.5)。
    """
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
    if ratio >= spike_ratio:
        score = min(1.0, 0.5 + 0.5 * (ratio - spike_ratio) / (spike_ratio * 0.5))
    else:
        score = max(0.0, ratio / spike_ratio) * 0.5
    return ratio, score
