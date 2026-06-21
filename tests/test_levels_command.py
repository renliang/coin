"""levels 聚合层测试 — compute_levels（指标 + 趋势 + 支撑/阻力汇总）。

复用 scanner.levels 已有的 find_pivot_* 基础设施。纯函数，合成 DataFrame 测试。
"""

import numpy as np
import pandas as pd
import pytest

from scanner.levels import compute_levels, LevelsResult, _cluster_levels


def _make_df(closes: list[float], hl_spread: float = 0.005) -> pd.DataFrame:
    closes = np.array(closes, dtype=float)
    return pd.DataFrame({
        "timestamp": pd.date_range("2026-01-01", periods=len(closes), freq="D"),
        "open": closes,
        "high": closes * (1 + hl_spread),
        "low": closes * (1 - hl_spread),
        "close": closes,
        "volume": np.full(len(closes), 1_000_000.0),
    })


def _uptrend(n: int = 60) -> pd.DataFrame:
    return _make_df(list(np.linspace(1.0, 2.0, n)))


def _downtrend(n: int = 60) -> pd.DataFrame:
    return _make_df(list(np.linspace(2.0, 1.0, n)))


def _oscillating() -> pd.DataFrame:
    return _make_df([1.0, 1.5, 1.2, 1.8, 1.1, 1.6, 1.3, 1.7, 1.0, 1.4] * 6)


class TestClusterLevels:
    def test_merges_nearby(self):
        merged = _cluster_levels([1.00, 1.005, 1.50], tol_pct=1.0)
        assert len(merged) == 2
        assert merged[0] == pytest.approx(1.0025, abs=0.001)
        assert merged[1] == pytest.approx(1.50)

    def test_keeps_distinct(self):
        assert len(_cluster_levels([1.0, 1.2, 1.5], tol_pct=1.0)) == 3

    def test_empty(self):
        assert _cluster_levels([], tol_pct=1.0) == []

    def test_unsorted_input(self):
        merged = _cluster_levels([1.50, 1.005, 1.00], tol_pct=1.0)
        assert merged == sorted(merged)


class TestComputeLevels:
    def test_returns_dataclass(self):
        r = compute_levels("X/USDT", _uptrend(), _uptrend(40), last_price=2.0)
        assert isinstance(r, LevelsResult)
        assert r.symbol == "X/USDT"

    def test_resistances_above_price(self):
        r = compute_levels("X/USDT", _oscillating(), _oscillating(), last_price=1.35)
        assert all(lv > 1.35 for lv in r.resistances)

    def test_supports_below_price(self):
        r = compute_levels("X/USDT", _oscillating(), _oscillating(), last_price=1.35)
        assert all(lv < 1.35 for lv in r.supports)

    def test_resistances_sorted_near_to_far(self):
        r = compute_levels("X/USDT", _oscillating(), _oscillating(), last_price=1.35)
        assert list(r.resistances) == sorted(r.resistances)

    def test_supports_sorted_near_to_far(self):
        r = compute_levels("X/USDT", _oscillating(), _oscillating(), last_price=1.35)
        assert list(r.supports) == sorted(r.supports, reverse=True)

    def test_trend_bullish(self):
        up = _uptrend()
        r = compute_levels("X/USDT", up, _uptrend(40), last_price=float(up["close"].iloc[-1]))
        assert r.trend == "多头排列"

    def test_trend_bearish(self):
        dn = _downtrend()
        r = compute_levels("X/USDT", dn, _downtrend(40), last_price=float(dn["close"].iloc[-1]))
        assert r.trend == "空头排列"

    def test_atr_pct_positive(self):
        r = compute_levels("X/USDT", _uptrend(), _uptrend(40), last_price=2.0)
        assert r.atr_pct > 0

    def test_indicators_present(self):
        r = compute_levels("X/USDT", _uptrend(), _uptrend(40), last_price=2.0)
        assert r.ema20_d > 0 and r.ema50_d > 0
        assert 0 <= r.rsi_d <= 100
        assert r.ema20_4h > 0
        assert r.swing_high_30d >= r.swing_low_30d

    def test_frozen(self):
        r = compute_levels("X/USDT", _uptrend(), _uptrend(40), last_price=2.0)
        with pytest.raises(Exception):
            r.trend = "x"
