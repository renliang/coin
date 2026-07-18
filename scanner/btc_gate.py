"""BTC 全局保护门 — 借鉴 NostalgiaForInfinity 的 BTC protection 思想。

与旧 trend_gate（对每个标的自身做 EMA 方向门）不同，这是**全局**开关：
用 BTC 的状态决定整个扫描允许的方向。

规则（默认值可由 config.btc_gate 覆盖）：
  - BTC close < EMA(ema_period) × (1 + long_margin) → 禁多（只允许空）
    （long_margin=0 即贴着 EMA 上方就放多；>0 则要求 BTC 高出 EMA 一定
     幅度才放多，挡掉"弱势上方"逆风做多）
  - BTC 近 drop_lookback 根累计跌幅 ≤ -drop_pct → 急跌，禁多
  - BTC close > EMA 且近端急涨 ≥ +drop_pct     → 急涨，禁空
两者都触发时 allow="none"。
"""

from dataclasses import dataclass, field

import pandas as pd

from scanner.indicators import ema

DEFAULT_CFG = {
    "enabled": True,
    "ema_period": 50,
    "drop_lookback": 12,   # 4h×12=48h
    "drop_pct": 0.06,
    "long_margin": 0.0,    # BTC 需高于 EMA 此比例才放多（0=贴着即放行）
}


@dataclass(frozen=True)
class BTCGateResult:
    allow: str = "both"    # "both" | "long" | "short" | "none"
    detail: dict = field(default_factory=dict)


def btc_gate(btc_df: pd.DataFrame | None, cfg: dict | None = None) -> BTCGateResult:
    """按最新收盘 K 计算全局放行方向。BTC 数据缺失时退化为不限制。"""
    c = {**DEFAULT_CFG, **(cfg or {})}
    if not c["enabled"]:
        return BTCGateResult(allow="both", detail={"enabled": False})
    if btc_df is None or len(btc_df) < max(c["ema_period"], c["drop_lookback"] + 1):
        return BTCGateResult(allow="both", detail={"degraded": "btc_data_missing"})

    close = btc_df["close"].astype(float)
    ema_val = float(ema(close, c["ema_period"]).iloc[-1])
    last = float(close.iloc[-1])
    ref = float(close.iloc[-1 - c["drop_lookback"]])
    change = (last - ref) / ref

    bearish = last < ema_val
    below_long_min = last < ema_val * (1 + c["long_margin"])   # 未达做多安全边际
    crashing = change <= -c["drop_pct"]
    pumping = change >= c["drop_pct"]

    block_long = below_long_min or crashing
    block_short = (not bearish) and pumping

    if block_long and block_short:
        allow = "none"
    elif block_long:
        allow = "short"
    elif block_short:
        allow = "long"
    else:
        allow = "both"
    return BTCGateResult(allow=allow, detail={
        "btc_close": round(last, 2),
        "btc_ema": round(ema_val, 2),
        "long_min": round(ema_val * (1 + c["long_margin"]), 2),
        "recent_change": round(change, 4),
        "bearish": bearish,
        "below_long_min": below_long_min,
        "crashing": crashing,
        "pumping": pumping,
    })


def precompute_btc_allow(btc_df: pd.DataFrame, cfg: dict | None = None) -> pd.Series:
    """为回测预计算逐 bar 放行方向（只用截至该 bar 的信息，无前视）。"""
    c = {**DEFAULT_CFG, **(cfg or {})}
    close = btc_df["close"].astype(float)
    ema_s = ema(close, c["ema_period"])
    change = close.pct_change(periods=c["drop_lookback"])

    bearish = close < ema_s
    below_long_min = close < ema_s * (1 + c["long_margin"])
    crashing = change <= -c["drop_pct"]
    pumping = change >= c["drop_pct"]
    block_long = below_long_min | crashing
    block_short = (~bearish) & pumping

    allow = pd.Series("both", index=btc_df.index)
    allow[block_long & block_short] = "none"
    allow[block_long & ~block_short] = "short"
    allow[~block_long & block_short] = "long"
    # 预热区（EMA/涨跌幅未就绪）保守放行
    warmup = max(c["ema_period"], c["drop_lookback"] + 1)
    allow.iloc[: warmup - 1] = "both"
    return allow
