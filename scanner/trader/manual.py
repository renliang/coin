"""手动下单纯函数层：请求数据类、校验、张数、TradeSignal 构造、预览文本。

不发网络请求、不碰数据库——全部可单元测试。真实下单见 executor.execute_trade。
"""

import math
from dataclasses import dataclass

from scanner.signal import TradeSignal

# 与 config.trading.safety_factor 一致：止损必须在爆仓线之前留 1.5 倍缓冲。
SAFETY_FACTOR = 1.5


@dataclass(frozen=True)
class ManualOrderRequest:
    symbol: str          # "OPN/USDT"
    side: str            # "long" | "short"
    entry: float
    stop_loss: float
    take_profit: float
    margin_usdt: float
    leverage: int


def compute_amount(margin_usdt: float, leverage: int, entry: float) -> float:
    """张数 = 保证金 * 杠杆 / 入场价。"""
    return margin_usdt * leverage / entry


def validate(
    req: ManualOrderRequest,
    max_leverage: int,
    exchange_max_leverage: int,
    available_usdt: float,
) -> list[str]:
    """返回错误信息列表，空列表表示通过。"""
    errs: list[str] = []

    # 正数校验
    for name, val in (("入场", req.entry), ("止损", req.stop_loss),
                      ("止盈", req.take_profit), ("保证金", req.margin_usdt)):
        if val <= 0:
            errs.append(f"{name}价/值必须为正，得到 {val}")
    if req.leverage < 1:
        errs.append(f"杠杆必须 >= 1，得到 {req.leverage}")
    if errs:
        return errs  # 基础值非法时后续计算无意义

    # 方向一致性
    if req.side == "long":
        if not (req.stop_loss < req.entry < req.take_profit):
            errs.append("做多方向错误：要求 止损 < 入场 < 止盈")
    elif req.side == "short":
        if not (req.take_profit < req.entry < req.stop_loss):
            errs.append("做空方向错误：要求 止盈 < 入场 < 止损")
    else:
        errs.append(f"side 必须是 long/short，得到 {req.side}")

    # 爆仓保护：止损距离 * 杠杆 不能接近 1
    stop_dist = abs(req.entry - req.stop_loss) / req.entry
    if stop_dist > 0:
        max_safe = math.floor(1.0 / (stop_dist * SAFETY_FACTOR))
        if req.leverage > max_safe:
            errs.append(f"杠杆 {req.leverage}x 过高有爆仓风险（止损距离 {stop_dist:.1%}），"
                        f"最大安全杠杆 {max_safe}x")

    # 余额
    if req.margin_usdt > available_usdt:
        errs.append(f"保证金 {req.margin_usdt} 超过可用余额 {available_usdt:.2f} USDT")

    # 杠杆上限
    cap = min(max_leverage, exchange_max_leverage)
    if req.leverage > cap:
        errs.append(f"超过杠杆上限：{req.leverage}x > {cap}x（config {max_leverage}x / 交易所 {exchange_max_leverage}x）")

    return errs


def build_signal(req: ManualOrderRequest) -> TradeSignal:
    """把手动请求转成 TradeSignal。方向不靠 signal_type，而由调用方显式传 is_short。"""
    return TradeSignal(
        symbol=req.symbol,
        price=req.entry,
        score=0.0,
        drop_pct=0.0,
        volume_ratio=0.0,
        window_days=0,
        entry_price=req.entry,
        stop_loss_price=req.stop_loss,
        take_profit_price=req.take_profit,
        hold_days=0,
        signal_type="manual",
        mode="manual",
    )


def format_preview(req: ManualOrderRequest, amount: float) -> str:
    """生成下单前的人类可读预览文本。"""
    side_cn = "做多" if req.side == "long" else "做空"
    sl_pct = (req.stop_loss / req.entry - 1) * 100
    tp_pct = (req.take_profit / req.entry - 1) * 100
    notional = amount * req.entry
    worst = amount * abs(req.entry - req.stop_loss)
    best = amount * abs(req.take_profit - req.entry)
    rr = best / worst if worst > 0 else 0.0
    return (
        "⚠️ 实盘下单确认 ──────────────────\n"
        f"  {req.symbol}   {side_cn}   限价委托\n"
        f"  入场 {req.entry:g}   止损 {req.stop_loss:g}({sl_pct:+.1f}%)   "
        f"止盈 {req.take_profit:g}({tp_pct:+.1f}%)\n"
        f"  保证金 {req.margin_usdt:g} USDT   杠杆 {req.leverage}x   "
        f"张数 {amount:g}   名义 {notional:.1f} USDT\n"
        f"  最坏亏损 ≈ -{worst:.1f} USDT   最好盈利 ≈ +{best:.1f} USDT   盈亏比 1:{rr:.1f}\n"
        "─────────────────────────────────"
    )
