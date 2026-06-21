from dataclasses import dataclass
from types import MappingProxyType
from typing import Literal, Mapping

import numpy as np
import pandas as pd


@dataclass(frozen=True)
class SwingLeg:
    low: float
    high: float
    direction: Literal["up", "down"]  # "up"（低→高，低点更早）| "down"（高→低，高点更早）


def _pivots_indexed(
    values: np.ndarray, left: int, right: int, kind: Literal["high", "low"]
) -> list[tuple[int, float]]:
    """返回 [(index, price), ...]，按 index 升序。"""
    res: list[tuple[int, float]] = []
    for i in range(left, len(values) - right):
        wl = values[i - left:i]
        wr = values[i + 1:i + right + 1]
        if kind == "high" and values[i] > max(wl) and values[i] > max(wr):
            res.append((i, float(values[i])))
        if kind == "low" and values[i] < min(wl) and values[i] < min(wr):
            res.append((i, float(values[i])))
    return res


def find_swing_leg(
    df: pd.DataFrame,
    pivot_left: int = 5,
    pivot_right: int = 5,
    min_swing_pct: float = 0.10,
) -> SwingLeg | None:
    """定位最近一段显著摆动腿。方向由最近 pivot 类型决定：
    最近 pivot 是 high → up leg；是 low → down leg。
    幅度 (high-low)/low < min_swing_pct 则视为噪音返回 None。
    """
    if pivot_left < 1 or pivot_right < 1:
        raise ValueError(f"pivot_left and pivot_right must be >= 1, got {pivot_left}, {pivot_right}")
    highs = df["high"].values.astype(float)
    lows = df["low"].values.astype(float)
    ph = _pivots_indexed(highs, pivot_left, pivot_right, "high")
    pl = _pivots_indexed(lows, pivot_left, pivot_right, "low")
    if not ph or not pl:
        return None
    last_high_idx, last_high = ph[-1]
    last_low_idx, last_low = pl[-1]
    # last_high_idx / last_low_idx 是 df 行号，可比较：两次 _pivots_indexed 共享同一索引空间(len(df))
    direction = "up" if last_high_idx > last_low_idx else "down"
    high, low = last_high, last_low
    if high <= low or low <= 0:
        return None
    if (high - low) / low < min_swing_pct:
        return None
    return SwingLeg(low=low, high=high, direction=direction)


@dataclass(frozen=True)
class FibLevels:
    leg: SwingLeg
    retracements: Mapping[float, float]  # ratio -> price (只读)
    extensions: Mapping[float, float]


def compute_fib_levels(
    leg: SwingLeg,
    retracement_levels: list[float],
    extension_levels: list[float],
) -> FibLevels:
    """up leg：回调位在 high 下方、扩展位在 high 上方；down leg 镜像。"""
    if any(r < 0 for r in retracement_levels) or any(e < 0 for e in extension_levels):
        raise ValueError("fib ratios must be non-negative")
    rng = leg.high - leg.low
    retr: dict[float, float] = {}
    ext: dict[float, float] = {}
    if leg.direction == "up":
        for r in retracement_levels:
            retr[r] = leg.high - rng * r
        for e in extension_levels:
            ext[e] = leg.low + rng * e
    else:
        for r in retracement_levels:
            retr[r] = leg.low + rng * r
        for e in extension_levels:
            ext[e] = leg.high - rng * e
    return FibLevels(
        leg=leg,
        retracements=MappingProxyType(retr),
        extensions=MappingProxyType(ext),
    )


def nearest_retracement(
    fib: FibLevels, price: float, tolerance: float,
) -> tuple[float, float] | None:
    """返回离 price 最近且在 tolerance 内的 (ratio, level_price)，无则 None。
    tolerance 以 |price-level|/price 衡量。
    """
    if price <= 0:
        return None
    if tolerance < 0:
        raise ValueError(f"tolerance must be non-negative, got {tolerance}")
    best: tuple[float, float, float] | None = None
    for ratio, level in fib.retracements.items():
        dist = abs(price - level) / price
        if dist <= tolerance and (best is None or dist < best[2]):
            best = (ratio, level, dist)
    return (best[0], best[1]) if best else None
