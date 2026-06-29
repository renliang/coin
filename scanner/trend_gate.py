import pandas as pd
from dataclasses import dataclass

# 周期标签 → pandas resample 规则；"4h" 为主周期（恒等，不重采样）
TF_RULES: dict[str, str | None] = {"4h": None, "8h": "8h", "12h": "12h", "1d": "1D"}


def resample_4h(df_4h: pd.DataFrame, rule: str) -> pd.DataFrame:
    """4h OHLCV → 更高周期（8h/12h/1d）。

    OHLCV 聚合：open=first, high=max, low=min, close=last, volume=sum。
    默认 origin="start_day" 把桶锚定到当天 00:00 UTC，正是 Binance
    日/8h/12h K 线边界（8h:00/08/16, 12h:00/12, 1d:00）。
    全空的桶（无成交）被丢弃。
    """
    s = df_4h.set_index("timestamp").sort_index()
    agg = s.resample(rule, label="left", closed="left").agg(
        open=("open", "first"),
        high=("high", "max"),
        low=("low", "min"),
        close=("close", "last"),
        volume=("volume", "sum"),
    )
    return agg.dropna(subset=["close"]).reset_index()


def _alignment_decision(aboves: list[bool | None], min_align: int) -> tuple[str, int]:
    """根据各周期「收盘在 EMA 上/下/数据不足(None)」投票得出放行方向。

    - 上方票数 n_above >= min_align 且严格多于下方 → "long"
    - 下方票数 n_below >= min_align 且严格多于上方 → "short"
    - 否则 "none"。None 既不计上也不计下（数据不足视为未对齐）。
    """
    n_above = sum(1 for a in aboves if a is True)
    n_below = sum(1 for a in aboves if a is False)
    if n_above >= min_align and n_above > n_below:
        return "long", n_above
    if n_below >= min_align and n_below > n_above:
        return "short", n_below
    return "none", max(n_above, n_below)


@dataclass(frozen=True)
class GateResult:
    allow: str          # "long" | "short" | "none"
    aligned_count: int  # 放行方向（或较多方向）的周期票数
    detail: dict        # {tf: {"close": x, "ema": y, "above": bool|None}}


def _tf_frame(df_4h: pd.DataFrame, tf: str) -> pd.DataFrame | None:
    """取某周期的 OHLCV：主周期 4h 恒等返回，其余重采样。"""
    rule = TF_RULES.get(tf, tf)
    if rule is None:
        return df_4h
    return resample_4h(df_4h, rule)


def _ema_last(closes: pd.Series, period: int) -> float:
    """计算收盘价的 EMA，返回最后一个值。"""
    return float(closes.ewm(span=period, adjust=False).mean().iloc[-1])


def ema_alignment(df_4h: pd.DataFrame, cfg: dict) -> GateResult:
    """逐币多周期 EMA 方向门。

    对 timeframes（默认 4h/8h/12h/1d）各算 EMA(ema_period，默认 25)，
    比较该周期最后一根已收盘 close vs 其 EMA：
      全部在上且票数 >= min_align → "long"；全部在下 → "short"；否则 "none"。
    某周期重采样后根数 < ema_period 视为数据不足（above=None）。
    """
    timeframes = list(cfg.get("timeframes", ["4h", "8h", "12h", "1d"]))
    period = int(cfg.get("ema_period", 25))
    min_align = int(cfg.get("min_align", len(timeframes)))

    aboves: list[bool | None] = []
    detail: dict = {}
    for tf in timeframes:
        frame = _tf_frame(df_4h, tf)
        if frame is None or len(frame) < period:
            aboves.append(None)
            detail[tf] = {"above": None, "reason": "insufficient"}
            continue
        close = float(frame["close"].iloc[-1])
        ema = _ema_last(frame["close"], period)
        above = close > ema
        aboves.append(above)
        detail[tf] = {"close": round(close, 6), "ema": round(ema, 6), "above": above}

    allow, count = _alignment_decision(aboves, min_align)
    return GateResult(allow=allow, aligned_count=count, detail=detail)
