import pandas as pd

from scanner.price_action import detect_pin_bar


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
