import numpy as np
import pandas as pd

from scanner.e0v1e_detector import (
    DEFAULT_CFG,
    E0V1EResult,
    compute_e0v1e_indicators,
    detect_e0v1e,
    entry_mask,
)


def _make_klines(closes: list[float], volumes: list[float] | None = None) -> pd.DataFrame:
    n = len(closes)
    closes_s = pd.Series(closes, dtype=float)
    return pd.DataFrame({
        "timestamp": pd.date_range("2026-01-01", periods=n, freq="5min"),
        "open": closes_s.shift(1).fillna(closes_s.iloc[0]),
        "high": closes_s * 1.003,
        "low": closes_s * 0.997,
        "close": closes_s,
        "volume": volumes or [1000.0] * n,
    })


def _oversold_dip_df() -> pd.DataFrame:
    """陡峭上行后短促急跌：rsi_fast 超卖、rsi(14) 仍在 42 上方（上涨垫高）、
    close 低于 SMA15×0.973 —— 实证可触发 buy_1 的形态。"""
    up = list(100 * np.cumprod([1.006] * 120))
    dip_bars, dip_total = 5, 0.06
    dip = list(up[-1] * np.cumprod([(1 - dip_total) ** (1 / dip_bars)] * dip_bars))
    return _make_klines(up + dip)


def test_no_match_on_flat_market():
    df = _make_klines(list(np.linspace(100, 100.5, 120)))
    res = detect_e0v1e(df)
    assert res.matched is False


def test_no_match_insufficient_bars():
    df = _make_klines([100.0] * 20)
    assert detect_e0v1e(df) == E0V1EResult()


def test_match_on_oversold_dip():
    df = _oversold_dip_df()
    res = detect_e0v1e(df)
    assert res.matched is True
    assert "buy" in res.tag
    assert 0 < res.score <= 1.0
    assert res.entry_price == float(df["close"].iloc[-1])
    # SL = entry × (1 - 0.25)
    assert abs(res.stop_loss_price - res.entry_price * 0.75) < 1e-9
    assert res.take_profit_price > res.entry_price


def test_entry_conditions_respected():
    """命中时逐项核对原版 buy_1/buy_new 条件。"""
    df = _oversold_dip_df()
    ind = compute_e0v1e_indicators(df)
    row = ind.iloc[-1]
    res = detect_e0v1e(df)
    assert res.matched
    assert row["rsi_slow"] < ind["rsi_slow"].iloc[-2]
    assert row["cti"] < DEFAULT_CFG["buy_cti"]
    if "buy_1" in res.tag:
        assert row["rsi_fast"] < DEFAULT_CFG["buy_rsi_fast"]
        assert row["rsi"] > DEFAULT_CFG["buy_rsi"]
        assert row["close"] < row["sma_15"] * DEFAULT_CFG["buy_sma_ratio"]


def test_rsi_floor_blocks_falling_knife():
    """rsi > 42 下限：连续单边崩盘（rsi≈0）不应触发 buy_1。"""
    crash = list(np.linspace(100, 40, 120))  # 持续崩盘
    df = _make_klines(crash)
    ind = compute_e0v1e_indicators(df)
    buy_1, _ = entry_mask(ind)
    assert not buy_1.iloc[-1]


def test_entry_mask_vectorized_consistent_with_detect():
    """向量化掩码与单点检测一致。"""
    df = _oversold_dip_df()
    ind = compute_e0v1e_indicators(df)
    buy_1, buy_new = entry_mask(ind)
    res = detect_e0v1e(df)
    assert bool(buy_1.iloc[-1] or buy_new.iloc[-1]) == res.matched


def test_config_override():
    """收紧 cti 阈值到 -1 应挡掉所有信号。"""
    df = _oversold_dip_df()
    res = detect_e0v1e(df, cfg={"buy_cti": -1.0})
    assert res.matched is False
