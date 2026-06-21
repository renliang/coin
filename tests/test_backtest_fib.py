import numpy as np
import pandas as pd

from scanner.backtest import VALID_MODES, run_backtest


def test_fib_in_valid_modes():
    assert "fib" in VALID_MODES


def test_run_fib_backtest_smoke():
    n = 120
    ts = pd.date_range("2025-01-01", periods=n, freq="D")
    base = np.concatenate([
        np.linspace(100, 200, 60),
        np.linspace(200, 140, 30),
        np.linspace(140, 180, 30),
    ])
    df = pd.DataFrame({
        "timestamp": ts,
        "open": base, "high": base + 2, "low": base - 2,
        "close": base, "volume": [100.0] * n,
    })
    hits = run_backtest(
        {"AAA/USDT": df},
        config={"fib": {"pivot_left": 3, "pivot_right": 3}},
        mode="fib",
    )
    assert isinstance(hits, list)
