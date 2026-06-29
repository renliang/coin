import numpy as np
import pandas as pd

import main as m
from scanner.signal import SignalConfig


def _matched():
    from scanner.rebound_detector import ReboundSetup
    return ReboundSetup(True, "long", 0.8, 95.0, 78.0, 129.0, 55.0, 63.0, 0.2,
                        9.7, 0.4, "pin", 2, {"mode": "rebound"})


def test_run_rebound_fetches_4h_and_15m(monkeypatch):
    calls = []

    def fake_batch(symbols, **kwargs):
        calls.append(kwargs.get("timeframe"))
        ts4 = pd.date_range("2025-01-01", periods=50, freq="4h")
        c = np.full(50, 100.0)
        return {"AAA/USDT": pd.DataFrame({"timestamp": ts4, "open": c, "high": c + 1,
                                          "low": c - 1, "close": c, "volume": np.full(50, 100.0)})}

    monkeypatch.setattr(m, "fetch_klines_batch", fake_batch)
    monkeypatch.setattr("scanner.rebound_detector.detect_rebound_setup",
                        lambda df4, df15=None, cfg=None: _matched())

    sigs = m.run_rebound({"rebound": {}}, SignalConfig(), symbols_override=["AAA/USDT"])
    assert "4h" in calls and "15m" in calls
    assert isinstance(sigs, list) and len(sigs) >= 1
