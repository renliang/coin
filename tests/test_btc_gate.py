import numpy as np
import pandas as pd

from scanner.btc_gate import BTCGateResult, btc_gate, precompute_btc_allow


def _btc_df(closes: list[float]) -> pd.DataFrame:
    n = len(closes)
    s = pd.Series(closes, dtype=float)
    return pd.DataFrame({
        "timestamp": pd.date_range("2026-01-01", periods=n, freq="4h"),
        "open": s, "high": s * 1.01, "low": s * 0.99, "close": s,
        "volume": [1.0] * n,
    })


def test_disabled_returns_both():
    res = btc_gate(None, cfg={"enabled": False})
    assert res.allow == "both"


def test_missing_data_degrades_to_both():
    res = btc_gate(None)
    assert res.allow == "both"
    assert res.detail.get("degraded") == "btc_data_missing"


def test_uptrend_allows_both():
    df = _btc_df(list(np.linspace(50000, 55000, 100)))  # 温和上行, 涨幅<6%/12根
    res = btc_gate(df)
    assert res.allow == "both"


def test_below_ema_blocks_long():
    """长期横盘后跌破 EMA → 禁多。"""
    closes = [50000.0] * 80 + list(np.linspace(50000, 46000, 20))
    res = btc_gate(_btc_df(closes))
    assert res.allow == "short"
    assert res.detail["bearish"] is True


def test_crash_blocks_long():
    """快速急跌（近12根 -6%+）即使仍在 EMA 上也禁多。"""
    closes = list(np.linspace(40000, 60000, 88)) + list(np.linspace(60000, 55500, 12))
    res = btc_gate(_btc_df(closes))
    assert res.detail["crashing"] is True
    assert res.allow == "short"


def test_pump_blocks_short():
    """在 EMA 上方急涨 → 禁空。"""
    closes = [50000.0] * 88 + list(np.linspace(50000, 54000, 12))
    res = btc_gate(_btc_df(closes))
    assert res.detail["pumping"] is True
    assert res.allow == "long"


def test_precompute_matches_pointwise():
    """逐 bar 预计算与单点 btc_gate 在末端一致。"""
    closes = [50000.0] * 80 + list(np.linspace(50000, 46000, 20))
    df = _btc_df(closes)
    allow_series = precompute_btc_allow(df)
    assert allow_series.iloc[-1] == btc_gate(df).allow
    assert len(allow_series) == len(df)


def test_precompute_warmup_is_both():
    df = _btc_df([50000.0] * 100)
    allow_series = precompute_btc_allow(df)
    assert (allow_series.iloc[:49] == "both").all()


def test_long_margin_blocks_barely_above_ema():
    """BTC 仅微微高于 EMA(+0.5%)时，加 1% 做多边际应禁多（贴着 EMA 的弱势上方不放多）。"""
    closes = [50000.0] * 99 + [50250.0]        # 末根 +0.5%，在 1% 边际之内
    df = _btc_df(closes)
    assert btc_gate(df).allow == "both"        # 无边际(默认0)：贴着上方也放行
    res = btc_gate(df, cfg={"long_margin": 0.01})
    assert res.allow == "short"                # 加 1% 边际：+0.5% 不够 → 禁多


def test_long_margin_allows_when_clearly_above():
    """BTC 明显高于 EMA(+3%)时，即便有 1% 边际也放行做多。"""
    closes = [50000.0] * 99 + [51500.0]        # 末根 +3%
    res = btc_gate(_btc_df(closes), cfg={"long_margin": 0.01})
    assert res.allow == "both"


def test_long_margin_precompute_matches_pointwise():
    closes = [50000.0] * 99 + [50250.0]
    df = _btc_df(closes)
    allow_series = precompute_btc_allow(df, cfg={"long_margin": 0.01})
    assert allow_series.iloc[-1] == btc_gate(df, cfg={"long_margin": 0.01}).allow == "short"
