import logging
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import ccxt
import pandas as pd

logger = logging.getLogger(__name__)

_exchange = None
_usdm = None


def _get_exchange(proxy: str = "") -> ccxt.binance:
    global _exchange
    if _exchange is None:
        config = {"enableRateLimit": True, "timeout": 30000}
        if proxy:
            config["httpsProxy"] = proxy
        _exchange = ccxt.binance(config)
    return _exchange


def _get_binance_usdm(proxy: str = "") -> ccxt.binanceusdm:
    global _usdm
    if _usdm is None:
        config = {"enableRateLimit": True, "timeout": 30000}
        if proxy:
            config["httpsProxy"] = proxy
        _usdm = ccxt.binanceusdm(config)
    return _usdm


def set_proxy(proxy: str):
    global _exchange, _usdm
    _exchange = None
    _usdm = None
    _get_exchange(proxy)
    _get_binance_usdm(proxy)


def fetch_futures_symbols() -> list[str]:
    """获取 Binance U 本位 USDT 永续的 base，且存在 Binance 现货 BASE/USDT 的交易对列表。

    K 线/现货行情仍走 Binance 现货（与蓄力/背离/回测一致）。
    """
    usdm = _get_binance_usdm()
    usdm.load_markets()
    bases: set[str] = set()
    for market in usdm.markets.values():
        if market.get("swap") and market.get("active") and market.get("quote") == "USDT":
            b = market.get("base") or ""
            if b:
                bases.add(b)

    exchange = _get_exchange()
    exchange.load_markets()
    result = []
    for base in sorted(bases):
        spot = f"{base}/USDT"
        if spot in exchange.markets:
            result.append(spot)
    return result


def fetch_klines(
    symbol: str,
    days: int = 30,
    use_futures: bool = True,
    timeframe: str = "1d",
    limit: int | None = None,
) -> pd.DataFrame | None:
    """从 Binance 拉取 K 线。默认日线、合约 K 线。

    timeframe: 任意 ccxt 周期（"4h"/"8h"/"1d"…）。
    limit: 取多少根；None 时按 days 估算。
    丢弃最后一根未收盘 bar（open 距 now 不足一个完整周期），保证检测确定性。
    """
    exchange = _get_binance_usdm() if use_futures else _get_exchange()
    fetch_symbol = symbol
    if use_futures and not symbol.endswith(":USDT"):
        fetch_symbol = f"{symbol}:USDT"
    tf_sec = exchange.parse_timeframe(timeframe)
    if limit is None:
        limit = max(1, days * 86400 // tf_sec)
    try:
        now_ms = exchange.milliseconds()
        since = now_ms - limit * tf_sec * 1000
        if limit <= 1500:
            ohlcv = exchange.fetch_ohlcv(fetch_symbol, timeframe=timeframe, since=since, limit=limit)
        else:
            # Binance 单次上限 1500 根：从 since 起分页向前拉取（5m 长回测需要）
            ohlcv = []
            cursor = since
            while len(ohlcv) < limit and cursor < now_ms:
                chunk = exchange.fetch_ohlcv(
                    fetch_symbol, timeframe=timeframe, since=cursor, limit=1500)
                if not chunk:
                    break
                if ohlcv and chunk[0][0] <= ohlcv[-1][0]:
                    chunk = [c for c in chunk if c[0] > ohlcv[-1][0]]
                    if not chunk:
                        break
                ohlcv.extend(chunk)
                cursor = chunk[-1][0] + tf_sec * 1000
            ohlcv = ohlcv[:limit]
    except (ccxt.BadSymbol, ccxt.ExchangeError):
        return None
    except (ccxt.NetworkError, ccxt.RequestTimeout):
        return None

    if not ohlcv:
        return None

    df = pd.DataFrame(ohlcv, columns=["timestamp", "open", "high", "low", "close", "volume"])
    df["timestamp"] = pd.to_datetime(df["timestamp"], unit="ms")
    # 丢弃未收盘 bar：bar open 距 now 不足一个完整周期者尚未收盘
    now = pd.Timestamp(now_ms, unit="ms")
    cutoff = now - pd.Timedelta(seconds=tf_sec)
    df = df[df["timestamp"] <= cutoff].reset_index(drop=True)
    return df if len(df) > 0 else None


def fetch_klines_batch(
    symbols: list[str],
    days: int = 30,
    delay: float = 0.0,
    workers: int = 10,
    timeframe: str = "1d",
    limit: int | None = None,
) -> dict[str, pd.DataFrame]:
    """批量拉取多个交易对的K线。

    - workers > 1: 使用 ThreadPoolExecutor 并发（推荐，ccxt 的 enableRateLimit 会自动限速）。
    - workers <= 1: 串行降级，按 delay 秒间隔。

    Binance USDM fetch_ohlcv weight=5，限额 2400 weight/min ≈ 480 req/min，
    默认 10 并发远在安全线以内。
    """
    total = len(symbols)
    if total == 0:
        return {}

    results: dict[str, pd.DataFrame] = {}

    if workers <= 1:
        for i, symbol in enumerate(symbols, 1):
            if i % 50 == 1 or i == total:
                logger.info("K线拉取进度: %d/%d，已获取%d个", i, total, len(results))
            df = fetch_klines(symbol, days, timeframe=timeframe, limit=limit)
            if df is not None and len(df) >= 7:
                results[symbol] = df
            if delay > 0:
                time.sleep(delay)
        return results

    done = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(fetch_klines, s, days, True, timeframe, limit): s for s in symbols}
        for fut in as_completed(futures):
            done += 1
            symbol = futures[fut]
            try:
                df = fut.result()
            except Exception as exc:
                logger.warning("fetch_klines %s failed: %s", symbol, exc)
                df = None
            if df is not None and len(df) >= 7:
                results[symbol] = df
            if done % 50 == 1 or done == total:
                logger.info("K线拉取进度: %d/%d，已获取%d个", done, total, len(results))
    return results


def fetch_ohlcv_df(
    symbol: str, timeframe: str = "1d", limit: int = 100, use_futures: bool = True
) -> pd.DataFrame | None:
    """通用多周期 K 线拉取（保留最新未收盘 K，供实时点位计算）。失败返回 None。

    与 fetch_klines 的区别：支持任意 timeframe，且不丢弃当天未收盘 K 线。
    """
    exchange = _get_binance_usdm() if use_futures else _get_exchange()
    fetch_symbol = symbol
    if use_futures and not symbol.endswith(":USDT"):
        fetch_symbol = f"{symbol}:USDT"
    try:
        ohlcv = exchange.fetch_ohlcv(fetch_symbol, timeframe=timeframe, limit=limit)
    except (ccxt.BadSymbol, ccxt.ExchangeError, ccxt.NetworkError, ccxt.RequestTimeout) as exc:
        logger.warning("fetch_ohlcv_df %s %s failed: %s", symbol, timeframe, exc)
        return None
    if not ohlcv:
        return None
    df = pd.DataFrame(ohlcv, columns=["timestamp", "open", "high", "low", "close", "volume"])
    df["timestamp"] = pd.to_datetime(df["timestamp"], unit="ms")
    return df


def fetch_positioning_data(symbol: str, period: str = "15m") -> dict | None:
    """拉取币安永续"大户多空比 / 持仓量 / 资金费率 / 主动买卖"原始数据。

    symbol 形如 'OPN/USDT'，内部转为 fapi 的 'OPNUSDT'。
    走 futures/data/* 公开接口（无需签名），失败返回 None。
    返回 dict 供 scanner.positioning.analyze_positioning 聚合。
    """
    base = symbol.split("/")[0]
    fsym = f"{base}USDT"
    usdm = _get_binance_usdm()
    try:
        return {
            "premium": usdm.fapiPublicGetPremiumIndex({"symbol": fsym}),
            "ticker": usdm.fapiPublicGetTicker24hr({"symbol": fsym}),
            "global": usdm.fapiDataGetGlobalLongShortAccountRatio(
                {"symbol": fsym, "period": "5m", "limit": 1}),
            "top_account": usdm.fapiDataGetTopLongShortAccountRatio(
                {"symbol": fsym, "period": period, "limit": 1}),
            "top_position": usdm.fapiDataGetTopLongShortPositionRatio(
                {"symbol": fsym, "period": period, "limit": 2}),
            "taker": usdm.fapiDataGetTakerlongshortRatio(
                {"symbol": fsym, "period": period, "limit": 2}),
            "oi": usdm.fapiDataGetOpenInterestHist(
                {"symbol": fsym, "period": "1h", "limit": 12}),
        }
    except (ccxt.BadSymbol, ccxt.ExchangeError, ccxt.NetworkError, ccxt.RequestTimeout) as exc:
        logger.warning("fetch_positioning_data %s failed: %s", symbol, exc)
        return None


def fetch_ticker_price(symbol: str) -> float | None:
    """获取单个交易对的最新价格。失败返回 None。"""
    try:
        exchange = _get_exchange()
        ticker = exchange.fetch_ticker(symbol)
        return float(ticker["last"]) if ticker and ticker.get("last") else None
    except Exception as exc:
        logger.warning("fetch_ticker_price %s failed: %s", symbol, exc)
        return None
