"""评分 → 仓位百分比 + 杠杆计算 + 下单数量计算。"""

import logging
import math

import ccxt

logger = logging.getLogger("trader.sizing")

DEFAULT_SCORE_LEVERAGE = {0.6: 0.4, 0.7: 0.6, 0.8: 0.8, 0.9: 1.0}


def get_position_pct(score: float, score_sizing: dict[float, float]) -> float:
    """根据评分查找仓位百分比。取 <= score 的最大阈值对应的百分比。"""
    thresholds = sorted(score_sizing.keys(), reverse=True)
    for t in thresholds:
        if score >= t:
            return score_sizing[t]
    return 0.0


def _lookup_tiered(score: float, tiers: dict[float, float]) -> float:
    """通用分档查找：取 <= score 的最大阈值对应的值。"""
    thresholds = sorted(tiers.keys(), reverse=True)
    for t in thresholds:
        if score >= t:
            return tiers[t]
    return 0.0


def calculate_leverage(
    stop_distance: float,
    score: float,
    safety_factor: float = 1.5,
    max_leverage: int = 20,
    exchange_max: int = 125,
    score_leverage: dict[float, float] | None = None,
) -> int:
    """根据止损距离和评分计算安全杠杆。

    公式: safe_max = floor(1 / (stop_distance × safety_factor))
    实际杠杆 = min(safe_max × score_pct, max_leverage, exchange_max)
    返回 0 表示不应开仓。
    """
    if stop_distance <= 0:
        return 0
    tiers = score_leverage or DEFAULT_SCORE_LEVERAGE
    safe_max = math.floor(1.0 / (stop_distance * safety_factor))
    if safe_max < 1:
        return 0
    score_pct = _lookup_tiered(score, tiers)
    if score_pct <= 0:
        return 0
    leverage = math.floor(safe_max * score_pct)
    if leverage < 1:
        return 0
    return min(leverage, max_leverage, exchange_max)


def clamp_fixed_leverage(
    stop_distance: float,
    fixed_leverage: int,
    safety_factor: float,
    exchange_max: int,
) -> int:
    """固定杠杆模式：返回应用杠杆，0 表示止损距离过大应跳过该单。

    安全闸：若 stop_distance × leverage × safety_factor ≥ 1，
    意味着价格反向触及止损前就会爆仓，返回 0 跳过。
    交易所最大杠杆低于设定值时取交易所上限。
    """
    if stop_distance <= 0:
        return 0
    lev = min(fixed_leverage, exchange_max)
    if lev < 1:
        return 0
    if stop_distance * lev * safety_factor >= 1.0:
        return 0
    return lev


def get_max_leverage(exchange: ccxt.binanceusdm, symbol: str) -> int:
    """查询交易所该合约允许的最大杠杆。"""
    try:
        exchange.load_markets()
        market = exchange.market(symbol)
        max_lev = market.get("limits", {}).get("leverage", {}).get("max")
        if max_lev:
            return int(max_lev)
        resp = exchange.fapiPrivateGetLeverageBracket({"symbol": market["id"]})
        if resp and isinstance(resp, list):
            brackets = resp[0].get("brackets", [])
            if brackets:
                return int(brackets[0].get("initialLeverage", 20))
    except Exception as e:
        logger.warning("查询 %s 最大杠杆失败: %s，使用默认 20x", symbol, e)
    return 20


def calculate_position(
    balance: float,
    price: float,
    score: float,
    leverage: int,
    score_sizing: dict[float, float],
    fixed_pct: float | None = None,
) -> float:
    """计算下单数量（以标的币为单位）。

    公式: amount = (balance * pct * leverage) / price
    fixed_pct > 0 时固定保证金占比（覆盖评分查表），否则按评分查表。
    """
    pct = fixed_pct if fixed_pct and fixed_pct > 0 else get_position_pct(score, score_sizing)
    if pct <= 0:
        return 0.0
    notional = balance * pct * leverage
    amount = notional / price
    return amount
