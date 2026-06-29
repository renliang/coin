import pandas as pd

from scanner.trend_gate import resample_4h


def _make_4h_day() -> pd.DataFrame:
    """一天 6 根 4h bar（UTC 00/04/08/12/16/20）。"""
    ts = pd.to_datetime([
        "2025-01-01 00:00", "2025-01-01 04:00", "2025-01-01 08:00",
        "2025-01-01 12:00", "2025-01-01 16:00", "2025-01-01 20:00",
    ])
    return pd.DataFrame({
        "timestamp": ts,
        "open":   [10, 11, 12, 13, 14, 15],
        "high":   [12, 13, 14, 15, 16, 17],
        "low":    [9, 10, 11, 12, 13, 14],
        "close":  [11, 12, 13, 14, 15, 16],
        "volume": [100, 100, 100, 100, 100, 100],
    })


def test_resample_4h_to_8h_buckets_and_ohlc():
    out = resample_4h(_make_4h_day(), "8h")
    # 6 根 4h → 3 根 8h（00/08/16）
    assert len(out) == 3
    first = out.iloc[0]
    assert first["open"] == 10 and first["close"] == 12
    assert first["high"] == 13 and first["low"] == 9
    assert first["volume"] == 200


def test_resample_4h_to_1d_single_bar():
    out = resample_4h(_make_4h_day(), "1d")
    assert len(out) == 1
    bar = out.iloc[0]
    assert bar["open"] == 10 and bar["close"] == 16
    assert bar["high"] == 17 and bar["low"] == 9
    assert bar["volume"] == 600
