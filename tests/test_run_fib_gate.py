import numpy as np
import pandas as pd

import main as m
from scanner.signal import SignalConfig


def _uptrend_4h(n=700) -> pd.DataFrame:  # ≥600 根 4h，使日线重采样后 ≥100 根（默认 EMA100）
    ts = pd.date_range("2025-01-01", periods=n, freq="4h")
    c = np.array([100 + i for i in range(n)], dtype=float)
    return pd.DataFrame({"timestamp": ts, "open": c, "high": c + 1,
                         "low": c - 1, "close": c, "volume": np.full(n, 100.0)})


def test_run_fib_gate_blocks_short_in_uptrend(monkeypatch):
    """上行趋势：门只放行 long，故传给 detect 的 direction 必为 long_only。"""
    seen = {}

    def fake_detect(df, direction="both", cfg=None):
        seen["direction"] = direction
        from scanner.fib_detector import _no_match
        return _no_match()

    monkeypatch.setattr(m, "fetch_klines_batch",
                        lambda *a, **k: {"AAA/USDT": _uptrend_4h()})
    monkeypatch.setattr("scanner.fib_detector.detect_fib_setup", fake_detect)

    cfg = {"fib": {"trend_gate": {"enabled": True}}}
    m.run_fib(cfg, SignalConfig(), symbols_override=["AAA/USDT"])
    assert seen.get("direction") == "long_only"
