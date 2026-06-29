import pandas as pd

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
