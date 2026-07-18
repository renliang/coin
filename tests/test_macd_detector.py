import numpy as np
import pandas as pd

from scanner.macd_detector import detect_macd, entry_mask, compute_macd_indicators, MACDResult


def _klines(closes: list[float], vols: list[float]) -> pd.DataFrame:
    n = len(closes)
    s = pd.Series(closes, dtype=float)
    return pd.DataFrame({
        "timestamp": pd.date_range("2026-01-01", periods=n, freq="1D"),
        "open": s, "high": s * 1.01, "low": s * 0.99, "close": s,
        "volume": pd.Series(vols, dtype=float),
    })


def _dip_then_rebound():
    """上涨→浅回调→再上放量：制造干净的“零轴上刚金叉 + 站上SMA20 + 放量”。
    深跌后回升会在零轴【下】金叉（dif<0），不满足零轴上；故用浅回调保持 dif>0。
    金叉只在再上初期某一根成立（fresh cross），用 entry_mask 程序化定位。"""
    closes = (
        [100.0]*10
        + list(np.linspace(100, 135, 30))   # 上涨，dif 升到明显 >0
        + list(np.linspace(135, 128, 7))    # 浅回调，dif 回落但仍 >0（死叉）
        + list(np.linspace(128, 150, 15))   # 再上 → 零轴上金叉
    )
    n = len(closes)
    vols = [1.0]*n
    for k in range(47, n):              # 再上段放量 3×
        vols[k] = 3.0
    return _klines(closes, vols)


def _first_signal_bar(df):
    """返回三条件齐备的首个 bar 下标（entry_mask 命中），无则 -1。"""
    ind = compute_macd_indicators(df)
    idxs = np.flatnonzero(entry_mask(ind).values)
    return int(idxs[0]) if idxs.size else -1


def test_detect_hits_on_golden_cross_volume_above_sma():
    df = _dip_then_rebound()
    j = _first_signal_bar(df)
    assert j >= 0, "构造数据应至少有一个三条件齐备的 bar"
    sub = df.iloc[: j + 1].reset_index(drop=True)     # 截到命中 bar 为最后一根（指标因果，值不变）
    res = detect_macd(sub, direction="long")
    assert res.matched is True
    assert res.signal_type == "MACD金叉"
    assert res.entry_price == sub["close"].iloc[-1]
    assert res.stop_loss_price < res.entry_price < res.take_profit_price  # 多头点位方向
    assert 0.0 <= res.score <= 1.0


def test_no_hit_when_volume_flat():
    df = _dip_then_rebound()
    j = _first_signal_bar(df)
    sub = df.iloc[: j + 1].reset_index(drop=True)
    sub.loc[sub.index[-1], "volume"] = 1.0            # 命中根不放量 → 不中
    assert detect_macd(sub, direction="long").matched is False


def test_no_hit_when_below_sma():
    df = _dip_then_rebound()
    j = _first_signal_bar(df)
    sub = df.iloc[: j + 1].reset_index(drop=True)
    sub.loc[sub.index[-1], "close"] = 80.0            # 命中根收盘砸到 SMA 之下 → 不中
    assert detect_macd(sub, direction="long").matched is False


def test_direction_short_blocks_long_signal():
    df = _dip_then_rebound()
    j = _first_signal_bar(df)
    sub = df.iloc[: j + 1].reset_index(drop=True)
    assert detect_macd(sub, direction="short").matched is False


def test_entry_mask_is_boolean_series():
    df = _dip_then_rebound()
    ind = compute_macd_indicators(df)
    mask = entry_mask(ind)
    assert mask.dtype == bool
    assert len(mask) == len(df)
