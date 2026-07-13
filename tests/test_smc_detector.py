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


def _patch_smc_lib(monkeypatch, n, struct_dir, ob_top, ob_bottom, broken_idx, mitigated=0.0):
    """monkeypatch smc 库输出，精确控制结构与 OB 区，测试点位计算逻辑。

    注意库真实语义：MitigatedIndex=OB 被击穿失效的时刻（bullish: low<Bottom；
    bearish: high>Top），未击穿时为 0（zeros 初始化，不是 NaN）。
    """
    from smartmoneyconcepts import smc

    nan = float("nan")
    shl = pd.DataFrame({"HighLow": [nan] * n, "Level": [nan] * n})
    bc = pd.DataFrame({"BOS": [nan] * n, "CHOCH": [nan] * n, "BrokenIndex": [nan] * n})
    bc.loc[broken_idx - 5, "BOS"] = float(struct_dir)
    bc.loc[broken_idx - 5, "BrokenIndex"] = float(broken_idx)
    obs = pd.DataFrame({
        "OB": [float(struct_dir)],
        "Top": [ob_top], "Bottom": [ob_bottom],
        "OBVolume": [1000.0], "MitigatedIndex": [mitigated], "Percentage": [50.0],
    })
    fvgs = pd.DataFrame({"FVG": [nan], "Top": [nan], "Bottom": [nan], "MitigatedIndex": [nan]})
    monkeypatch.setattr(smc, "swing_highs_lows", lambda ohlc, swing_length: shl)
    monkeypatch.setattr(smc, "bos_choch", lambda ohlc, shl_: bc)
    monkeypatch.setattr(smc, "ob", lambda ohlc, shl_: obs)
    monkeypatch.setattr(smc, "fvg", lambda ohlc: fvgs)


def test_long_entry_is_signal_bar_close(monkeypatch):
    """做多：价格已进入 OB 区时，entry 必须是信号 bar 收盘价（边沿价不可执行）。"""
    n = 100
    closes = [110.0] * (n - 1) + [97.0]   # 最后一根跌入 OB [95, 98]
    lows = [109.0] * (n - 1) + [96.5]
    df = _make_klines(closes, highs=[111.0] * n, lows=lows)
    _patch_smc_lib(monkeypatch, n, struct_dir=1, ob_top=98.0, ob_bottom=95.0, broken_idx=90)

    res = detect_smc(df)
    assert res.matched and res.direction == "long"
    assert res.entry_price == 97.0                      # 收盘价，而非 ob_top=98
    assert res.stop_loss_price == round(95.0 * 0.995, 8)
    expected_tp = 97.0 + 2.0 * (97.0 - 95.0 * 0.995)
    assert abs(res.take_profit_price - expected_tp) < 1e-6


def test_short_entry_is_signal_bar_close(monkeypatch):
    """做空：价格已进入 OB 区时，entry 必须是信号 bar 收盘价（边沿价不可执行）。"""
    n = 100
    closes = [90.0] * (n - 1) + [102.5]   # 最后一根涨入 OB [102, 105]
    highs = [91.0] * (n - 1) + [103.5]
    df = _make_klines(closes, highs=highs, lows=[89.0] * n)
    _patch_smc_lib(monkeypatch, n, struct_dir=-1, ob_top=105.0, ob_bottom=102.0, broken_idx=90)

    res = detect_smc(df)
    assert res.matched and res.direction == "short"
    assert res.entry_price == 102.5                     # 收盘价，而非 ob_bottom=102
    assert res.stop_loss_price == round(105.0 * 1.005, 8)
    expected_tp = 102.5 - 2.0 * (105.0 * 1.005 - 102.5)
    assert abs(res.take_profit_price - expected_tp) < 1e-6


def test_tight_stop_signal_filtered(monkeypatch):
    """止损距离 < min_sl_dist（默认 2.5%）的信号必须被过滤。

    收盘深入 OB 贴近止损边时止损极薄，容易被噪音扫掉——2026-07-13
    线上 22 笔止损约半数属此类；回测显示该组平均收益也显著偏低。
    """
    n = 100
    closes = [110.0] * (n - 1) + [95.5]   # 深入 OB [95, 98]，SL=94.525，距离仅 ~1%
    lows = [109.0] * (n - 1) + [95.2]
    df = _make_klines(closes, highs=[111.0] * n, lows=lows)
    _patch_smc_lib(monkeypatch, n, struct_dir=1, ob_top=98.0, ob_bottom=95.0, broken_idx=90)
    assert detect_smc(df).matched is False

    # 同形态但显式放宽阈值则放行（验证过滤来自 min_sl_dist 而非其他条件）
    res = detect_smc(df, cfg={"min_sl_dist": 0.005})
    assert res.matched and res.entry_price == 95.5


def test_just_broken_ob_no_signal(monkeypatch):
    """OB 本根刚被击穿（MitigatedIndex==n-1）不得出信号。

    旧实现把「刚击穿」当「回踩触及」——做空信号恰好出现在价格突破
    阻力的瞬间（CHR bug 的根因），必须拒绝。
    """
    n = 100
    closes = [90.0] * (n - 1) + [103.0]
    highs = [91.0] * (n - 1) + [106.0]    # high 已冲破 OB 顶 105 → 击穿
    df = _make_klines(closes, highs=highs, lows=[89.0] * n)
    _patch_smc_lib(
        monkeypatch, n, struct_dir=-1, ob_top=105.0, ob_bottom=102.0,
        broken_idx=90, mitigated=float(n - 1),
    )
    assert detect_smc(df).matched is False


def test_lingering_inside_zone_no_repeat_signal(monkeypatch):
    """价格已在 OB 区内盘整（上一根也在区内）不重复出信号，只认首次回踩进入。"""
    n = 100
    closes = [110.0] * (n - 2) + [97.5, 97.0]
    lows = [109.0] * (n - 2) + [96.8, 96.5]   # 倒数第二根 low 96.8 已进区 [95,98]
    df = _make_klines(closes, highs=[111.0] * n, lows=lows)
    _patch_smc_lib(monkeypatch, n, struct_dir=1, ob_top=98.0, ob_bottom=95.0, broken_idx=90)
    assert detect_smc(df).matched is False


def test_smoke_on_real_shape_data():
    """较大随机游走数据上不抛异常且结果结构完整。"""
    rng = np.random.default_rng(42)
    closes = list(100 * np.exp(np.cumsum(rng.normal(0, 0.01, 500))))
    res = detect_smc(_make_klines(closes))
    assert isinstance(res, SMCResult)
    if res.matched:
        assert res.entry_price > 0
        assert res.stop_loss_price > 0
