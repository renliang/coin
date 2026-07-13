import math
from dataclasses import dataclass

import pandas as pd

from scanner.levels import nearest_support, nearest_resistance

BEARISH_SIGNAL_TYPES = ("SMC看空",)


@dataclass
class SignalConfig:
    min_score: float = 0.84
    # max_score: 上限阈值, score >= max_score 的信号会被拒(避免极高分过拟合)。
    # None 表示不限制。divergence 校准发现 score>0.75 区间反向劣化,故引入此参数。
    max_score: float | None = None
    hold_days: int = 3
    stop_loss: float = 0.05
    take_profit: float = 0.08
    atr_period: int = 14
    atr_sl_multiplier: float = 2.0
    atr_tp_multiplier: float = 3.0
    confirmation: bool = True
    confirmation_min_pass: int = 4
    max_stop_loss: float = 0.05
    # 止盈幅度上限。防止高波动小币 ATR 过大时 (entry - n*ATR) 把做空止盈打成负数，
    # 或盈利目标偏离现价过远而失真。与 max_stop_loss 对称。
    max_take_profit: float = 0.30


def calculate_atr(df: pd.DataFrame, period: int = 14) -> float:
    """计算 ATR (Average True Range)。返回最后一根K线的ATR值。"""
    high = df["high"]
    low = df["low"]
    close = df["close"]
    prev_close = close.shift(1)
    tr = pd.concat([
        high - low,
        (high - prev_close).abs(),
        (low - prev_close).abs(),
    ], axis=1).max(axis=1)
    atr = tr.rolling(window=period).mean().iloc[-1]
    return float(atr)


@dataclass
class TradeSignal:
    symbol: str
    price: float
    score: float
    drop_pct: float
    volume_ratio: float
    window_days: int
    entry_price: float
    stop_loss_price: float
    take_profit_price: float
    hold_days: int
    signal_type: str = ""
    mode: str = ""
    sl_capped: bool = False
    market_cap_m: float = 0.0
    entry_method: str = ""  # "support_resistance" | "score_discount"
    score_breakdown: dict | None = None


def _entry_discount(score: float) -> float:
    """评分越高回撤越小，评分越低回撤越大。"""
    if score >= 0.9:
        return 0.01
    if score >= 0.8:
        return 0.02
    if score >= 0.7:
        return 0.025
    return 0.03


def _cap_take_profit(
    entry: float, tp_price: float, is_bearish: bool, max_tp: float
) -> float:
    """限制止盈幅度。ATR 过大时做空止盈 (entry - n*ATR) 可能变负或偏离过远，
    与止损的 max_stop_loss 截断对称处理，保证止盈价为正且盈利目标合理。"""
    tp_dist = abs(tp_price - entry) / entry
    if tp_dist <= max_tp:
        return tp_price
    return entry * (1 - max_tp) if is_bearish else entry * (1 + max_tp)


def _try_sr_entry(
    df: pd.DataFrame,
    price: float,
    is_bearish: bool,
    atr: float,
    use_atr: bool,
    config: SignalConfig,
) -> tuple[float, float, float, bool] | None:
    """尝试支撑/阻力路径。返回 (entry, sl_price, tp_price, sl_capped) 或 None（降级）。"""
    if is_bearish:
        resistance = nearest_resistance(df, price, max_dist=config.max_stop_loss)
        support = nearest_support(df, price) if resistance is not None else None
        if resistance is None or support is None or resistance <= support:
            return None
        entry = resistance * 0.995
        sl_raw = resistance + (atr if use_atr else resistance * config.stop_loss)
        tp_price = support * 1.005
    else:
        support = nearest_support(df, price, max_dist=config.max_stop_loss)
        resistance = nearest_resistance(df, price) if support is not None else None
        if support is None or resistance is None or resistance <= support:
            return None
        entry = support * 1.005
        sl_raw = support - (atr if use_atr else support * config.stop_loss)
        tp_price = resistance * 0.995

    sl_capped = False
    sl_dist = abs(sl_raw - entry) / entry
    if sl_dist > config.max_stop_loss:
        sl_price = entry * (1 + config.max_stop_loss) if is_bearish else entry * (1 - config.max_stop_loss)
        sl_capped = True
    else:
        sl_price = sl_raw

    return entry, sl_price, tp_price, sl_capped


def _try_preset_entry(
    m: dict, signal_config: SignalConfig,
) -> tuple[float, float, float, bool] | None:
    """检测器预计算点位路径：使用 preset_entry/preset_sl/preset_tp，
    套用止损/止盈截断。返回 (entry, sl_price, tp_price, sl_capped) 或
    None（字段缺失则降级到支撑阻力/折扣路径）。
    """
    entry = m.get("preset_entry")
    sl_raw = m.get("preset_sl")
    tp = m.get("preset_tp")
    if entry is None or sl_raw is None or tp is None or entry <= 0:
        return None
    is_bearish = m.get("signal_type", "") in BEARISH_SIGNAL_TYPES
    sl_capped = False
    sl_dist = abs(sl_raw - entry) / entry
    if sl_dist > signal_config.max_stop_loss:
        sl_price = (
            entry * (1 + signal_config.max_stop_loss) if is_bearish
            else entry * (1 - signal_config.max_stop_loss)
        )
        sl_capped = True
    else:
        sl_price = sl_raw
    tp_price = _cap_take_profit(entry, tp, is_bearish, signal_config.max_take_profit)
    return entry, sl_price, tp_price, sl_capped


def generate_signals(
    matches: list[dict],
    signal_config: SignalConfig,
    klines_map: dict[str, pd.DataFrame] | None = None,
) -> list[TradeSignal]:
    """过滤低分结果，为通过的结果生成交易建议。
    klines_map：symbol -> df，传入时优先走支撑/阻力路径。
    """
    signals = []
    for m in matches:
        if m["score"] < signal_config.min_score:
            continue
        if signal_config.max_score is not None and m["score"] >= signal_config.max_score:
            continue
        price = m["price"]
        score = m["score"]
        signal_type = m.get("signal_type", "")
        is_bearish = signal_type in BEARISH_SIGNAL_TYPES

        atr = m.get("atr", 0)
        use_atr = atr > 0 and not math.isnan(atr)

        # 检测器自带点位时优先使用（e0v1e / smc 都预计算 entry/sl/tp）
        if m.get("preset_entry") is not None:
            preset = _try_preset_entry(m, signal_config)
            if preset is not None:
                entry, sl_price, tp_price, sl_capped = preset
                signals.append(TradeSignal(
                    symbol=m["symbol"], price=price, score=score,
                    drop_pct=m.get("drop_pct", 0), volume_ratio=m.get("volume_ratio", 0),
                    window_days=m.get("window_days", 0), entry_price=entry,
                    stop_loss_price=sl_price, take_profit_price=tp_price,
                    hold_days=signal_config.hold_days, signal_type=signal_type,
                    mode=m.get("mode", ""), sl_capped=sl_capped,
                    market_cap_m=m.get("market_cap_m", 0.0), entry_method="preset",
                    score_breakdown=m.get("score_breakdown"),
                ))
                continue

        # 支撑/阻力路径（优先）
        df = klines_map.get(m["symbol"]) if klines_map else None
        if df is not None:
            sr = _try_sr_entry(df, price, is_bearish, atr, use_atr, signal_config)
            if sr is not None:
                entry, sl_price, tp_price, sl_capped = sr
                tp_price = _cap_take_profit(
                    entry, tp_price, is_bearish, signal_config.max_take_profit
                )
                signals.append(TradeSignal(
                    symbol=m["symbol"],
                    price=price,
                    score=score,
                    drop_pct=m.get("drop_pct", 0),
                    volume_ratio=m.get("volume_ratio", 0),
                    window_days=m.get("window_days", 0),
                    entry_price=entry,
                    stop_loss_price=sl_price,
                    take_profit_price=tp_price,
                    hold_days=signal_config.hold_days,
                    signal_type=signal_type,
                    mode=m.get("mode", ""),
                    sl_capped=sl_capped,
                    market_cap_m=m.get("market_cap_m", 0.0),
                    entry_method="support_resistance",
                    score_breakdown=m.get("score_breakdown"),
                ))
                continue

        # 原有折扣逻辑（兜底）
        sl_capped = False
        discount = _entry_discount(score)
        if is_bearish:
            entry = price * (1 + discount)
            if use_atr:
                sl_price = entry + signal_config.atr_sl_multiplier * atr
                tp_price = entry - signal_config.atr_tp_multiplier * atr
            else:
                sl_price = entry * (1 + signal_config.stop_loss)
                tp_price = entry * (1 - signal_config.take_profit)
        else:
            entry = price * (1 - discount)
            if use_atr:
                sl_price = entry - signal_config.atr_sl_multiplier * atr
                tp_price = entry + signal_config.atr_tp_multiplier * atr
            else:
                sl_price = entry * (1 - signal_config.stop_loss)
                tp_price = entry * (1 + signal_config.take_profit)

        if use_atr:
            sl_dist = abs(sl_price - entry) / entry
            if sl_dist > signal_config.max_stop_loss:
                sl_price = entry * (1 + signal_config.max_stop_loss) if is_bearish else entry * (1 - signal_config.max_stop_loss)
                sl_capped = True

        tp_price = _cap_take_profit(
            entry, tp_price, is_bearish, signal_config.max_take_profit
        )

        signals.append(TradeSignal(
            symbol=m["symbol"],
            price=price,
            score=score,
            drop_pct=m.get("drop_pct", 0),
            volume_ratio=m.get("volume_ratio", 0),
            window_days=m.get("window_days", 0),
            entry_price=entry,
            stop_loss_price=sl_price,
            take_profit_price=tp_price,
            hold_days=signal_config.hold_days,
            signal_type=signal_type,
            mode=m.get("mode", ""),
            sl_capped=sl_capped,
            market_cap_m=m.get("market_cap_m", 0.0),
            entry_method="score_discount",
            score_breakdown=m.get("score_breakdown"),
        ))
    return signals
