import pandas as pd

from scanner.trend_gate import resample_4h, _alignment_decision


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
    out = resample_4h(_make_4h_day(), "1D")
    assert len(out) == 1
    bar = out.iloc[0]
    assert bar["open"] == 10 and bar["close"] == 16
    assert bar["high"] == 17 and bar["low"] == 9
    assert bar["volume"] == 600


def _make_4h_two_days() -> pd.DataFrame:
    """两天 12 根 4h bar（2025-01-01 00:00 → 2025-01-02 20:00）。

    数值单调递增便于核对：open/close/high/low 都按 bar 序号 i=0..11 推算。
    """
    ts = pd.to_datetime([
        "2025-01-01 00:00", "2025-01-01 04:00", "2025-01-01 08:00",
        "2025-01-01 12:00", "2025-01-01 16:00", "2025-01-01 20:00",
        "2025-01-02 00:00", "2025-01-02 04:00", "2025-01-02 08:00",
        "2025-01-02 12:00", "2025-01-02 16:00", "2025-01-02 20:00",
    ])
    return pd.DataFrame({
        "timestamp": ts,
        "open":   [10 + i for i in range(12)],   # 10..21
        "high":   [12 + i for i in range(12)],   # 12..23
        "low":    [9 + i for i in range(12)],    # 9..20
        "close":  [11 + i for i in range(12)],   # 11..22
        "volume": [100] * 12,
    })


def test_resample_4h_to_1d_across_two_days():
    out = resample_4h(_make_4h_two_days(), "1D")
    # 12 根 4h 跨 2 天 → 2 根日线，按 00:00 UTC 切分
    assert len(out) == 2

    day1 = out.iloc[0]
    # 第一天：bar 0..5
    assert day1["open"] == 10 and day1["close"] == 16
    assert day1["high"] == 17 and day1["low"] == 9
    assert day1["volume"] == 600

    day2 = out.iloc[1]
    # 第二天：bar 6..11；open=第6根open=16, close=第11根close=22
    assert day2["open"] == 16 and day2["close"] == 22
    assert day2["high"] == 23 and day2["low"] == 15
    assert day2["volume"] == 600


def test_resample_4h_to_8h_across_two_days():
    out = resample_4h(_make_4h_two_days(), "8h")
    # 12 根 4h → 6 根 8h（每天 3 根：00/08/16）
    assert len(out) == 6
    # 抽查最后一桶（第二天 16:00）：bar 10..11
    last = out.iloc[-1]
    assert last["open"] == 20 and last["close"] == 22
    assert last["high"] == 23 and last["low"] == 19
    assert last["volume"] == 200


def test_decision_all_above_is_long():
    allow, count = _alignment_decision([True, True, True, True], min_align=4)
    assert allow == "long" and count == 4


def test_decision_all_below_is_short():
    allow, count = _alignment_decision([False, False, False, False], min_align=4)
    assert allow == "short" and count == 4


def test_decision_strict_blocks_one_off():
    # 4 周期 3 上 1 下，严格 min_align=4 → none
    allow, _ = _alignment_decision([True, True, True, False], min_align=4)
    assert allow == "none"


def test_decision_tolerant_allows_majority():
    # min_align=3：3 上 1 下，上方票数严格多 → long
    allow, count = _alignment_decision([True, True, True, False], min_align=3)
    assert allow == "long" and count == 3


def test_decision_insufficient_counts_as_not_aligned():
    # None 既不计上也不计下；严格 4 下只有 3 上 → none
    allow, _ = _alignment_decision([True, True, True, None], min_align=4)
    assert allow == "none"


def test_decision_tie_is_none():
    allow, _ = _alignment_decision([True, True, False, False], min_align=2)
    assert allow == "none"


import numpy as np

from scanner.trend_gate import ema_alignment, GateResult


def _make_4h_series(closes: list[float]) -> pd.DataFrame:
    """Create a 4h OHLCV series from a close prices list."""
    n = len(closes)
    ts = pd.date_range("2025-01-01", periods=n, freq="4h")
    c = np.array(closes, dtype=float)
    return pd.DataFrame({
        "timestamp": ts, "open": c, "high": c + 1, "low": c - 1,
        "close": c, "volume": np.full(n, 100.0),
    })


def test_ema_alignment_uptrend_is_long():
    # 单调上行足够长：各周期收盘均 > 各自 EMA25 → long
    df = _make_4h_series([100 + i for i in range(400)])
    res = ema_alignment(df, {"timeframes": ["4h", "8h", "12h", "1d"],
                             "ema_period": 25, "min_align": 4})
    assert isinstance(res, GateResult)
    assert res.allow == "long"
    assert res.detail["4h"]["above"] is True


def test_ema_alignment_downtrend_is_short():
    df = _make_4h_series([500 - i for i in range(400)])
    res = ema_alignment(df, {"timeframes": ["4h", "8h", "12h", "1d"],
                             "ema_period": 25, "min_align": 4})
    assert res.allow == "short"


def test_ema_alignment_insufficient_history_is_none():
    # 只有 10 根 4h，日线重采样后 < 25 根 → 严格门 none
    df = _make_4h_series([100 + i for i in range(10)])
    res = ema_alignment(df, {"timeframes": ["4h", "8h", "12h", "1d"],
                             "ema_period": 25, "min_align": 4})
    assert res.allow == "none"
    assert res.detail["1d"]["above"] is None


def test_ema_alignment_default_min_align_is_strict():
    # 不传 min_align → 默认 = len(timeframes)
    df = _make_4h_series([100 + i for i in range(400)])
    res = ema_alignment(df, {"timeframes": ["4h", "8h", "12h", "1d"], "ema_period": 25})
    assert res.allow == "long"
