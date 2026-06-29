from dataclasses import dataclass, field
from typing import Callable

import numpy as np
import pandas as pd
from tabulate import tabulate

from scanner.confirmation import confirm_signal
from scanner.detector import detect_pattern
from scanner.scorer import score_result


RETURN_PERIODS = [1, 2, 3, 5, 7, 14, 30]

# 模式标识
MODE_ACCUMULATION = "accumulation"
MODE_DIVERGENCE = "divergence"
MODE_FIB = "fib"
MODE_REBOUND = "rebound"

VALID_MODES = (MODE_ACCUMULATION, MODE_DIVERGENCE, MODE_FIB, MODE_REBOUND)


@dataclass
class BacktestHit:
    symbol: str
    detect_date: str
    window_days: int
    drop_pct: float
    volume_ratio: float
    score: float
    returns: dict[str, float | None] = field(default_factory=dict)
    r_squared: float = 0.0
    max_daily_pct: float = 0.0
    mode: str = MODE_ACCUMULATION
    extras: dict = field(default_factory=dict)


# ─── 通用滑动窗口工具 ────────────────────────────────────────────────────

def _compute_returns(closes: np.ndarray, base_idx: int, n: int) -> dict[str, float | None]:
    base_price = closes[base_idx]
    returns: dict[str, float | None] = {}
    for period in RETURN_PERIODS:
        future_idx = base_idx + period
        if future_idx < n:
            returns[f"{period}d"] = (closes[future_idx] - base_price) / base_price
        else:
            returns[f"{period}d"] = None
    return returns


def _sliding_backtest(
    klines: dict[str, pd.DataFrame],
    detect_fn: Callable[[pd.DataFrame], tuple[bool, float, int, dict] | None],
    dedup_gap: int,
    min_history: int,
    mode_label: str,
) -> list[BacktestHit]:
    """通用滑动窗口回测。

    detect_fn(slice_df) 返回:
      None 或 (matched, score, window_days, extras_dict)。
      只有 matched=True 时才会被记录;extras_dict 用于装载模式专属字段。
    """
    all_hits: list[BacktestHit] = []
    for symbol, df in klines.items():
        n = len(df)
        if n < min_history + 1:
            continue
        closes = df["close"].values.astype(float)
        dates = df["timestamp"].values
        last_hit_idx = -dedup_gap

        for i in range(min_history, n + 1):
            if i - last_hit_idx < dedup_gap:
                continue
            slice_df = df.iloc[:i]
            res = detect_fn(slice_df)
            if not res:
                continue
            matched, score, window_days, extras = res
            if not matched:
                continue
            last_hit_idx = i
            returns = _compute_returns(closes, i - 1, n)
            detect_date = str(pd.Timestamp(dates[i - 1]).date())
            all_hits.append(BacktestHit(
                symbol=symbol,
                detect_date=detect_date,
                window_days=window_days,
                drop_pct=float(extras.pop("drop_pct", 0.0)),
                volume_ratio=float(extras.pop("volume_ratio", 0.0)),
                score=float(score),
                returns=returns,
                r_squared=float(extras.pop("r_squared", 0.0)),
                max_daily_pct=float(extras.pop("max_daily_pct", 0.0)),
                mode=mode_label,
                extras=extras,
            ))
    return all_hits


# ─── 模式 1: accumulation ───────────────────────────────────────────────

def _run_accumulation_backtest(
    klines: dict[str, pd.DataFrame],
    config: dict,
    confirmation: bool = False,
    confirmation_min_pass: int = 3,
) -> list[BacktestHit]:
    """底部蓄力形态回测。

    可选 BTC 大盘过滤: 若 config.btc_filter=True, 信号当日要求
    BTC close > EMA(btc_ema)。仅对 score >= btc_filter_min_score 的高分启用。
    依据 365d 数据: accumulation 顺势形态, 牛市 3d 胜率 +8.4% / 中位 +3.99%。
    """
    window_min = config.get("window_min_days", 7)
    window_max = config.get("window_max_days", 14)
    vol_ratio = config.get("volume_ratio", 0.5)
    drop_min = config.get("drop_min", 0.05)
    drop_max = config.get("drop_max", 0.15)
    max_daily = config.get("max_daily_change", 0.05)

    btc_filter = bool(config.get("btc_filter", False))
    btc_ema_period = int(config.get("btc_ema", 50))
    btc_filter_min_score = float(config.get("btc_filter_min_score", 0.65))
    btc_bullish_by_date: dict[str, bool] = {}
    if btc_filter:
        btc_bullish_by_date = _build_btc_bullish_map(klines, btc_ema_period)
        if not btc_bullish_by_date:
            print(f"[accumulation-bt] btc_filter 开启但无 BTC 数据 (或不足 {btc_ema_period} 天), 退化为不过滤")
            btc_filter = False

    all_hits: list[BacktestHit] = []
    for symbol, df in klines.items():
        closes = df["close"].values.astype(float)
        dates = df["timestamp"].values
        n = len(df)
        last_hit_idx = -window_max

        for i in range(window_max, n + 1):
            if i - last_hit_idx < window_max:
                continue
            slice_df = df.iloc[:i]
            result = detect_pattern(
                slice_df,
                window_min_days=window_min,
                window_max_days=window_max,
                volume_ratio=vol_ratio,
                drop_min=drop_min,
                drop_max=drop_max,
                max_daily_change=max_daily,
            )
            if not result.matched:
                continue
            last_hit_idx = i
            score = score_result(
                result, drop_min=drop_min, drop_max=drop_max, max_daily_change=max_daily,
            )
            if confirmation:
                conf = confirm_signal(slice_df, "long", confirmation_min_pass)
                if not conf.passed:
                    last_hit_idx = -window_max
                    continue
                score = score + conf.bonus
            detect_date = str(pd.Timestamp(dates[i - 1]).date())
            # 分级 BTC 过滤: 仅 score >= 阈值的高分要求 BTC 牛市
            if btc_filter and score >= btc_filter_min_score:
                if not btc_bullish_by_date.get(detect_date, False):
                    last_hit_idx = -window_max
                    continue
            returns = _compute_returns(closes, i - 1, n)
            all_hits.append(BacktestHit(
                symbol=symbol,
                detect_date=detect_date,
                window_days=result.window_days,
                drop_pct=result.drop_pct,
                volume_ratio=result.volume_ratio,
                score=score,
                returns=returns,
                r_squared=result.r_squared,
                max_daily_pct=result.max_daily_pct,
                mode=MODE_ACCUMULATION,
            ))
    return all_hits


# ─── 模式 2: divergence ─────────────────────────────────────────────────

def _build_btc_bullish_map(
    klines: dict[str, pd.DataFrame],
    ema_period: int,
) -> dict[str, bool]:
    """预计算 BTC 每日是否高于 EMA, 返回 {date_str: bool}。

    若 klines 中无 BTC 或数据不足,返回空 dict (调用方应回退为不过滤)。
    """
    btc_df = None
    for sym in ("BTC/USDT", "BTCUSDT"):
        if sym in klines:
            btc_df = klines[sym]
            break
    if btc_df is None or len(btc_df) < ema_period:
        return {}

    closes = btc_df["close"].astype(float)
    dates = btc_df["timestamp"].values
    ema = closes.ewm(span=ema_period, adjust=False).mean()

    by_date: dict[str, bool] = {}
    for i in range(len(btc_df)):
        # 前 ema_period 根 EMA 不稳定,保守不放行
        if i + 1 < ema_period:
            continue
        d = str(pd.Timestamp(dates[i]).date())
        by_date[d] = float(closes.iloc[i]) > float(ema.iloc[i])
    return by_date


def _run_divergence_backtest(
    klines: dict[str, pd.DataFrame], config: dict,
) -> list[BacktestHit]:
    """MACD 底背离回测(只记录看多信号 bullish)。

    可选 BTC 大盘过滤: 若 config.divergence.btc_filter=True,信号当日要求
    BTC close > EMA(btc_ema)。EMA 周期默认 50 (兼容 90 天 scan 窗口)。
    btc_filter_min_score 控制分级: 仅对 score >= 阈值的信号要求 BTC 牛市。
    """
    from scanner.divergence import detect_divergence

    div_cfg = config.get("divergence", {}) if isinstance(config.get("divergence"), dict) else {}
    pivot_len = div_cfg.get("pivot_len", 7)
    min_distance = div_cfg.get("min_distance", 15)
    max_distance = div_cfg.get("max_distance", 60)
    min_price_diff = div_cfg.get("min_price_diff", 0.05)
    btc_filter = bool(div_cfg.get("btc_filter", False))
    btc_ema = int(div_cfg.get("btc_ema", 50))
    btc_filter_min_score = float(div_cfg.get("btc_filter_min_score", 0.75))

    btc_bullish_by_date: dict[str, bool] = {}
    if btc_filter:
        btc_bullish_by_date = _build_btc_bullish_map(klines, btc_ema)
        if not btc_bullish_by_date:
            print(f"[divergence-bt] btc_filter 开启但无 BTC 数据 (或不足 {btc_ema} 天), 退化为不过滤")
            btc_filter = False

    def detect(slice_df: pd.DataFrame):
        result = detect_divergence(
            slice_df,
            pivot_len=pivot_len,
            min_distance=min_distance,
            max_distance=max_distance,
            min_price_diff=min_price_diff,
        )
        if result.divergence_type != "bullish":
            return None
        if btc_filter and result.score >= btc_filter_min_score:
            d = str(pd.Timestamp(slice_df["timestamp"].iloc[-1]).date())
            if not btc_bullish_by_date.get(d, False):
                return None
        return True, result.score, int(result.pivot_distance), {
            "divergence_type": result.divergence_type,
        }

    # 去重间隔取 max_distance,避免相邻 pivot 触发重复信号
    return _sliding_backtest(
        klines,
        detect_fn=detect,
        dedup_gap=max_distance,
        min_history=40,
        mode_label=MODE_DIVERGENCE,
    )


def _run_fib_backtest(klines: dict[str, pd.DataFrame], config: dict) -> list[BacktestHit]:
    """斐波模式滑动窗口回测（多周期 EMA 方向门逐窗套用，多空皆可）。"""
    from scanner.fib_detector import detect_fib_setup

    fib_cfg = config.get("fib", {}) if isinstance(config.get("fib"), dict) else {}
    direction = fib_cfg.get("direction", "both")
    gate_cfg = fib_cfg.get("trend_gate", {}) if isinstance(fib_cfg.get("trend_gate"), dict) else {}
    gate_enabled = gate_cfg.get("enabled", True)

    # 趋势门：每币只重采样一次，预计算逐 4h 桶放行方向，逐窗 O(1) 读取（等价逐窗门）
    if gate_enabled:
        from scanner.trend_gate import precompute_gate_allow
        klines = {s: df.assign(_gate_allow=precompute_gate_allow(df, gate_cfg))
                  for s, df in klines.items()}

    def detect(slice_df: pd.DataFrame):
        if gate_enabled:
            allow = slice_df["_gate_allow"].iloc[-1]
            if allow == "none":
                return None
            det_dir = "long_only" if allow == "long" else "short_only"
        else:
            det_dir = direction
        setup = detect_fib_setup(slice_df, direction=det_dir, cfg=fib_cfg)
        if not setup.matched:
            return None
        comps = {c["name"]: c["score"] for c in setup.breakdown.get("components", [])}
        return True, setup.score, 0, {
            "signal_type": setup.signal_type,
            "pattern": setup.pattern,
            "fib_ratio": setup.fib_ratio,
            "pa_strength": float(comps.get("价格行为", 0.0)),
            "structure_aligned": bool(setup.structure_aligned),
            "volume_ratio": float(setup.volume_ratio),
        }

    return _sliding_backtest(
        klines,
        detect_fn=detect,
        dedup_gap=10,
        min_history=40,
        mode_label=MODE_FIB,
    )


# ─── 顶层入口 ────────────────────────────────────────────────────────────

def run_backtest(
    klines: dict[str, pd.DataFrame],
    config: dict,
    confirmation: bool = False,
    confirmation_min_pass: int = 3,
    mode: str = MODE_ACCUMULATION,
) -> list[BacktestHit]:
    """对所有币种做滑动窗口回扫,返回命中列表。

    Args:
        mode: 检测模式,见 VALID_MODES。默认 accumulation 以保持向后兼容。
    """
    if mode == MODE_ACCUMULATION:
        return _run_accumulation_backtest(klines, config, confirmation, confirmation_min_pass)
    if mode == MODE_DIVERGENCE:
        return _run_divergence_backtest(klines, config)
    if mode == MODE_FIB:
        return _run_fib_backtest(klines, config)
    if mode == MODE_REBOUND:
        return _run_rebound_backtest(klines, config)
    raise ValueError(f"unknown backtest mode: {mode}; valid={VALID_MODES}")


# ─── 统计与格式化(沿用旧实现) ───────────────────────────────────────────

def _calc_period_stats(hits: list[BacktestHit], period: str) -> dict:
    """计算单个周期的统计指标。"""
    values = [h.returns[period] for h in hits if h.returns.get(period) is not None]
    if not values:
        return {"count": 0, "win_rate": 0.0, "mean": 0.0, "median": 0.0, "max": 0.0, "min": 0.0}
    arr = np.array(values)
    return {
        "count": len(arr),
        "win_rate": float(np.mean(arr > 0)),
        "mean": float(np.mean(arr)),
        "median": float(np.median(arr)),
        "max": float(np.max(arr)),
        "min": float(np.min(arr)),
    }


def compute_stats(hits: list[BacktestHit]) -> dict:
    """计算整体统计和分档统计。"""
    periods = [f"{p}d" for p in RETURN_PERIODS]

    overall = {}
    for period in periods:
        overall[period] = _calc_period_stats(hits, period)

    tiers = {
        "high": [h for h in hits if h.score >= 0.6],
        "mid": [h for h in hits if 0.4 <= h.score < 0.6],
        "low": [h for h in hits if h.score < 0.4],
    }
    by_tier = {}
    for tier_name, tier_hits in tiers.items():
        by_tier[tier_name] = {}
        for period in periods:
            by_tier[tier_name][period] = _calc_period_stats(tier_hits, period)

    return {
        "total_hits": len(hits),
        "overall": overall,
        "by_tier": by_tier,
    }


def split_hits_by_median_date(hits: list[BacktestHit]) -> tuple[list[BacktestHit], list[BacktestHit]]:
    """按检测日期中位数将命中分为前半段与后半段(用于简易样本外/分段对比)。

    日期少于 2 条时,后半段为空列表。
    """
    if len(hits) < 2:
        return hits, []
    dated = sorted(hits, key=lambda h: h.detect_date)
    mid = len(dated) // 2
    return dated[:mid], dated[mid:]


def compute_tier_period_stat(hits: list[BacktestHit], tier_min_score: float, period: str) -> dict:
    """计算 score >= tier_min_score 的子集在某个持有周期上的统计(与 signal 门槛对齐)。"""
    sub = [h for h in hits if h.score >= tier_min_score]
    return _calc_period_stats(sub, period)


def compute_signal_verification_splits(
    hits: list[BacktestHit],
    min_score: float = 0.6,
    period: str = "3d",
) -> dict:
    """分段对比「高分档」在指定周期上的胜率/均值,便于核对样本外表现。

    返回 early/late/full 三组统计,对应 median 前/后/全部。
    """
    early, late = split_hits_by_median_date(hits)
    return {
        "period": period,
        "min_score": min_score,
        "full": compute_tier_period_stat(hits, min_score, period),
        "early_window": compute_tier_period_stat(early, min_score, period),
        "late_window": compute_tier_period_stat(late, min_score, period),
        "early_hits": len(early),
        "late_hits": len(late),
    }


def format_signal_verification(sv: dict) -> str:
    """格式化分段 signal 验证结果。"""
    lines = [
        f"=== Signal 分段验证 (score≥{sv['min_score']}, {sv['period']}) ===",
        f"前半段命中数: {sv['early_hits']}, 后半段命中数: {sv['late_hits']}",
        "",
    ]
    for label, key in [("全部", "full"), ("前半段(较早)", "early_window"), ("后半段(较晚/近似样本外)", "late_window")]:
        s = sv[key]
        lines.append(
            f"{label}: count={s['count']}, win_rate={s['win_rate']:.1%}, "
            f"mean={s['mean']:.2%}, median={s['median']:.2%}",
        )
    lines.append("")
    lines.append("说明: 后半段统计在命中数较多时可作简易样本外参考；若后半段明显弱于前半段,需警惕过拟合。")
    return "\n".join(lines)


def format_stats(stats: dict) -> str:
    """格式化统计结果为终端表格字符串。"""
    lines = []
    lines.append(f"总命中次数: {stats['total_hits']}")
    lines.append("")

    lines.append("=== 整体统计 ===")
    lines.append("")
    table = []
    for period in [f"{p}d" for p in RETURN_PERIODS]:
        s = stats["overall"][period]
        table.append([
            period,
            s["count"],
            f"{s['win_rate']:.1%}",
            f"{s['mean']:.2%}",
            f"{s['median']:.2%}",
            f"{s['max']:.2%}",
            f"{s['min']:.2%}",
        ])
    headers = ["周期", "样本数", "胜率", "平均收益", "中位数", "最大收益", "最大亏损"]
    lines.append(tabulate(table, headers=headers, tablefmt="simple"))
    lines.append("")

    tier_names = {"high": "高分(≥0.6)", "mid": "中分(0.4-0.6)", "low": "低分(<0.4)"}
    for tier_key, tier_label in tier_names.items():
        lines.append(f"=== {tier_label} ===")
        lines.append("")
        table = []
        for period in [f"{p}d" for p in RETURN_PERIODS]:
            s = stats["by_tier"][tier_key][period]
            table.append([
                period,
                s["count"],
                f"{s['win_rate']:.1%}",
                f"{s['mean']:.2%}",
                f"{s['median']:.2%}",
                f"{s['max']:.2%}",
                f"{s['min']:.2%}",
            ])
        lines.append(tabulate(table, headers=headers, tablefmt="simple"))
        lines.append("")

    return "\n".join(lines)


def _run_rebound_backtest(klines: dict, config: dict) -> list:
    """占位：Task R6 实现完整滑窗逻辑。"""
    return []
