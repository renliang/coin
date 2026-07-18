"""纯 pandas 技术指标 — E0V1E 策略所需的最小集合。

不依赖 talib / pandas_ta：
  - rsi 用 Wilder 平滑（ewm alpha=1/period），与 talib.RSI 对齐；
  - cti 是 Ehlers 相关趋势指标（收盘价与时间序列的滚动皮尔逊相关），
    与 pandas_ta.cti 定义一致；
  - stoch_fastk 对应 talib.STOCHF 的 fastk（无平滑）；
  - cci 用滚动平均绝对偏差（与 talib.CCI 同式）。
"""

import numpy as np
import pandas as pd


def sma(series: pd.Series, period: int) -> pd.Series:
    """简单移动平均。"""
    return series.rolling(window=period).mean()


def rsi(series: pd.Series, period: int = 14) -> pd.Series:
    """RSI（Wilder 平滑），输出 [0, 100]。前 period 根为 NaN。"""
    delta = series.diff()
    gain = delta.clip(lower=0.0)
    loss = (-delta).clip(lower=0.0)
    avg_gain = gain.ewm(alpha=1.0 / period, min_periods=period, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1.0 / period, min_periods=period, adjust=False).mean()
    rs = avg_gain / avg_loss
    out = 100.0 - 100.0 / (1.0 + rs)
    # avg_loss 为 0（纯涨）时 rs=inf → RSI=100；两者皆 0 时定义为 50
    out = out.where(avg_loss != 0, 100.0)
    out = out.where((avg_gain != 0) | (avg_loss != 0), 50.0)
    return out


def cti(series: pd.Series, length: int = 20) -> pd.Series:
    """Correlation Trend Indicator（Ehlers）。

    滚动窗口内收盘价与 [0..length-1] 的皮尔逊相关系数，取值 [-1, 1]。
    接近 1 表示强上升趋势，接近 -1 表示强下降趋势。
    """
    idx = pd.Series(np.arange(length), dtype=float)

    def _corr(window: np.ndarray) -> float:
        if np.std(window) == 0:
            return 0.0
        return float(np.corrcoef(window, idx)[0, 1])

    return series.rolling(window=length).apply(_corr, raw=True)


def stoch_fastk(
    high: pd.Series, low: pd.Series, close: pd.Series, period: int = 5
) -> pd.Series:
    """随机指标 fastk（未平滑），输出 [0, 100]。区间高低相等时为 50。"""
    ll = low.rolling(window=period).min()
    hh = high.rolling(window=period).max()
    rng = hh - ll
    k = 100.0 * (close - ll) / rng
    return k.where(rng != 0, 50.0)


def cci(
    high: pd.Series, low: pd.Series, close: pd.Series, period: int = 20
) -> pd.Series:
    """商品通道指数 CCI。典型价与其均值的偏离 / (0.015 × 平均绝对偏差)。"""
    tp = (high + low + close) / 3.0
    tp_sma = tp.rolling(window=period).mean()
    mad = tp.rolling(window=period).apply(
        lambda w: float(np.mean(np.abs(w - np.mean(w)))), raw=True
    )
    out = (tp - tp_sma) / (0.015 * mad)
    return out.where(mad != 0, 0.0)


def ema(series: pd.Series, period: int) -> pd.Series:
    """指数移动平均。"""
    return series.ewm(span=period, adjust=False).mean()


def macd(
    series: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9
) -> tuple[pd.Series, pd.Series, pd.Series]:
    """MACD（DIF/DEA/柱）。dif=EMA(fast)-EMA(slow)，dea=EMA(dif,signal)，hist=dif-dea。"""
    dif = ema(series, fast) - ema(series, slow)
    dea = ema(dif, signal)
    hist = dif - dea
    return dif, dea, hist
