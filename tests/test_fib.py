import pandas as pd

from scanner.fib import FibLevels, SwingLeg, compute_fib_levels, find_swing_leg, nearest_retracement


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


def test_compute_fib_up_leg():
    leg = SwingLeg(low=100.0, high=200.0, direction="up")
    fib = compute_fib_levels(leg, retracement_levels=[0.382, 0.5, 0.618], extension_levels=[1.272, 1.618])
    # up leg 回调位 = high - range*r
    assert fib.retracements[0.5] == 150.0
    assert abs(fib.retracements[0.618] - 138.2) < 1e-6
    # 扩展位 = low + range*e
    assert abs(fib.extensions[1.272] - 227.2) < 1e-6


def test_compute_fib_down_leg():
    leg = SwingLeg(low=100.0, high=200.0, direction="down")
    fib = compute_fib_levels(leg, retracement_levels=[0.5], extension_levels=[1.272])
    # down leg 回调位 = low + range*r
    assert fib.retracements[0.5] == 150.0
    # 扩展位 = high - range*e
    assert abs(fib.extensions[1.272] - 72.8) < 1e-6


def test_nearest_retracement_within_tolerance():
    leg = SwingLeg(low=100.0, high=200.0, direction="up")
    fib = compute_fib_levels(leg, [0.382, 0.5, 0.618], [1.272])
    hit = nearest_retracement(fib, price=138.0, tolerance=0.015)  # 接近 0.618=138.2
    assert hit is not None
    ratio, level = hit
    assert ratio == 0.618


def test_nearest_retracement_out_of_tolerance():
    leg = SwingLeg(low=100.0, high=200.0, direction="up")
    fib = compute_fib_levels(leg, [0.5], [1.272])
    assert nearest_retracement(fib, price=180.0, tolerance=0.015) is None


def test_nearest_retracement_zero_price_returns_none():
    leg = SwingLeg(low=100.0, high=200.0, direction="up")
    fib = compute_fib_levels(leg, [0.5], [1.272])
    assert nearest_retracement(fib, price=0.0, tolerance=0.015) is None
    assert nearest_retracement(fib, price=-5.0, tolerance=0.015) is None


def test_nearest_retracement_empty_levels_returns_none():
    leg = SwingLeg(low=100.0, high=200.0, direction="up")
    fib = compute_fib_levels(leg, [], [])  # 无回调位
    assert nearest_retracement(fib, price=150.0, tolerance=0.015) is None
