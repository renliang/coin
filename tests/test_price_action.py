import pandas as pd

from scanner.price_action import detect_pin_bar, detect_engulfing, detect_structure_break


def _candle(o, h, l, c):
    return pd.Series({"open": o, "high": h, "low": l, "close": c, "volume": 1000.0})


def test_bullish_hammer_detected():
    # 长下影 + 小实体 + 收盘在上 1/3
    r = detect_pin_bar(_candle(o=100, h=101, l=90, c=100.5))
    assert r.matched is True
    assert r.direction == "bullish"
    assert 0.0 < r.strength <= 1.0


def test_bearish_shooting_star_detected():
    # 长上影 + 小实体 + 收盘在下 1/3
    r = detect_pin_bar(_candle(o=100, h=111, l=99.5, c=100.2))
    assert r.matched is True
    assert r.direction == "bearish"


def test_big_body_not_pin():
    # 大实体，影线短 → 非 pin
    r = detect_pin_bar(_candle(o=100, h=110, l=99, c=109))
    assert r.matched is False
    assert r.direction == "none"


def test_zero_range_candle():
    r = detect_pin_bar(_candle(o=100, h=100, l=100, c=100))
    assert r.matched is False


def test_small_body_symmetric_wicks_not_pin():
    # 小实体，上下影线大致对称 —— 谁都不主导
    r = detect_pin_bar(_candle(o=100, h=102, l=98, c=100.5))
    assert r.matched is False
    assert r.direction == "none"
    assert r.strength == 0.0


def test_bullish_engulfing():
    prev = _candle(o=100, h=101, l=96, c=97)   # 阴线
    curr = _candle(o=96.5, h=103, l=96, c=102) # 阳线，实体吞没前阴实体，收盘强
    r = detect_engulfing(prev, curr)
    assert r.matched is True
    assert r.direction == "bullish"
    assert 0.0 < r.strength <= 1.0


def test_bearish_engulfing():
    prev = _candle(o=100, h=104, l=99, c=103)   # 阳线
    curr = _candle(o=103.5, h=104, l=97, c=98)  # 阴线吞没
    r = detect_engulfing(prev, curr)
    assert r.matched is True
    assert r.direction == "bearish"


def test_not_engulfing_when_body_not_covered():
    prev = _candle(o=100, h=101, l=96, c=97)
    curr = _candle(o=98, h=99, l=97.5, c=98.5)  # 实体未覆盖
    r = detect_engulfing(prev, curr)
    assert r.matched is False


def test_engulfing_curr_doji_returns_false():
    prev = _candle(o=100, h=101, l=96, c=97)
    curr = _candle(o=99, h=100, l=98, c=99)  # co == cc，curr 为 doji
    assert detect_engulfing(prev, curr).matched is False


def test_engulfing_prev_doji_returns_false():
    prev = _candle(o=100, h=102, l=98, c=100)  # po == pc，prev 为 doji
    curr = _candle(o=99, h=105, l=98, c=104)
    assert detect_engulfing(prev, curr).matched is False


def test_engulfing_same_direction_returns_false():
    prev = _candle(o=97, h=104, l=96, c=103)   # 阳
    curr = _candle(o=96, h=110, l=95, c=109)   # 更大阳，同向非吞没
    assert detect_engulfing(prev, curr).matched is False


def test_engulfing_strength_scales_with_body_ratio():
    # prev_body=3, curr 恰好覆盖(curr_body≈3) → strength≈0.5；curr 越大越接近 1.0
    prev = _candle(o=100, h=101, l=96, c=97)     # prev_body=3
    curr = _candle(o=97, h=100.5, l=96.5, c=100) # co<=pc(97<=97), cc>=po(100>=100), curr_body=3
    r = detect_engulfing(prev, curr)
    assert r.matched is True
    assert abs(r.strength - 0.5) < 0.05


def _df(highs, lows, closes):
    return pd.DataFrame({
        "open": closes, "high": highs, "low": lows,
        "close": closes, "volume": [1000.0] * len(closes),
    })


def test_bullish_structure_break():
    # 中部形成 pivot high=110(index 2, left=right=2)，末根收盘 115 突破
    highs = [100, 101, 110, 102, 103, 104, 105, 106, 115]
    lows = [95, 96, 97, 98, 99, 100, 101, 102, 103]
    closes = [98, 99, 105, 100, 101, 102, 103, 104, 115]
    r = detect_structure_break(_df(highs, lows, closes), pivot_left=2, pivot_right=2)
    assert r.matched is True
    assert r.direction == "bullish"


def test_bearish_structure_break():
    lows = [100, 99, 90, 98, 97, 96, 95, 94, 85]
    highs = [105, 104, 103, 102, 101, 100, 99, 98, 97]
    closes = [102, 101, 95, 100, 99, 98, 97, 96, 85]
    r = detect_structure_break(_df(highs, lows, closes), pivot_left=2, pivot_right=2)
    assert r.matched is True
    assert r.direction == "bearish"


def test_no_break_when_inside_range():
    # 9 行：pivot high=110 在 index 3（left=2 right=2 可确认），末收 104 < 110
    highs =  [98,  99, 100, 110, 102, 103, 104, 105, 106]
    lows =   [90,  91,  92,  97,  98,  99, 100, 101, 102]
    closes = [95,  96,  97, 105, 100, 101, 102, 103, 104]
    r = detect_structure_break(_df(highs, lows, closes), pivot_left=2, pivot_right=2)
    assert r.matched is False


def test_structure_break_insufficient_data_returns_false():
    # 行数 < left+right+1，无法确认 pivot
    highs = [100, 101, 102]
    lows = [99, 100, 101]
    closes = [100, 101, 102]
    r = detect_structure_break(_df(highs, lows, closes), pivot_left=5, pivot_right=5)
    assert r.matched is False
    assert r.direction == "none"
