from dataclasses import dataclass

import pandas as pd

# 注意：scanner.signal 已 import 本模块（nearest_support/resistance），
# 故 calculate_atr 在 compute_levels 内延迟 import，避免循环导入。


def find_pivot_lows(df: pd.DataFrame, left: int = 5, right: int = 5) -> list[float]:
    """返回 Pivot 支撑位价格列表（升序）。
    判定：lows[i] 严格小于左 left 根和右 right 根的最小值。
    数据不足时返回空列表。
    """
    if left < 1 or right < 1:
        raise ValueError(f"left and right must be >= 1, got left={left}, right={right}")
    if len(df) < left + right + 1:
        return []
    lows = df["low"].values.astype(float)
    pivots = []
    for i in range(left, len(lows) - right):
        left_min = float(min(lows[i - left:i]))
        right_min = float(min(lows[i + 1:i + right + 1]))
        if lows[i] < left_min and lows[i] < right_min:
            pivots.append(float(lows[i]))
    return sorted(set(pivots))


def find_pivot_highs(df: pd.DataFrame, left: int = 5, right: int = 5) -> list[float]:
    """返回 Pivot 阻力位价格列表（升序）。"""
    if left < 1 or right < 1:
        raise ValueError(f"left and right must be >= 1, got left={left}, right={right}")
    if len(df) < left + right + 1:
        return []
    highs = df["high"].values.astype(float)
    pivots = []
    for i in range(left, len(highs) - right):
        left_max = float(max(highs[i - left:i]))
        right_max = float(max(highs[i + 1:i + right + 1]))
        if highs[i] > left_max and highs[i] > right_max:
            pivots.append(float(highs[i]))
    return sorted(set(pivots))


def nearest_support(
    df: pd.DataFrame, price: float, max_dist: float | None = None
) -> float | None:
    """返回低于 price 的最近支撑位。
    max_dist：(price - level) / price 的上限，None 表示不过滤。
    """
    levels = find_pivot_lows(df)
    candidates = [lvl for lvl in levels if lvl < price]
    if max_dist is not None:
        candidates = [lvl for lvl in candidates if (price - lvl) / price <= max_dist]
    return max(candidates) if candidates else None


def nearest_resistance(
    df: pd.DataFrame, price: float, max_dist: float | None = None
) -> float | None:
    """返回高于 price 的最近阻力位。
    max_dist：(level - price) / price 的上限，None 表示不过滤。
    """
    levels = find_pivot_highs(df)
    candidates = [lvl for lvl in levels if lvl > price]
    if max_dist is not None:
        candidates = [lvl for lvl in candidates if (lvl - price) / price <= max_dist]
    return min(candidates) if candidates else None


# ── 聚合层：把 pivot 点位 + 均线 + 指标汇总成一份可读的点位快照 ──────────

# 聚合点位时把相距小于此百分比的价位合并为同一支撑/阻力区。
_LEVEL_CLUSTER_TOL_PCT = 1.5
# 候选 S/R 与现价的最小间距（过滤贴着现价的噪音）。
_MIN_GAP_PCT = 0.003


@dataclass(frozen=True)
class LevelsResult:
    """单个交易对的关键点位快照（日线 + 4h）。"""

    symbol: str
    last_price: float
    ema20_d: float
    ema50_d: float
    rsi_d: float
    atr_d: float
    atr_pct: float                 # ATR / 现价 * 100，衡量波动率
    ema20_4h: float
    rsi_4h: float
    trend: str                     # 多头排列 / 空头排列 / 震荡
    resistances: tuple[float, ...]  # 现价之上，由近及远
    supports: tuple[float, ...]     # 现价之下，由近及远
    swing_high_30d: float
    swing_low_30d: float


def _ema(series: pd.Series, n: int) -> pd.Series:
    return series.ewm(span=n, adjust=False).mean()


def _rsi(series: pd.Series, n: int = 14) -> pd.Series:
    delta = series.diff()
    up = delta.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    down = (-delta.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    rs = up / down.replace(0, float("nan"))
    return (100 - 100 / (1 + rs)).fillna(50.0)


def _cluster_levels(values: list[float], tol_pct: float) -> list[float]:
    """把相距 < tol_pct% 的价位合并为均值，返回升序去噪后的点位列表。"""
    vals = sorted(float(v) for v in values)
    if not vals:
        return []
    clusters: list[list[float]] = [[vals[0]]]
    for v in vals[1:]:
        cur_mean = sum(clusters[-1]) / len(clusters[-1])
        if cur_mean and abs(v - cur_mean) / cur_mean * 100 <= tol_pct:
            clusters[-1].append(v)
        else:
            clusters.append([v])
    return [sum(c) / len(c) for c in clusters]


def compute_levels(
    symbol: str,
    daily: pd.DataFrame,
    h4: pd.DataFrame,
    last_price: float,
    pivot_left: int = 3,
    pivot_right: int = 3,
    max_levels: int = 5,
) -> LevelsResult:
    """聚合日线/4h K 线为关键点位快照。纯函数，不发网络请求。"""
    from scanner.signal import calculate_atr  # 延迟导入，避免与 signal 循环

    closes_d = daily["close"]
    ema20_d = float(_ema(closes_d, 20).iloc[-1])
    ema50_d = float(_ema(closes_d, 50).iloc[-1])
    rsi_d = float(_rsi(closes_d).iloc[-1])
    atr_d = calculate_atr(daily)
    atr_pct = atr_d / last_price * 100 if last_price else 0.0

    ema20_4h = float(_ema(h4["close"], 20).iloc[-1])
    rsi_4h = float(_rsi(h4["close"]).iloc[-1])

    if last_price > ema20_d > ema50_d:
        trend = "多头排列"
    elif last_price < ema20_d < ema50_d:
        trend = "空头排列"
    else:
        trend = "震荡"

    # 候选：pivot 高低点 + 三条均线，再按现价上下分流。
    ma_levels = [ema20_d, ema50_d, ema20_4h]
    piv_high = find_pivot_highs(daily, pivot_left, pivot_right)
    piv_low = find_pivot_lows(daily, pivot_left, pivot_right)

    res_floor = last_price * (1 + _MIN_GAP_PCT)
    sup_ceil = last_price * (1 - _MIN_GAP_PCT)
    res_cands = [p for p in piv_high + ma_levels if p > res_floor]
    sup_cands = [p for p in piv_low + ma_levels if p < sup_ceil]

    resistances = _cluster_levels(res_cands, _LEVEL_CLUSTER_TOL_PCT)[:max_levels]
    supports = sorted(_cluster_levels(sup_cands, _LEVEL_CLUSTER_TOL_PCT), reverse=True)[:max_levels]

    recent = daily.tail(30)
    swing_high = float(recent["high"].max())
    swing_low = float(recent["low"].min())

    return LevelsResult(
        symbol=symbol,
        last_price=last_price,
        ema20_d=ema20_d,
        ema50_d=ema50_d,
        rsi_d=rsi_d,
        atr_d=atr_d,
        atr_pct=atr_pct,
        ema20_4h=ema20_4h,
        rsi_4h=rsi_4h,
        trend=trend,
        resistances=tuple(resistances),
        supports=tuple(supports),
        swing_high_30d=swing_high,
        swing_low_30d=swing_low,
    )


def fetch_levels(symbol: str, daily_limit: int = 60, h4_limit: int = 120) -> LevelsResult | None:
    """拉取日线/4h K 线并计算关键点位。symbol 形如 'OPN/USDT'。失败返回 None。

    依赖 scanner.kline 的 ccxt 单例（已在 load_config 注入代理）。
    """
    from scanner.kline import fetch_ohlcv_df

    daily = fetch_ohlcv_df(symbol, "1d", daily_limit)
    h4 = fetch_ohlcv_df(symbol, "4h", h4_limit)
    if daily is None or h4 is None or len(daily) < 20 or len(h4) < 20:
        return None
    last_price = float(daily["close"].iloc[-1])
    return compute_levels(symbol, daily, h4, last_price)
