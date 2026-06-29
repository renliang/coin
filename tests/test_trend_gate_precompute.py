import numpy as np
import pandas as pd

from scanner.trend_gate import ema_alignment, precompute_gate_allow


def _series(closes):
    n = len(closes)
    ts = pd.date_range("2025-01-01", periods=n, freq="4h")
    c = np.array(closes, dtype=float)
    return pd.DataFrame({"timestamp": ts, "open": c, "high": c + 1,
                         "low": c - 1, "close": c, "volume": np.full(n, 100.0)})


def _mixed_closes():
    up = np.linspace(100, 200, 120)
    down = np.linspace(200, 150, 80)
    chop = 150 + 8 * np.sin(np.arange(80) / 3.0)
    return np.concatenate([up, down, chop]).tolist()


def test_precompute_matches_per_window_strict():
    df = _series(_mixed_closes())
    cfg = {"timeframes": ["4h", "8h", "12h", "1d"], "ema_period": 25, "min_align": 4}
    allow = precompute_gate_allow(df, cfg)
    assert len(allow) == len(df)
    mismatches = []
    for i in range(1, len(df) + 1):
        ref = ema_alignment(df.iloc[:i], cfg).allow
        if allow[i - 1] != ref:
            mismatches.append((i, allow[i - 1], ref))
    assert not mismatches, f"{len(mismatches)} mismatches, first few: {mismatches[:5]}"


def test_precompute_matches_with_tolerant_min_align():
    df = _series(_mixed_closes())
    cfg = {"timeframes": ["4h", "8h", "12h", "1d"], "ema_period": 25, "min_align": 3}
    allow = precompute_gate_allow(df, cfg)
    for i in range(1, len(df) + 1):
        assert allow[i - 1] == ema_alignment(df.iloc[:i], cfg).allow, f"bar {i}"
