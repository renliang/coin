"""MACD 选币检测器 — 日线趋势跟随做多。

信号（最新已收盘日线三条件齐备）：
  ① MACD 零轴上刚金叉：dif 上穿 dea 且 dif>0
  ② 收盘站上 SMA20
  ③ 当日放量：volume > vol_mult × SMA(volume, vol_ma_period)
纯扫描推荐，出场模拟在 scanner/backtest.py（收盘跌破 SMA20 次日走）。
score 仅用于排序：放量深度 + 距均线幅度 + MACD 柱强度。
"""

from dataclasses import dataclass, field

import pandas as pd

from scanner.indicators import macd, sma

SIGNAL_TYPE_LONG = "MACD金叉"

DEFAULT_CFG = {
    "timeframe": "1d",
    "macd_fast": 12,
    "macd_slow": 26,
    "macd_signal": 9,
    "sma_period": 20,
    "vol_ma_period": 20,
    "vol_mult": 1.5,
    "vol_depth_norm": 2.0,
    "dist_norm": 0.10,
    "hist_norm": 0.01,
    "tp1": 0.40,
    "tp2": 0.80,
}

MIN_BARS = 35  # EMA26 + SMA20 预热


@dataclass(frozen=True)
class MACDResult:
    matched: bool = False
    tag: str = ""
    score: float = 0.0
    entry_price: float = 0.0
    stop_loss_price: float = 0.0
    take_profit_price: float = 0.0
    signal_type: str = ""
    breakdown: dict = field(default_factory=dict)


def compute_macd_indicators(df: pd.DataFrame, cfg: dict | None = None) -> pd.DataFrame:
    """一次性计算 MACD 全部列（供扫描与向量化回测共用）。"""
    c = {**DEFAULT_CFG, **(cfg or {})}
    close = df["close"].astype(float)
    out = df.copy()
    dif, dea, hist = macd(close, c["macd_fast"], c["macd_slow"], c["macd_signal"])
    out["dif"] = dif
    out["dea"] = dea
    out["hist"] = hist
    out["sma20"] = sma(close, c["sma_period"])
    out["vol_ma"] = df["volume"].astype(float).rolling(c["vol_ma_period"]).mean()
    return out


def entry_mask(ind: pd.DataFrame, cfg: dict | None = None) -> pd.Series:
    """向量化三条件入场。返回 bool Series，索引与 ind 对齐。"""
    c = {**DEFAULT_CFG, **(cfg or {})}
    golden = (ind["dif"] > ind["dea"]) & (ind["dif"].shift(1) <= ind["dea"].shift(1)) & (ind["dif"] > 0)
    above = ind["close"].astype(float) > ind["sma20"]
    volup = ind["volume"].astype(float) > c["vol_mult"] * ind["vol_ma"]
    return (golden & above & volup).fillna(False)


def _macd_score(row: pd.Series, c: dict) -> tuple[float, dict]:
    close = float(row["close"])
    vol_ratio = float(row["volume"]) / float(row["vol_ma"]) if row["vol_ma"] else 0.0
    vol_depth = min(1.0, max(0.0, (vol_ratio - 1.0) / c["vol_depth_norm"]))
    dist_depth = min(1.0, max(0.0, (close / float(row["sma20"]) - 1.0) / c["dist_norm"]))
    hist_depth = min(1.0, max(0.0, (float(row["dif"]) - float(row["dea"])) / close / c["hist_norm"]))
    score = min(1.0, 0.5 * vol_depth + 0.3 * dist_depth + 0.2 * hist_depth)
    breakdown = {
        "vol_ratio": round(vol_ratio, 2),
        "dist_above_sma20": round(close / float(row["sma20"]) - 1.0, 4),
        "vol_depth": round(vol_depth, 4),
        "dist_depth": round(dist_depth, 4),
        "hist_depth": round(hist_depth, 4),
    }
    return round(score, 4), breakdown


def detect_macd(df: pd.DataFrame, cfg: dict | None = None, direction: str = "both") -> MACDResult:
    """检测最新日线是否触发 MACD 做多信号。direction 为 short/none 时不产出。"""
    if direction in ("short", "none"):
        return MACDResult()
    c = {**DEFAULT_CFG, **(cfg or {})}
    if df is None or len(df) < MIN_BARS:
        return MACDResult()

    ind = compute_macd_indicators(df, c)
    mask = entry_mask(ind, c)
    i = len(ind) - 1
    if not bool(mask.iloc[i]):
        return MACDResult()

    row = ind.iloc[i]
    score, breakdown = _macd_score(row, c)
    entry = float(row["close"])
    sl = float(row["sma20"])
    breakdown.update({
        "dif": round(float(row["dif"]), 6),
        "dea": round(float(row["dea"]), 6),
        "exit_rule": (
            f"生死线 SMA20 收盘破线次日走；止盈 +{c['tp1']:.0%} 减一批 / "
            f"+{c['tp2']:.0%} 再减 / 跌破均线清仓"
        ),
    })
    return MACDResult(
        matched=True,
        tag="macd_golden",
        score=score,
        entry_price=entry,
        stop_loss_price=sl,
        take_profit_price=entry * (1 + c["tp1"]),
        signal_type=SIGNAL_TYPE_LONG,
        breakdown=breakdown,
    )
