"""E0V1E 检测器 — 移植自开源策略 ssssi/freqtrade_strs 的 E0V1E.py。

原版为 freqtrade 5m 均值回归策略（币安现货实盘跟单公开验证）：
  入场（两组条件任一满足，只做多）：
    buy_1:   rsi_slow 下降 & rsi_fast < 40 & rsi > 42 & close < SMA15×0.973 & cti < 0.69
    buy_new: rsi_slow 下降 & rsi_fast < 34 & rsi > 28 & close < SMA15×0.96  & cti < 0.69
  出场（动态，由回测模拟 / 推荐附注说明）：
    fastk > 84 获利了结；cci > 80 且亏损 < 3% 提前离场；
    跟踪止盈 +3% 启动、回撤 0.2% 触发；硬止损 -25%。

本模块只负责入场检测与推荐点位；出场模拟在 scanner/backtest.py。
score 仅用于扫描排序（超卖深度越大分越高），不是原版概念。
"""

from dataclasses import dataclass, field

import pandas as pd

from scanner.indicators import cci, cti, rsi, sma, stoch_fastk

# 原版 hyperopt 默认参数
DEFAULT_CFG = {
    "buy_rsi_fast": 40,
    "buy_rsi": 42,
    "buy_sma_ratio": 0.973,
    "buy_cti": 0.69,
    "buy_new_rsi_fast": 34,
    "buy_new_rsi": 28,
    "buy_new_sma_ratio": 0.96,
    "sma_period": 15,
    "cti_length": 20,
    "rsi_period": 14,
    "rsi_fast_period": 4,
    "rsi_slow_period": 20,
    "fastk_period": 5,
    "cci_period": 20,
    # 出场（回测模拟 / 推荐附注）
    "sell_fastk": 84,
    "cci_loss_threshold": 80,
    "cci_loss_min_profit": -0.03,
    "trailing_offset": 0.03,
    "trailing_pct": 0.002,
    "hard_stop_loss": 0.25,
    "cooldown_bars": 96,
    "max_hold_bars": 576,  # 5m×576=48h 时间止损（原版无，回测收尾用）
}

MIN_BARS = 40  # cti(20) + rsi_slow(20) 预热


@dataclass(frozen=True)
class E0V1EResult:
    matched: bool = False
    tag: str = ""            # "buy_1" | "buy_new" | "buy_1 buy_new"
    score: float = 0.0       # 超卖深度排序分 [0, 1]
    entry_price: float = 0.0
    stop_loss_price: float = 0.0
    take_profit_price: float = 0.0
    breakdown: dict = field(default_factory=dict)


def compute_e0v1e_indicators(df: pd.DataFrame, cfg: dict | None = None) -> pd.DataFrame:
    """为整段 K 线一次性计算 E0V1E 全部指标列（供扫描与向量化回测共用）。"""
    c = {**DEFAULT_CFG, **(cfg or {})}
    close = df["close"].astype(float)
    out = df.copy()
    out["sma_15"] = sma(close, c["sma_period"])
    out["cti"] = cti(close, c["cti_length"])
    out["rsi"] = rsi(close, c["rsi_period"])
    out["rsi_fast"] = rsi(close, c["rsi_fast_period"])
    out["rsi_slow"] = rsi(close, c["rsi_slow_period"])
    out["fastk"] = stoch_fastk(
        out["high"].astype(float), out["low"].astype(float), close, c["fastk_period"]
    )
    out["cci"] = cci(
        out["high"].astype(float), out["low"].astype(float), close, c["cci_period"]
    )
    return out


def entry_mask(ind: pd.DataFrame, cfg: dict | None = None) -> tuple[pd.Series, pd.Series]:
    """向量化入场条件。返回 (buy_1_mask, buy_new_mask)，索引与 ind 对齐。"""
    c = {**DEFAULT_CFG, **(cfg or {})}
    rsi_slow_declining = ind["rsi_slow"] < ind["rsi_slow"].shift(1)
    common = rsi_slow_declining & (ind["cti"] < c["buy_cti"])
    buy_1 = (
        common
        & (ind["rsi_fast"] < c["buy_rsi_fast"])
        & (ind["rsi"] > c["buy_rsi"])
        & (ind["close"] < ind["sma_15"] * c["buy_sma_ratio"])
    )
    buy_new = (
        common
        & (ind["rsi_fast"] < c["buy_new_rsi_fast"])
        & (ind["rsi"] > c["buy_new_rsi"])
        & (ind["close"] < ind["sma_15"] * c["buy_new_sma_ratio"])
    )
    return buy_1.fillna(False), buy_new.fillna(False)


def _sort_score(row: pd.Series, tag: str, c: dict) -> tuple[float, dict]:
    """超卖深度排序分：rsi_fast 越低、价格偏离 SMA 越深、cti 越低分越高。"""
    rsi_fast_depth = max(0.0, (c["buy_rsi_fast"] - float(row["rsi_fast"])) / c["buy_rsi_fast"])
    sma_line = float(row["sma_15"]) * c["buy_sma_ratio"]
    dev_depth = max(0.0, (sma_line - float(row["close"])) / sma_line) / 0.05  # 5% 偏离封顶
    dev_depth = min(1.0, dev_depth)
    cti_depth = min(1.0, max(0.0, (c["buy_cti"] - float(row["cti"])) / (c["buy_cti"] + 1.0)))
    bonus = 0.1 if "buy_new" in tag else 0.0
    score = min(1.0, 0.4 * rsi_fast_depth + 0.4 * dev_depth + 0.2 * cti_depth + bonus)
    breakdown = {
        "rsi_fast_depth": round(rsi_fast_depth, 4),
        "dev_depth": round(dev_depth, 4),
        "cti_depth": round(cti_depth, 4),
        "buy_new_bonus": bonus,
    }
    return round(score, 4), breakdown


def detect_e0v1e(df: pd.DataFrame, cfg: dict | None = None) -> E0V1EResult:
    """检测最后一根收盘 K 是否触发 E0V1E 入场。

    推荐点位：entry=现价；SL=硬止损（原版 -25%，signal 层会按 max_stop_loss
    收紧展示）；TP=跟踪止盈启动位 +4% 作参考（实际出场是动态规则）。
    """
    c = {**DEFAULT_CFG, **(cfg or {})}
    if df is None or len(df) < MIN_BARS:
        return E0V1EResult()

    ind = compute_e0v1e_indicators(df, c)
    buy_1, buy_new = entry_mask(ind, c)
    i = len(ind) - 1
    hit_1 = bool(buy_1.iloc[i])
    hit_new = bool(buy_new.iloc[i])
    if not hit_1 and not hit_new:
        return E0V1EResult()

    tag = " ".join(t for t, hit in (("buy_1", hit_1), ("buy_new", hit_new)) if hit)
    row = ind.iloc[i]
    score, breakdown = _sort_score(row, tag, c)
    entry = float(row["close"])
    breakdown.update({
        "rsi_fast": round(float(row["rsi_fast"]), 2),
        "rsi": round(float(row["rsi"]), 2),
        "rsi_slow": round(float(row["rsi_slow"]), 2),
        "cti": round(float(row["cti"]), 4),
        "close_vs_sma15": round(entry / float(row["sma_15"]), 4),
        "exit_rule": (
            f"fastk>{c['sell_fastk']}获利离场 / 跟踪止盈+{c['trailing_offset']:.0%}启动"
            f"回撤{c['trailing_pct']:.1%} / cci>{c['cci_loss_threshold']}早停"
        ),
    })
    return E0V1EResult(
        matched=True,
        tag=tag,
        score=score,
        entry_price=entry,
        stop_loss_price=entry * (1 - c["hard_stop_loss"]),
        take_profit_price=entry * (1 + c["trailing_offset"] + 0.01),
        breakdown=breakdown,
    )
