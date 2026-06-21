import pandas as pd

from scanner.fib import SwingLeg, find_swing_leg


def _df(highs, lows):
    closes = [(h + l) / 2 for h, l in zip(highs, lows)]
    return pd.DataFrame({
        "open": closes, "high": highs, "low": lows,
        "close": closes, "volume": [1000.0] * len(highs),
    })


def test_find_up_leg():
    # 先低后高：pivot low 在前，pivot high 在后 → up leg
    highs = [102, 100, 99, 100, 101, 130, 120, 119, 118]
    lows = [98, 80, 79, 81, 82, 110, 111, 112, 113]
    leg = find_swing_leg(_df(highs, lows), pivot_left=2, pivot_right=2, min_swing_pct=0.10)
    assert leg is not None
    assert leg.direction == "up"
    assert leg.low == 79
    assert leg.high == 130


def test_swing_too_small_returns_none():
    highs = [100, 101, 102, 101, 100, 101, 102, 101, 100]
    lows = [99, 100, 101, 100, 99, 100, 101, 100, 99]
    leg = find_swing_leg(_df(highs, lows), pivot_left=2, pivot_right=2, min_swing_pct=0.10)
    assert leg is None


def test_insufficient_data_returns_none():
    highs = [100, 101, 102]
    lows = [99, 100, 101]
    leg = find_swing_leg(_df(highs, lows), pivot_left=5, pivot_right=5)
    assert leg is None


def test_find_down_leg():
    # 先高后低：pivot high 在前，pivot low 在后 → down leg
    # i=2 是 pivot high（130 > 91,90 两侧）
    # i=6 是 pivot low（70 < 81,80 两侧，且 < 72,72 右侧）
    # 幅度 (130-70)/70 ≈ 85.7% >> 10%
    highs = [90, 91, 130, 91, 90, 91, 90, 91, 90]
    lows  = [80, 81, 120, 81, 80, 81, 70, 72, 72]
    leg = find_swing_leg(_df(highs, lows), pivot_left=2, pivot_right=2, min_swing_pct=0.10)
    assert leg is not None
    assert leg.direction == "down"
