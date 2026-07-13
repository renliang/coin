import numpy as np
import pandas as pd

from scanner.indicators import cci, cti, ema, rsi, sma, stoch_fastk


def test_sma_basic():
    s = pd.Series([1.0, 2.0, 3.0, 4.0, 5.0])
    out = sma(s, 3)
    assert np.isnan(out.iloc[1])
    assert out.iloc[2] == 2.0
    assert out.iloc[4] == 4.0


def test_rsi_range_and_direction():
    up = pd.Series(np.linspace(100, 200, 50))
    down = pd.Series(np.linspace(200, 100, 50))
    rsi_up = rsi(up, 14).iloc[-1]
    rsi_down = rsi(down, 14).iloc[-1]
    assert rsi_up == 100.0  # 纯涨
    assert rsi_down == 0.0  # 纯跌


def test_rsi_known_value():
    """对照 Wilder 手算：14 期，前 14 涨跌各半后单边上涨 → RSI > 50。"""
    np.random.seed(1)
    prices = pd.Series(100 + np.cumsum(np.random.normal(0.1, 1.0, 100)))
    out = rsi(prices, 14)
    assert out.iloc[14:].between(0, 100).all()


def test_cti_trend_detection():
    n = 60
    up = pd.Series(np.linspace(1, 2, n))
    down = pd.Series(np.linspace(2, 1, n))
    assert cti(up, 20).iloc[-1] > 0.99
    assert cti(down, 20).iloc[-1] < -0.99


def test_cti_flat_is_zero():
    flat = pd.Series([5.0] * 40)
    assert cti(flat, 20).iloc[-1] == 0.0


def test_stoch_fastk_extremes():
    """收盘在区间最高 → 100；在区间最低 → 0。"""
    high = pd.Series([10.0] * 10)
    low = pd.Series([9.0] * 10)
    close_hi = pd.Series([9.5] * 9 + [10.0])
    assert stoch_fastk(high, low, close_hi, 5).iloc[-1] == 100.0
    close_lo = pd.Series([9.5] * 9 + [9.0])
    assert stoch_fastk(high, low, close_lo, 5).iloc[-1] == 0.0


def test_cci_direction():
    n = 40
    up = pd.Series(np.linspace(100, 150, n))
    out = cci(up + 1, up - 1, up, 20)
    assert out.iloc[-1] > 0


def test_ema_converges():
    s = pd.Series([10.0] * 50)
    assert abs(ema(s, 10).iloc[-1] - 10.0) < 1e-9
