"""SMC 检测器 — 基于开源库 joshyattridge/smart-money-concepts。

信号逻辑（做多示例，做空对称）：
  1. 最近 structure_lookback 根内出现看多 BOS/CHoCH（结构确认，
     以 BrokenIndex 为确认时点，避免用 swing 点标注造成前视）；
  2. 存在同方向未被击穿的 Order Block（smc.ob 的 MitigatedIndex 语义
     是「OB 被击穿失效」：bullish low<Bottom / bearish high>Top，
     未击穿时为 0 而非 NaN），且本根价格从区外首次回踩进入该 OB
     区域（low ≤ OB.Top 且 close ≥ OB.Bottom，上一根尚在区外）；
  3. 未回补的同向 FVG 与 OB 重叠时加分（confluence）。

推荐点位：entry=信号 bar 收盘价（触发时价格已进入 OB 区，边沿价已被
扫过、不可执行），SL=OB 对侧外扩 sl_buffer，TP=entry ± rr × SL距离。
"""

from dataclasses import dataclass, field

import pandas as pd

DEFAULT_CFG = {
    "swing_length": 5,   # 2026-07-10 实测: 10 在 4h 上 OB 过稀, 5 候选密度翻倍
    "structure_lookback": 60,   # 结构确认距今不超过 N 根
    "rr": 2.0,                  # 盈亏比
    "sl_buffer": 0.005,         # SL 在 OB 边界外扩 0.5%
    "min_sl_dist": 0.025,       # 止损距离下限：收盘贴近 OB 止损边的薄止损信号
                                # 易被噪音扫掉（120d 回测该组平均收益 1.3~2.3%，
                                # 过滤后单笔平均 5.50%→5.88%）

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
    prev = ohlc.iloc[-2]
    close = float(last["close"])

    # 同方向、本根从区外首次回踩进入的 OB（取最近形成的）。
    # 注意 smc.ob 真实语义：MitigatedIndex 是「OB 被击穿失效」的时刻
    # （bullish: low<Bottom；bearish: high>Top），未击穿时为 0（库用
    # zeros 初始化，不是 NaN）——只接受未击穿的 OB；「刚击穿」（==n-1）
    # 恰是支撑跌破/阻力突破瞬间，绝不能当回踩信号。
    ob_rows = obs[
        (obs["OB"] == struct_dir)
        & (obs["MitigatedIndex"].fillna(0) == 0)
    ]
    hit_ob = None
    for idx in reversed(ob_rows.index.tolist()):
        top, bottom = float(ob_rows.at[idx, "Top"]), float(ob_rows.at[idx, "Bottom"])
        if struct_dir == 1:
            entered = float(last["low"]) <= top and close >= bottom
            fresh = float(prev["low"]) > top          # 上一根尚在区外
        else:
            entered = float(last["high"]) >= bottom and close <= top
            fresh = float(prev["high"]) < bottom
        if entered and fresh:
            hit_ob = (idx, top, bottom)
            break
    if hit_ob is None:
        return SMCResult()
    ob_idx, ob_top, ob_bottom = hit_ob

    # FVG confluence：未回补（==0，触及即回补语义）或本根刚触及（==n-1）
    # 的同向 FVG 与 OB 区间重叠
    fvg_rows = fvgs[
        (fvgs["FVG"] == struct_dir)
        & ((fvgs["MitigatedIndex"].fillna(0) == 0) | (fvgs["MitigatedIndex"] == n - 1))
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

    # 触发时价格已在 OB 区内，OB 边沿价已被扫过——入场只能按收盘价（市价）
    entry = close
    if struct_dir == 1:
        sl = ob_bottom * (1 - c["sl_buffer"])
        tp = entry + c["rr"] * (entry - sl)
        sig_type, dir_label = SIGNAL_TYPE_LONG, "long"
    else:
        sl = ob_top * (1 + c["sl_buffer"])
        tp = entry - c["rr"] * (sl - entry)
        sig_type, dir_label = SIGNAL_TYPE_SHORT, "short"
    if tp <= 0:
        return SMCResult()
    if abs(sl - entry) / entry < c["min_sl_dist"]:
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
