import numpy as np
import pandas as pd

from scanner.rebound_detector import _detect_wyckoff_base, _rebound_confirm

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


def _make_15m_breakout(n: int = 80) -> pd.DataFrame:
    """15m 数据：低 pivot @ bar 40, 之后上涨破结构（for pivot_left=2, pivot_right=2）。"""
    ts = pd.date_range("2025-01-01", periods=n, freq="15min")
    c = np.full(n, 100.0, dtype=float)
    # 前 36 根在 100-105
    for i in range(36):
        c[i] = 100.0 + (i % 6) * 0.8
    # bar 36-39: 下跌到 90（形成 pivot_left 边界）
    for i in range(36, 40):
        c[i] = 105.0 - (i - 36 + 1) * 4.0
    # bar 40: 最低点 85（pivot 中心）
    c[40] = 85.0
    # bar 41-44: 回升到 95（形成 pivot_right 边界）
    for i in range(41, 45):
        c[i] = 85.0 + (i - 40) * 2.5
    # bar 45+: 持续上涨破结构（close 需 > 105）
    for i in range(45, n):
        c[i] = 95.0 + (i - 45 + 1) * 0.8
    return pd.DataFrame({"timestamp": ts, "open": c, "high": c + 1, "low": c - 1,
                         "close": c, "volume": np.full(n, 100.0)})


def test_rebound_confirm_counts_bullish_mss():
    cfg = {"confirm_timeframes": ["1h", "30m", "15m"], "pivot_left": 2, "pivot_right": 2}
    count, detail = _rebound_confirm(_make_15m_breakout(80), cfg)
    assert count >= 2
    assert set(detail.keys()) == {"1h", "30m", "15m"}


def test_rebound_confirm_zero_when_downtrend():
    cfg = {"confirm_timeframes": ["1h", "30m", "15m"], "pivot_left": 2, "pivot_right": 2}
    ts = pd.date_range("2025-01-01", periods=80, freq="15min")
    c = np.linspace(140, 90, 80)
    df = pd.DataFrame({"timestamp": ts, "open": c, "high": c + 1,
                       "low": c - 1, "close": c, "volume": np.full(80, 100.0)})
    count, _ = _rebound_confirm(df, cfg)
    assert count == 0


from scanner.rebound_detector import detect_rebound_setup, ReboundSetup


def test_detect_rebound_no_match_on_flat():
    flat = pd.DataFrame({
        "timestamp": pd.date_range("2025-01-01", periods=200, freq="4h"),
        "open": 100.0, "high": 100.5, "low": 99.5, "close": 100.0, "volume": 100.0,
    })
    res = detect_rebound_setup(flat, None, cfg={})
    assert isinstance(res, ReboundSetup) and res.matched is False


def test_detect_rebound_backtest_path_skips_15m_gate():
    df4 = _df(_wyckoff_bars())
    res = detect_rebound_setup(df4, None, cfg=_CFG)
    assert res.matched is True
    assert res.direction == "long"
    assert res.confirm_count == 0
    assert res.stop_loss_price < res.entry_price < res.take_profit_price
    r = res.entry_price - res.stop_loss_price
    assert abs(res.take_profit_price - (res.entry_price + 2.0 * r)) < 1e-6
    assert 0.0 <= res.score <= 1.0
    from scanner.signal import calculate_atr
    atr = calculate_atr(df4, period=14)
    assert abs(res.stop_loss_price - (85.0 - 0.3 * atr)) < 1e-6


def test_detect_rebound_live_path_needs_confirm():
    df4 = _df(_wyckoff_bars())
    df15 = pd.DataFrame({
        "timestamp": pd.date_range("2025-01-01", periods=80, freq="15min"),
        "open": np.linspace(140, 90, 80), "high": np.linspace(141, 91, 80),
        "low": np.linspace(139, 89, 80), "close": np.linspace(140, 90, 80),
        "volume": np.full(80, 100.0),
    })
    cfg = {**_CFG, "confirm_timeframes": ["1h", "30m", "15m"], "min_align": 2,
           "pivot_left": 2, "pivot_right": 2}
    res = detect_rebound_setup(df4, df15, cfg=cfg)
    assert res.matched is False
