from dataclasses import dataclass
from typing import Literal

import numpy as np
import pandas as pd

# 主导影线占全幅 2/3 时 strength 记为 1.0
_STRENGTH_NORM_ANCHOR = 2 / 3


@dataclass(frozen=True)
class PatternResult:
    """单/双/多 K 价格行为检测结果。"""
    matched: bool
    direction: Literal["bullish", "bearish", "none"]
    strength: float  # [0, 1]


def detect_pin_bar(
    candle: pd.Series,
    wick_body_ratio: float = 2.0,
    body_max_ratio: float = 0.35,
) -> PatternResult:
    """Pin Bar（锤子/流星）。
    看涨：下影 >= wick_body_ratio*实体 且 下影 >= 0.5*全幅 且 收盘在上 1/3。
    看跌：镜像（上影主导，收盘在下 1/3）。
    strength = 主导影线 / 全幅 归一化。
    """
    o = float(candle["open"])
    h = float(candle["high"])
    l = float(candle["low"])
    c = float(candle["close"])
    full = h - l
    if full <= 0:
        return PatternResult(False, "none", 0.0)
    if o < l or o > h or c < l or c > h:
        return PatternResult(False, "none", 0.0)
    body = abs(c - o)
    if body / full > body_max_ratio:
        return PatternResult(False, "none", 0.0)
    upper_wick = h - max(o, c)
    lower_wick = min(o, c) - l
    close_pos = (c - l) / full  # 0=最低, 1=最高

    if lower_wick >= wick_body_ratio * body and lower_wick >= 0.5 * full and close_pos >= 2 / 3:
        return PatternResult(True, "bullish", min(1.0, (lower_wick / full) / _STRENGTH_NORM_ANCHOR))
    if upper_wick >= wick_body_ratio * body and upper_wick >= 0.5 * full and close_pos <= 1 / 3:
        return PatternResult(True, "bearish", min(1.0, (upper_wick / full) / _STRENGTH_NORM_ANCHOR))
    return PatternResult(False, "none", 0.0)


def detect_engulfing(prev: pd.Series, curr: pd.Series) -> PatternResult:
    """吞没形态（双 K，以收盘判定）。
    看涨：prev 阴 + curr 阳 + curr 实体完全覆盖 prev 实体 + curr 收盘 > prev 实体中段。
    看跌：镜像。strength = curr 实体 / (2×prev 实体)，封顶 1.0；curr 收盘只需 >= prev 开盘即视为覆盖（允许共享端点）。
    """
    po, pc = float(prev["open"]), float(prev["close"])
    co, cc = float(curr["open"]), float(curr["close"])
    prev_body = abs(pc - po)
    curr_body = abs(cc - co)
    if prev_body <= 0 or curr_body <= 0:
        return PatternResult(False, "none", 0.0)
    prev_mid = (po + pc) / 2
    # strength：curr 实体相对 prev 实体的力度，curr 达 prev 两倍时记 1.0
    strength = min(1.0, curr_body / (prev_body * 2))

    prev_bear = pc < po
    prev_bull = pc > po
    curr_bull = cc > co
    curr_bear = cc < co

    if prev_bear and curr_bull and co <= pc and cc >= po and cc > prev_mid:
        return PatternResult(True, "bullish", strength)
    if prev_bull and curr_bear and co >= pc and cc <= po and cc < prev_mid:
        return PatternResult(True, "bearish", strength)
    return PatternResult(False, "none", 0.0)


def _recent_pivot(
    values: np.ndarray, left: int, right: int, kind: Literal["high", "low"]
) -> float | None:
    """返回时间上最近一个已确认的 pivot 价格（kind='high'|'low'），无则 None。
    确认需右侧 right 根，故最近 pivot 至少在倒数第 right+1 根。
    """
    n = len(values)
    for i in range(n - right - 1, left - 1, -1):
        wl = values[i - left:i]
        wr = values[i + 1:i + right + 1]
        if kind == "high" and values[i] > max(wl) and values[i] > max(wr):
            return float(values[i])
        if kind == "low" and values[i] < min(wl) and values[i] < min(wr):
            return float(values[i])
    return None


def detect_structure_break(
    df: pd.DataFrame, pivot_left: int = 5, pivot_right: int = 5,
) -> PatternResult:
    """市场结构破坏 MSS（以收盘判定）。
    看涨：最近收盘向上突破最近一个 pivot 高点。看跌：跌破最近 pivot 低点。
    数据不足 (len < left+right+1) 时无法确认 pivot，返回 no-match（不抛异常，
    便于滑动回测对短切片安全调用）。真实 OHLC 下收盘不可能同时破高破低，
    故 bullish 优先判定。
    """
    if len(df) < pivot_left + pivot_right + 1:
        return PatternResult(False, "none", 0.0)
    highs = df["high"].values.astype(float)
    lows = df["low"].values.astype(float)
    last_close = float(df["close"].iloc[-1])
    ph = _recent_pivot(highs, pivot_left, pivot_right, "high")
    pl = _recent_pivot(lows, pivot_left, pivot_right, "low")
    if ph is not None and last_close > ph:
        return PatternResult(True, "bullish", 1.0)
    if pl is not None and last_close < pl:
        return PatternResult(True, "bearish", 1.0)
    return PatternResult(False, "none", 0.0)
