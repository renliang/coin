"""永续合约持仓结构分析 — 用币安公开"大户多空比"还原聪明钱方向。

币安网页版"聪明钱"只覆盖部分主流合约（OPN 等不在内），但其背后数据
就是币安公开的 futures/data/* 接口。本模块对任意 USDT 永续都能拉取：

- 大户持仓量多空比 (topLongShortPositionRatio)  ← 核心方向信号
- 大户账户多空比     (topLongShortAccountRatio)
- 全市场账户多空比   (globalLongShortAccountRatio)
- 主动买卖量比       (takerlongshortRatio)
- 持仓量趋势         (openInterestHist)
- 资金费率 / 24h 涨跌

并把"多空比 + 持仓量(OI)变化 + 价格变化"组合成一句可读的持仓结构判定
（多头进场 / 空头回补反弹 / 空头加仓 / 多头止损离场）。

原始数据获取走 scanner.kline 的 ccxt 单例（自动复用代理 / 限速）；
本模块的 analyze_positioning 是纯函数，便于测试。
"""

from dataclasses import dataclass

# 大户持仓多空比方向阈值：> 1.3 偏多，< 1/1.3 偏空，中间中性。
# 阈值留出缓冲区，避免在 1.0 附近噪音里反复翻转。
LONG_RATIO_THRESHOLD = 1.3
SHORT_RATIO_THRESHOLD = 1.0 / LONG_RATIO_THRESHOLD  # ≈ 0.769

# 持仓结构判定的"显著变化"阈值（百分比）。低于此视为横盘/无变化。
_PRICE_EPS = 1.0   # 24h 价格变化 %
_OI_EPS = 2.0      # 持仓量变化 %


@dataclass(frozen=True)
class PositioningResult:
    """单个永续合约的持仓结构快照。所有比率口径：多 / 空。"""

    symbol: str
    mark_price: float
    price_change_pct: float       # 24h 涨跌 %
    funding_rate: float           # 最近一次资金费率（小数，0.0001 = 0.01%）
    global_account_ls: float      # 全市场散户账户多空比
    top_account_ls: float         # 大户账户多空比
    top_position_ls: float        # 大户持仓量多空比（核心）
    taker_buy_sell: float         # 最近一格主动买/卖量比
    oi_now: float                 # 当前持仓量（张）
    oi_change_pct: float          # 区间内持仓量变化 %
    bias: str                     # 偏多 / 偏空 / 中性
    structure: str                # 持仓结构定性
    summary: str                  # 一句话解读


def _classify_bias(top_position_ls: float) -> str:
    if top_position_ls >= LONG_RATIO_THRESHOLD:
        return "偏多"
    if top_position_ls <= SHORT_RATIO_THRESHOLD:
        return "偏空"
    return "中性"


def _classify_structure(price_change_pct: float, oi_change_pct: float) -> str:
    """价格 × 持仓量(OI) 四象限 → 多空动能定性。"""
    price_up = price_change_pct > _PRICE_EPS
    price_down = price_change_pct < -_PRICE_EPS
    oi_up = oi_change_pct > _OI_EPS
    oi_down = oi_change_pct < -_OI_EPS

    if price_up and oi_up:
        return "多头进场"          # 涨 + 增仓：新多入场，健康上涨
    if price_up and oi_down:
        return "空头回补反弹"       # 涨 + 减仓：空头平仓推动，续航弱
    if price_down and oi_up:
        return "空头加仓"          # 跌 + 增仓：新空入场，下跌有续航
    if price_down and oi_down:
        return "多头止损离场"       # 跌 + 减仓：多头止损，杀多
    return "横盘整理"


def _build_summary(bias: str, structure: str, top_position_ls: float,
                   price_change_pct: float, oi_change_pct: float) -> str:
    return (
        f"大户持仓多空比 {top_position_ls:.2f}（{bias}）；"
        f"24h 价格 {price_change_pct:+.1f}%、持仓量 {oi_change_pct:+.1f}% → {structure}。"
    )


def analyze_positioning(symbol: str, raw: dict) -> PositioningResult:
    """把币安 futures/data/* 原始 raw（字段为字符串）聚合为 PositioningResult。

    纯函数，不发网络请求。raw 结构见模块 docstring 与 fetch_positioning。
    """
    premium = raw["premium"]
    ticker = raw["ticker"]
    oi_list = raw["oi"]

    top_position_ls = float(raw["top_position"][-1]["longShortRatio"])
    top_account_ls = float(raw["top_account"][-1]["longShortRatio"])
    global_account_ls = float(raw["global"][-1]["longShortRatio"])
    taker_buy_sell = float(raw["taker"][-1]["buySellRatio"])

    mark_price = float(premium["markPrice"])
    funding_rate = float(premium["lastFundingRate"])
    price_change_pct = float(ticker["priceChangePercent"])

    oi_old = float(oi_list[0]["sumOpenInterest"])
    oi_now = float(oi_list[-1]["sumOpenInterest"])
    oi_change_pct = (oi_now - oi_old) / oi_old * 100.0 if oi_old else 0.0

    bias = _classify_bias(top_position_ls)
    structure = _classify_structure(price_change_pct, oi_change_pct)
    summary = _build_summary(bias, structure, top_position_ls, price_change_pct, oi_change_pct)

    return PositioningResult(
        symbol=symbol,
        mark_price=mark_price,
        price_change_pct=price_change_pct,
        funding_rate=funding_rate,
        global_account_ls=global_account_ls,
        top_account_ls=top_account_ls,
        top_position_ls=top_position_ls,
        taker_buy_sell=taker_buy_sell,
        oi_now=oi_now,
        oi_change_pct=oi_change_pct,
        bias=bias,
        structure=structure,
        summary=summary,
    )


def fetch_positioning(symbol: str, period: str = "15m") -> PositioningResult | None:
    """拉取并分析单个永续的持仓结构。symbol 形如 'OPN/USDT'。失败返回 None。

    依赖 scanner.kline 的 ccxt 单例（已在 load_config 时注入代理）。
    """
    from scanner.kline import fetch_positioning_data

    raw = fetch_positioning_data(symbol, period=period)
    if raw is None:
        return None
    try:
        return analyze_positioning(symbol, raw)
    except (KeyError, IndexError, ValueError, TypeError):
        return None
