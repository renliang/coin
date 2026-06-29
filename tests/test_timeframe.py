import pandas as pd

from scanner.timeframe import resample_ohlcv, TF_RULE


def _make_15m(n: int) -> pd.DataFrame:
    ts = pd.date_range("2025-01-01", periods=n, freq="15min")
    c = [float(i) for i in range(1, n + 1)]
    return pd.DataFrame({
        "timestamp": ts, "open": c, "high": [x + 1 for x in c],
        "low": [x - 1 for x in c], "close": c, "volume": [100.0] * n,
    })


def test_resample_15m_to_1h_buckets():
    out = resample_ohlcv(_make_15m(8), "1h")   # 8 根 15m → 2 根 1h
    assert len(out) == 2
    first = out.iloc[0]
    assert first["open"] == 1 and first["close"] == 4
    assert first["high"] == 5 and first["low"] == 0 and first["volume"] == 400


def test_resample_15m_to_4h_single_bar():
    out = resample_ohlcv(_make_15m(16), "4h")  # 16 根 15m → 1 根 4h
    assert len(out) == 1
    bar = out.iloc[0]
    assert bar["open"] == 1 and bar["close"] == 16
    assert bar["high"] == 17 and bar["low"] == 0 and bar["volume"] == 1600


def test_tf_rule_labels():
    assert TF_RULE == {"15m": "15min", "30m": "30min", "1h": "1h", "4h": "4h"}
