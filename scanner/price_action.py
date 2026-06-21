from dataclasses import dataclass
from typing import Literal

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
