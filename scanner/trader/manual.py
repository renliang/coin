"""手动下单纯函数层：请求数据类、校验、张数、TradeSignal 构造、预览文本。

不发网络请求、不碰数据库——全部可单元测试。真实下单见 executor.execute_trade。
"""

from dataclasses import dataclass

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
