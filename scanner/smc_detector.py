"""SMC 检测器 — 基于开源库 joshyattridge/smart-money-concepts。

信号逻辑（做多示例，做空对称）：
  1. 最近 structure_lookback 根内出现看多 BOS/CHoCH（结构确认，
     以 BrokenIndex 为确认时点，避免用 swing 点标注造成前视）；
  2. 存在同方向未失效（MitigatedIndex 为空）的 Order Block，
     且当前价格回踩进入该 OB 区域（low ≤ OB.Top 且 close ≥ OB.Bottom）；
  3. 未填补的同向 FVG 与 OB 重叠时加分（confluence）。

推荐点位：entry=OB 上沿（做多回踩位），SL=OB 下沿外扩 sl_buffer，
TP=entry + rr × (entry - SL)。
"""

from dataclasses import dataclass, field

import pandas as pd

DEFAULT_CFG = {
    "swing_length": 5,   # 2026-07-10 实测: 10 在 4h 上 OB 过稀, 5 候选密度翻倍
    "structure_lookback": 60,   # 结构确认距今不超过 N 根
    "rr": 2.0,                  # 盈亏比
    "sl_buffer": 0.005,         # SL 在 OB 边界外扩 0.5%
    "min_score": 0.5,
    "choch_score": 0.45,        # CHoCH（趋势反转）强于 BOS（趋势延续）
    "bos_score": 0.35,
    "ob_score": 0.35,
    "fvg_bonus": 0.2,
}

MIN_BARS = 80

SIGNAL_TYPE_LONG = "SMC看多"
SIGNAL_TYPE_SHORT = "SMC看空"


@dataclass(frozen=True)
class SMCResult:
    matched: bool = False
    direction: str = ""          # "long" | "short"
    signal_type: str = ""
    score: float = 0.0
    entry_price: float = 0.0
    stop_loss_price: float = 0.0
    take_profit_price: float = 0.0
    breakdown: dict = field(default_factory=dict)


def _ohlc(df: pd.DataFrame) -> pd.DataFrame:
    return df[["open", "high", "low", "close", "volume"]].astype(float).reset_index(drop=True)


def _last_structure(bc: pd.DataFrame, n: int, lookback: int) -> tuple[int, str, int] | None:
    """最近一次已确认的 BOS/CHoCH。返回 (方向 1/-1, 类型, 确认bar距今根数)。"""
    events = []
    for kind in ("BOS", "CHOCH"):
        col = bc[kind]
        for idx in col.dropna().index:
            broken = bc["BrokenIndex"].iloc[idx]
            if pd.isna(broken):
                continue
            events.append((int(broken), int(col.iloc[idx]), kind))
    if not events:
        return None
    broken_idx, direction, kind = max(events, key=lambda e: e[0])
    age = n - 1 - broken_idx
    if age > lookback:
        return None
    return direction, kind, age


def detect_smc(df: pd.DataFrame, cfg: dict | None = None, direction: str = "both") -> SMCResult:
    """检测最后一根收盘 K 的 SMC 回踩入场。

    direction: "both" | "long_only" | "short_only"（供 BTC 门约束方向）。
    """
    from smartmoneyconcepts import smc

    c = {**DEFAULT_CFG, **(cfg or {})}
    if df is None or len(df) < MIN_BARS:
        return SMCResult()

    ohlc = _ohlc(df)
    n = len(ohlc)
    try:
        shl = smc.swing_highs_lows(ohlc, swing_length=c["swing_length"])
        bc = smc.bos_choch(ohlc, shl)
        obs = smc.ob(ohlc, shl)
        fvgs = smc.fvg(ohlc)
    except Exception:
        return SMCResult()

    structure = _last_structure(bc, n, c["structure_lookback"])
    if structure is None:
        return SMCResult()
    struct_dir, struct_kind, struct_age = structure

    if struct_dir == 1 and direction == "short_only":
        return SMCResult()
    if struct_dir == -1 and direction == "long_only":
        return SMCResult()

    last = ohlc.iloc[-1]
    close = float(last["close"])

    # 同方向、当前价格正在触及的 OB（取最近形成的）。
    # 注意 smc.ob 语义：价格一进入 OB 区就立刻标记 MitigatedIndex，
    # 因此「回踩入场」时点恰好是 MitigatedIndex == 最后一根 bar；
    # 仅接受未失效（isna）或本根刚触及（== n-1）的 OB，更早失效的丢弃。
    ob_rows = obs[
        (obs["OB"] == struct_dir)
        & (obs["MitigatedIndex"].isna() | (obs["MitigatedIndex"] == n - 1))
    ]
    hit_ob = None
    for idx in reversed(ob_rows.index.tolist()):
        top, bottom = float(ob_rows.at[idx, "Top"]), float(ob_rows.at[idx, "Bottom"])
        if struct_dir == 1 and float(last["low"]) <= top and close >= bottom:
            hit_ob = (idx, top, bottom)
            break
        if struct_dir == -1 and float(last["high"]) >= bottom and close <= top:
            hit_ob = (idx, top, bottom)
            break
    if hit_ob is None:
        return SMCResult()
    ob_idx, ob_top, ob_bottom = hit_ob

    # FVG confluence：未填补（或本根刚触及）的同向 FVG 与 OB 区间重叠
    fvg_rows = fvgs[
        (fvgs["FVG"] == struct_dir)
        & (fvgs["MitigatedIndex"].isna() | (fvgs["MitigatedIndex"] == n - 1))
    ]
    has_fvg = False
    for idx in fvg_rows.index:
        f_top, f_bottom = float(fvg_rows.at[idx, "Top"]), float(fvg_rows.at[idx, "Bottom"])
        if f_bottom <= ob_top and f_top >= ob_bottom:
            has_fvg = True
            break

    kind_score = c["choch_score"] if struct_kind == "CHOCH" else c["bos_score"]
    freshness = max(0.0, 1.0 - struct_age / max(1, c["structure_lookback"]))
    score = min(1.0, kind_score * (0.5 + 0.5 * freshness) + c["ob_score"] + (c["fvg_bonus"] if has_fvg else 0.0))

    if struct_dir == 1:
        entry = ob_top
        sl = ob_bottom * (1 - c["sl_buffer"])
        tp = entry + c["rr"] * (entry - sl)
        sig_type, dir_label = SIGNAL_TYPE_LONG, "long"
    else:
        entry = ob_bottom
        sl = ob_top * (1 + c["sl_buffer"])
        tp = entry - c["rr"] * (sl - entry)
        sig_type, dir_label = SIGNAL_TYPE_SHORT, "short"
    if tp <= 0:
        return SMCResult()

    return SMCResult(
        matched=True,
        direction=dir_label,
        signal_type=sig_type,
        score=round(score, 4),
        entry_price=round(entry, 8),
        stop_loss_price=round(sl, 8),
        take_profit_price=round(tp, 8),
        breakdown={
            "structure": struct_kind,
            "structure_age_bars": struct_age,
            "ob_index": int(ob_idx),
            "ob_top": ob_top,
            "ob_bottom": ob_bottom,
            "fvg_confluence": has_fvg,
        },
    )
