"""跟踪止盈出场模拟 — 回测与实盘共用的纯函数。

核心思想:记录入场后的极值(做多取最高价 peak、做空取最低价 trough),
当价格从极值回撤 trailing_pct 时离场,让利润奔跑。同时挂固定止损兜底,
并设置 max_hold_days 时间止损。

设计要点:有效离场线 = max(止损线, 跟踪线)(做多)。
  - 早期 peak≈entry 时,跟踪线 peak*(1-trailing) 低于止损线,止损主导;
  - 盈利后 peak 抬高,跟踪线超过止损线,自动切换为跟踪止盈并随峰值上移。
这条 max 线天然实现了「先盈利、后启用跟踪」,无需额外激活参数。
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class ExitResult:
    exit_price: float
    exit_day: int       # 入场后第几天出场(0-based);no_data 时为 -1
    exit_reason: str    # "trailing" | "stop_loss" | "time" | "no_data"
    peak_price: float   # 做多=区间最高价, 做空=区间最低价(极值)
    return_pct: float   # 已计入方向, 做多/做空均为正收益表示盈利


def simulate_trailing_exit(
    highs: list[float],
    lows: list[float],
    closes: list[float],
    entry_price: float,
    trailing_pct: float = 0.15,
    stop_loss_pct: float = 0.10,
    max_hold_days: int = 30,
    is_short: bool = False,
) -> ExitResult:
    """逐日模拟跟踪止盈出场。

    Args:
        highs/lows/closes: 入场次日起的逐日 OHLC 序列(不含入场当根)。
        entry_price: 入场价。
        trailing_pct: 从极值回撤多少触发跟踪止盈(如 0.15 = 15%)。
        stop_loss_pct: 从入场价的固定止损幅度。
        max_hold_days: 最长持有天数,到期按收盘价离场。
        is_short: True 为做空(顶背离),离场逻辑对称取反。

    Returns:
        ExitResult。无后续数据时 reason="no_data", 收益 0。
    """
    n = min(len(highs), len(lows), len(closes), max_hold_days)
    if n == 0:
        return ExitResult(entry_price, -1, "no_data", entry_price, 0.0)

    if not is_short:
        peak = entry_price
        for d in range(n):
            peak = max(peak, highs[d])
            sl_price = entry_price * (1 - stop_loss_pct)
            trail_price = peak * (1 - trailing_pct)
            stop = max(sl_price, trail_price)
            if lows[d] <= stop:
                reason = "trailing" if trail_price >= sl_price else "stop_loss"
                return ExitResult(stop, d, reason, peak, (stop - entry_price) / entry_price)
        exit_price = closes[n - 1]
        return ExitResult(exit_price, n - 1, "time", peak, (exit_price - entry_price) / entry_price)

    # 做空:极值为最低价 trough,反弹突破 trough*(1+trailing) 离场
    trough = entry_price
    for d in range(n):
        trough = min(trough, lows[d])
        sl_price = entry_price * (1 + stop_loss_pct)
        trail_price = trough * (1 + trailing_pct)
        stop = min(sl_price, trail_price)
        if highs[d] >= stop:
            reason = "trailing" if trail_price <= sl_price else "stop_loss"
            return ExitResult(stop, d, reason, trough, (entry_price - stop) / entry_price)
    exit_price = closes[n - 1]
    return ExitResult(exit_price, n - 1, "time", trough, (entry_price - exit_price) / entry_price)
