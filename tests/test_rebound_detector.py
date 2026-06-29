import pandas as pd

from scanner.rebound_detector import _detect_wyckoff_base

_CFG = {"climax_lookback": 20, "retest_window": 4, "drop_pct": 0.10,
        "vol_spike": 2.0, "dryup_ratio": 0.7, "spring_pct": 0.03,
        "retest_band": 0.25, "near_low_pct": 0.05}


def _df(bars: list[tuple]) -> pd.DataFrame:
    n = len(bars)
    ts = pd.date_range("2025-01-01", periods=n, freq="4h")
    return pd.DataFrame({
        "timestamp": ts,
        "open": [b[0] for b in bars], "high": [b[1] for b in bars],
        "low": [b[2] for b in bars], "close": [b[3] for b in bars],
        "volume": [b[4] for b in bars],
    })


def _wyckoff_bars() -> list[tuple]:
    """20 根：放量 climax 砸到 80(bar8, vol 400) → 缩量 retest 在 85(bar16-19, vol 40)
    → 末根 bar19 看涨锤子(low=85)。"""
    bars = []
    for _ in range(8):
        bars.append((100, 102, 98, 100, 100))      # 0-7 基底
    bars.append((90, 91, 80, 82, 400))             # 8 放量 climax 低点 80
    for p in [82, 84, 86, 87, 88, 88, 87]:         # 9-15 缓回升
        bars.append((p, p + 1, p - 1, p, 100))
    for p in [87, 86, 86]:                          # 16-18 缩量回踩
        bars.append((p, p + 1, 85.5, p, 40))
    bars.append((88, 90, 85, 89, 40))              # 19 缩量看涨锤子 low=85
    return bars


def test_wyckoff_base_matches():
    base = _detect_wyckoff_base(_df(_wyckoff_bars()), _CFG)
    assert base is not None
    assert base.pattern == "pin"
    assert base.climax_low == 80.0
    assert abs(base.retest_low - 85.0) < 1e-6
    assert base.climax_vol_ratio >= 2.0
    assert base.retest_vol_ratio <= 0.7


def test_wyckoff_rejected_without_climax_volume():
    bars = _wyckoff_bars()
    bars[8] = (90, 91, 80, 82, 110)   # climax 不放量
    assert _detect_wyckoff_base(_df(bars), _CFG) is None


def test_wyckoff_rejected_when_retest_not_dry():
    bars = _wyckoff_bars()
    for i in (16, 17, 18, 19):
        o, h, l, c, _ = bars[i]
        bars[i] = (o, h, l, c, 300)   # retest 放量
    assert _detect_wyckoff_base(_df(bars), _CFG) is None


def test_wyckoff_rejected_when_retest_too_high():
    bars = _wyckoff_bars()
    for i in (16, 17, 18):
        bars[i] = (106, 107, 105, 106, 40)   # retest 抬到 105 > 80×1.25
    bars[19] = (108, 110, 105, 109, 40)
    assert _detect_wyckoff_base(_df(bars), _CFG) is None


def test_wyckoff_rejected_without_reversal_candle():
    bars = _wyckoff_bars()
    bars[19] = (86, 87, 85, 85.5, 40)   # 末根非看涨反转 K
    assert _detect_wyckoff_base(_df(bars), _CFG) is None
