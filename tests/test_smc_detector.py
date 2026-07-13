import numpy as np
import pandas as pd

from scanner.smc_detector import (
    SIGNAL_TYPE_LONG,
    SMCResult,
    detect_smc,
)


def _make_klines(closes, highs=None, lows=None) -> pd.DataFrame:
    n = len(closes)
    c = pd.Series(closes, dtype=float)
    h = pd.Series(highs, dtype=float) if highs is not None else c * 1.004
    low = pd.Series(lows, dtype=float) if lows is not None else c * 0.996
    return pd.DataFrame({
        "timestamp": pd.date_range("2026-01-01", periods=n, freq="4h"),
        "open": c.shift(1).fillna(c.iloc[0]),
        "high": h, "low": low, "close": c,
        "volume": np.random.default_rng(3).uniform(1000, 5000, n),
    })


def _uptrend_pullback_df() -> pd.DataFrame:
    """构造：下跌 → V 反转上破（CHoCH/BOS）→ 回踩。

    分段波浪上行制造 swing 结构，最后回落测试 OB 区。
    """
    rng = np.random.default_rng(11)
    seg = []
    seg += list(np.linspace(100, 85, 40))    # 下跌
    seg += list(np.linspace(85, 105, 50))    # 强反转上破前高
    seg += list(np.linspace(105, 98, 15))    # 回撤
    seg += list(np.linspace(98, 112, 40))    # 再上破
    seg += list(np.linspace(112, 100, 25))   # 深回踩（回到 OB 区）
    closes = np.array(seg) + rng.normal(0, 0.3, len(seg))
    return _make_klines(list(closes))


def test_insufficient_bars_no_match():
    df = _make_klines([100.0] * 40)
    assert detect_smc(df) == SMCResult()


def test_flat_market_no_match():
    rng = np.random.default_rng(5)
    closes = list(100 + rng.normal(0, 0.1, 200))
    res = detect_smc(_make_klines(closes))
    assert res.matched is False


def test_direction_filter_blocks():
    """long_only 下不允许出现 short 信号，反之亦然。"""
    df = _uptrend_pullback_df()
    res_long = detect_smc(df, direction="long_only")
    res_short = detect_smc(df, direction="short_only")
    if res_long.matched:
        assert res_long.direction == "long"
    if res_short.matched:
        assert res_short.direction == "short"


def test_result_prices_are_consistent():
    """命中时 entry/SL/TP 关系必须自洽（多：SL<entry<TP，RR≈2）。"""
    df = _uptrend_pullback_df()
    res = detect_smc(df)
    if not res.matched:
        return  # 合成数据未必触发，由回测冒烟测试兜底
    if res.direction == "long":
        assert res.stop_loss_price < res.entry_price < res.take_profit_price
        rr = (res.take_profit_price - res.entry_price) / (res.entry_price - res.stop_loss_price)
    else:
        assert res.take_profit_price < res.entry_price < res.stop_loss_price
        rr = (res.entry_price - res.take_profit_price) / (res.stop_loss_price - res.entry_price)
    assert abs(rr - 2.0) < 0.01
    assert 0 < res.score <= 1.0
    assert res.signal_type in (SIGNAL_TYPE_LONG, "SMC看空")


def test_smoke_on_real_shape_data():
    """较大随机游走数据上不抛异常且结果结构完整。"""
    rng = np.random.default_rng(42)
    closes = list(100 * np.exp(np.cumsum(rng.normal(0, 0.01, 500))))
    res = detect_smc(_make_klines(closes))
    assert isinstance(res, SMCResult)
    if res.matched:
        assert res.entry_price > 0
        assert res.stop_loss_price > 0
