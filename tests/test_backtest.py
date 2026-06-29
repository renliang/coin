import pytest

import pandas as pd
import numpy as np
from scanner.backtest import (
    run_backtest,
    BacktestHit,
    compute_stats,
    format_stats,
    split_hits_by_median_date,
    compute_signal_verification_splits,
    format_signal_verification,
    VALID_MODES,
)


def _make_klines(prices: list[float], volumes: list[float]) -> pd.DataFrame:
    """构造合成K线DataFrame。"""
    n = len(prices)
    return pd.DataFrame({
        "timestamp": pd.date_range("2026-01-01", periods=n, freq="D"),
        "open": prices,
        "high": [p * 1.01 for p in prices],
        "low": [p * 0.99 for p in prices],
        "close": prices,
        "volume": volumes,
    })


def test_compute_stats_overall():
    """验证整体统计计算。"""
    hits = [
        BacktestHit("A/USDT", "2026-01-15", 14, 0.10, 0.3, 0.65,
                     {"3d": 0.05, "7d": 0.10, "14d": 0.15, "30d": 0.20}),
        BacktestHit("B/USDT", "2026-01-20", 10, 0.08, 0.4, 0.50,
                     {"3d": -0.03, "7d": 0.02, "14d": -0.05, "30d": 0.08}),
        BacktestHit("C/USDT", "2026-02-01", 12, 0.12, 0.2, 0.35,
                     {"3d": 0.02, "7d": -0.01, "14d": None, "30d": None}),
    ]
    stats = compute_stats(hits)

    assert stats["total_hits"] == 3
    overall = stats["overall"]
    assert "3d" in overall
    assert overall["3d"]["count"] == 3
    assert abs(overall["3d"]["win_rate"] - 2 / 3) < 0.01
    assert abs(overall["3d"]["mean"] - (0.05 - 0.03 + 0.02) / 3) < 0.001


def test_compute_stats_by_score_tier():
    """验证按评分分档统计。"""
    hits = [
        BacktestHit("A/USDT", "2026-01-15", 14, 0.10, 0.3, 0.65,
                     {"3d": 0.05, "7d": 0.10, "14d": 0.15, "30d": 0.20}),
        BacktestHit("B/USDT", "2026-01-20", 10, 0.08, 0.4, 0.50,
                     {"3d": -0.03, "7d": 0.02, "14d": -0.05, "30d": 0.08}),
        BacktestHit("C/USDT", "2026-02-01", 12, 0.12, 0.2, 0.35,
                     {"3d": 0.02, "7d": -0.01, "14d": None, "30d": None}),
    ]
    stats = compute_stats(hits)

    tiers = stats["by_tier"]
    assert tiers["high"]["3d"]["count"] == 1
    assert tiers["mid"]["3d"]["count"] == 1
    assert tiers["low"]["3d"]["count"] == 1
    assert tiers["high"]["3d"]["win_rate"] == 1.0
    assert tiers["low"]["3d"]["win_rate"] == 1.0


def test_format_stats_contains_key_info():
    """验证格式化输出包含关键信息。"""
    hits = [
        BacktestHit("A/USDT", "2026-01-15", 14, 0.10, 0.3, 0.65,
                     {"3d": 0.05, "7d": 0.10, "14d": 0.15, "30d": 0.20}),
    ]
    stats = compute_stats(hits)
    output = format_stats(stats)

    assert "整体统计" in output
    assert "3d" in output
    assert "7d" in output
    assert "胜率" in output
    assert "高分" in output
    assert "中分" in output
    assert "低分" in output


def test_backtest_empty_input():
    """空K线输入应返回空命中列表。"""
    config = {
        "window_min_days": 7,
        "window_max_days": 14,
        "volume_ratio": 0.5,
        "drop_min": 0.05,
        "drop_max": 0.15,
        "max_daily_change": 0.05,
    }
    hits = run_backtest({}, config)
    assert hits == []


def test_backtest_no_match():
    """持续上涨的K线不应命中任何形态。"""
    prices = [100 + i * 2 for i in range(60)]
    volumes = [1000] * 60
    df = _make_klines(prices, volumes)

    config = {
        "window_min_days": 7,
        "window_max_days": 14,
        "volume_ratio": 0.5,
        "drop_min": 0.05,
        "drop_max": 0.15,
        "max_daily_change": 0.05,
    }
    hits = run_backtest({"UP/USDT": df}, config)
    assert len(hits) == 0


def test_split_hits_by_median_date():
    hits = [
        BacktestHit("A/USDT", "2026-01-01", 14, 0.1, 0.3, 0.7, {"3d": 0.01}),
        BacktestHit("B/USDT", "2026-03-01", 14, 0.1, 0.3, 0.7, {"3d": 0.02}),
    ]
    early, late = split_hits_by_median_date(hits)
    assert len(early) == 1 and early[0].symbol == "A/USDT"
    assert len(late) == 1 and late[0].symbol == "B/USDT"


def test_compute_signal_verification_splits():
    hits = [
        BacktestHit("A/USDT", "2026-01-01", 14, 0.1, 0.3, 0.65, {"3d": 0.05}),
        BacktestHit("B/USDT", "2026-02-01", 14, 0.1, 0.3, 0.65, {"3d": -0.02}),
        BacktestHit("C/USDT", "2026-03-01", 14, 0.1, 0.3, 0.35, {"3d": 0.01}),
    ]
    sv = compute_signal_verification_splits(hits, min_score=0.6, period="3d")
    assert sv["full"]["count"] == 2
    txt = format_signal_verification(sv)
    assert "Signal 分段验证" in txt
    assert "后半段" in txt


def test_run_backtest_unknown_mode_raises():
    """未知 mode 必须抛错,避免静默回退掩盖问题。"""
    with pytest.raises(ValueError):
        run_backtest({}, {}, mode="not_a_mode")


def test_run_backtest_valid_modes_accept_empty_input():
    """所有合法 mode 在空输入下均返回空列表(冒烟测试,确保分发表覆盖)。"""
    for mode in VALID_MODES:
        hits = run_backtest({}, {}, mode=mode)
        assert hits == [], f"mode={mode} 在空输入下应返回 []"


def test_build_btc_bullish_map_with_btc_data():
    """_build_btc_bullish_map 在有 BTC 数据时返回 date->bool 映射。"""
    from scanner.backtest import _build_btc_bullish_map
    n = 60
    # 构造一个明显趋势向上的 BTC 序列(close 一路涨)
    prices = [100 + i * 1.5 for i in range(n)]
    btc_df = _make_klines(prices, [1000] * n)
    by_date = _build_btc_bullish_map({"BTC/USDT": btc_df}, ema_period=20)

    assert len(by_date) > 0
    # 数据足量后所有日子都应是 bullish (close > EMA)
    bullish_count = sum(1 for v in by_date.values() if v)
    assert bullish_count >= len(by_date) * 0.8, "趋势向上时大部分日子应识别为 bullish"


def test_build_btc_bullish_map_without_btc_returns_empty():
    """klines 中无 BTC 时返回空 dict (调用方应回退)。"""
    from scanner.backtest import _build_btc_bullish_map
    btc_df = _make_klines([100] * 30, [1000] * 30)
    out = _build_btc_bullish_map({"ETH/USDT": btc_df}, ema_period=10)
    assert out == {}


def test_build_btc_bullish_map_insufficient_data():
    """BTC 数据不足 ema_period 时返回空 dict。"""
    from scanner.backtest import _build_btc_bullish_map
    btc_df = _make_klines([100] * 5, [1000] * 5)
    out = _build_btc_bullish_map({"BTC/USDT": btc_df}, ema_period=50)
    assert out == {}

