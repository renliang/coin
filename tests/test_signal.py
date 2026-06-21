import pandas as pd

from scanner.signal import SignalConfig, TradeSignal, generate_signals, calculate_atr, BEARISH_SIGNAL_TYPES


def _make_sr_df(support: float, resistance: float, current_price: float) -> pd.DataFrame:
    """构造含明确支撑/阻力位的 df（25 根 K 线）。
    Pivot low at index 10 = support，Pivot high at index 5 = resistance。
    """
    n = 25
    lows = [0.0] * n
    highs = [0.0] * n
    for i in range(n):
        dist = abs(i - 10)
        lows[i] = support + dist * (current_price - support) / 12.0
    lows[10] = support
    for i in range(n):
        dist = abs(i - 5)
        highs[i] = resistance - dist * (resistance - current_price) / 8.0
    highs[5] = resistance
    closes = [(h + l) / 2 for h, l in zip(highs, lows)]
    return pd.DataFrame({
        "open": closes, "high": highs, "low": lows,
        "close": closes, "volume": [1000.0] * n,
    })


def test_filter_by_min_score():
    """低于 min_score 的结果被过滤。"""
    matches = [
        {"symbol": "A/USDT", "price": 100.0, "score": 0.65, "drop_pct": 0.10, "volume_ratio": 0.3, "window_days": 14},
        {"symbol": "B/USDT", "price": 50.0, "score": 0.45, "drop_pct": 0.08, "volume_ratio": 0.4, "window_days": 10},
        {"symbol": "C/USDT", "price": 200.0, "score": 0.70, "drop_pct": 0.12, "volume_ratio": 0.2, "window_days": 12},
    ]
    signals = generate_signals(matches, SignalConfig(min_score=0.6))
    assert len(signals) == 2
    assert signals[0].symbol == "A/USDT"
    assert signals[1].symbol == "C/USDT"


def test_filter_by_max_score():
    """max_score 上限剔除评分过高的信号(divergence 校准发现 score>=max 反向劣化)。"""
    matches = [
        {"symbol": "A/USDT", "price": 100.0, "score": 0.65, "drop_pct": 0.10, "volume_ratio": 0.3, "window_days": 14},
        {"symbol": "B/USDT", "price": 50.0, "score": 0.72, "drop_pct": 0.08, "volume_ratio": 0.4, "window_days": 10},
        {"symbol": "C/USDT", "price": 200.0, "score": 0.80, "drop_pct": 0.12, "volume_ratio": 0.2, "window_days": 12},
        {"symbol": "D/USDT", "price": 30.0, "score": 0.75, "drop_pct": 0.09, "volume_ratio": 0.3, "window_days": 11},
    ]
    signals = generate_signals(matches, SignalConfig(min_score=0.65, max_score=0.75))
    syms = {s.symbol for s in signals}
    # A (0.65) 和 B (0.72) 通过; C (0.80) 和 D (0.75) 被上限剔除。注意上限为 < 而非 <=。
    assert syms == {"A/USDT", "B/USDT"}


def test_max_score_none_means_no_upper_limit():
    """max_score=None(默认)时不限上限,与原行为一致。"""
    matches = [
        {"symbol": "X/USDT", "price": 100.0, "score": 0.95, "drop_pct": 0.10, "volume_ratio": 0.3, "window_days": 14},
    ]
    signals = generate_signals(matches, SignalConfig(min_score=0.6, max_score=None))
    assert len(signals) == 1


def test_trade_params_fixed_fallback():
    """无ATR时回退到固定百分比: score=0.70 → 2.5%回撤, SL=entry*0.95, TP=entry*1.08。"""
    matches = [
        {"symbol": "X/USDT", "price": 100.0, "score": 0.70, "drop_pct": 0.10, "volume_ratio": 0.3, "window_days": 14},
    ]
    config = SignalConfig(min_score=0.6, stop_loss=0.05, take_profit=0.08, hold_days=3)
    signals = generate_signals(matches, config)

    assert len(signals) == 1
    s = signals[0]
    assert s.price == 100.0
    assert abs(s.entry_price - 97.5) < 0.01
    assert abs(s.stop_loss_price - 92.625) < 0.01
    assert abs(s.take_profit_price - 105.3) < 0.01
    assert s.hold_days == 3


def test_trade_params_with_atr():
    """有ATR时: entry=97.5, SL=entry-2*ATR=97.5-2*2=93.5, TP=entry+3*ATR=97.5+3*2=103.5。"""
    matches = [
        {"symbol": "X/USDT", "price": 100.0, "score": 0.70, "drop_pct": 0.10,
         "volume_ratio": 0.3, "window_days": 14, "atr": 2.0},
    ]
    config = SignalConfig(min_score=0.6, atr_sl_multiplier=2.0, atr_tp_multiplier=3.0, hold_days=3)
    signals = generate_signals(matches, config)

    assert len(signals) == 1
    s = signals[0]
    assert abs(s.entry_price - 97.5) < 0.01
    assert abs(s.stop_loss_price - 93.5) < 0.01   # 97.5 - 2*2.0
    assert abs(s.take_profit_price - 103.5) < 0.01  # 97.5 + 3*2.0


def test_bearish_signal_with_atr():
    """顶背离+ATR: entry=102.5, SL=entry+2*ATR=106.5, TP=entry-3*ATR=96.5。"""
    matches = [
        {
            "symbol": "X/USDT", "price": 100.0, "score": 0.70, "atr": 2.0,
            "drop_pct": 0.0, "volume_ratio": 0.0, "window_days": 0,
            "signal_type": "顶背离", "mode": "divergence",
        },
    ]
    config = SignalConfig(min_score=0.6, atr_sl_multiplier=2.0, atr_tp_multiplier=3.0, hold_days=3)
    signals = generate_signals(matches, config)

    assert len(signals) == 1
    s = signals[0]
    assert s.signal_type == "顶背离"
    assert abs(s.entry_price - 102.5) < 0.01
    assert abs(s.stop_loss_price - 106.5) < 0.01   # 102.5 + 2*2.0
    assert abs(s.take_profit_price - 96.5) < 0.01   # 102.5 - 3*2.0


def test_all_filtered_out():
    """全部低于门槛时返回空列表。"""
    matches = [
        {"symbol": "A/USDT", "price": 100.0, "score": 0.30, "drop_pct": 0.10, "volume_ratio": 0.3, "window_days": 14},
    ]
    signals = generate_signals(matches, SignalConfig(min_score=0.6))
    assert signals == []


def test_empty_input():
    """空输入返回空列表。"""
    signals = generate_signals([], SignalConfig())
    assert signals == []


def test_bearish_signal_reverses_sl_tp():
    """顶背离信号(无ATR): score=0.70, SL/TP用固定百分比。"""
    matches = [
        {
            "symbol": "X/USDT", "price": 100.0, "score": 0.70,
            "drop_pct": 0.0, "volume_ratio": 0.0, "window_days": 0,
            "signal_type": "顶背离", "mode": "divergence",
        },
    ]
    config = SignalConfig(min_score=0.6, stop_loss=0.05, take_profit=0.08, hold_days=3)
    signals = generate_signals(matches, config)

    assert len(signals) == 1
    s = signals[0]
    assert s.signal_type == "顶背离"
    assert abs(s.entry_price - 102.5) < 0.01
    assert abs(s.stop_loss_price - 107.625) < 0.01
    assert abs(s.take_profit_price - 94.3) < 0.01


def test_bullish_signal_default_direction():
    """底背离信号(无ATR): score=0.70, SL/TP用固定百分比。"""
    matches = [
        {
            "symbol": "Y/USDT", "price": 100.0, "score": 0.70,
            "drop_pct": 0.0, "volume_ratio": 0.0, "window_days": 0,
            "signal_type": "底背离", "mode": "divergence",
        },
    ]
    config = SignalConfig(min_score=0.6, stop_loss=0.05, take_profit=0.08, hold_days=3)
    signals = generate_signals(matches, config)

    assert len(signals) == 1
    s = signals[0]
    assert s.signal_type == "底背离"
    assert abs(s.entry_price - 97.5) < 0.01
    assert abs(s.stop_loss_price - 92.625) < 0.01
    assert abs(s.take_profit_price - 105.3) < 0.01


def test_legacy_match_no_signal_type():
    """旧格式(无signal_type字段)仍正常工作。"""
    matches = [
        {"symbol": "A/USDT", "price": 100.0, "score": 0.65,
         "drop_pct": 0.10, "volume_ratio": 0.3, "window_days": 14},
    ]
    signals = generate_signals(matches, SignalConfig(min_score=0.6))
    assert len(signals) == 1
    assert signals[0].signal_type == ""


def test_calculate_atr():
    """ATR 计算: 简单场景下 ATR = 平均 True Range。"""
    data = {
        "open": [10.0] * 20,
        "high": [12.0] * 20,
        "low": [9.0] * 20,
        "close": [11.0] * 20,
        "volume": [1000] * 20,
    }
    df = pd.DataFrame(data)
    atr = calculate_atr(df, period=14)
    # high-low=3, prev_close=11, |high-prev|=1, |low-prev|=2 → TR=3 for all rows
    assert abs(atr - 3.0) < 0.01


def test_sl_capped_when_atr_exceeds_limit():
    """ATR 止损超出 max_stop_loss 时，止损被截断且 sl_capped=True。"""
    # price=100, score=0.70 → entry=97.5, ATR=10 → raw_sl=97.5-2*10=77.5 (距离20.5%) > 5%
    # capped: sl = 97.5 * (1 - 0.05) = 92.625
    matches = [
        {"symbol": "X/USDT", "price": 100.0, "score": 0.70, "atr": 10.0,
         "drop_pct": 0.10, "volume_ratio": 0.3, "window_days": 14},
    ]
    config = SignalConfig(min_score=0.6, atr_sl_multiplier=2.0, atr_tp_multiplier=3.0,
                          max_stop_loss=0.05)
    signals = generate_signals(matches, config)

    assert len(signals) == 1
    s = signals[0]
    assert s.sl_capped is True
    assert abs(s.stop_loss_price - 92.625) < 0.01   # 97.5 * 0.95


def test_sl_not_capped_when_within_limit():
    """ATR 止损在 max_stop_loss 以内时，止损不截断且 sl_capped=False。"""
    # price=100, score=0.70 → entry=97.5, ATR=2 → raw_sl=93.5 (距离4.1%) < 5%
    matches = [
        {"symbol": "X/USDT", "price": 100.0, "score": 0.70, "atr": 2.0,
         "drop_pct": 0.10, "volume_ratio": 0.3, "window_days": 14},
    ]
    config = SignalConfig(min_score=0.6, atr_sl_multiplier=2.0, atr_tp_multiplier=3.0,
                          max_stop_loss=0.05)
    signals = generate_signals(matches, config)

    assert len(signals) == 1
    s = signals[0]
    assert s.sl_capped is False
    assert abs(s.stop_loss_price - 93.5) < 0.01   # 97.5 - 2*2.0，未截断


def test_bearish_sl_capped():
    """顶背离 ATR 止损超出 max_stop_loss 时截断，sl_capped=True。"""
    # price=100, score=0.70 → entry=102.5, ATR=10 → raw_sl=122.5 (距离19.5%) > 5%
    # capped: sl = 102.5 * (1 + 0.05) = 107.625
    matches = [
        {"symbol": "X/USDT", "price": 100.0, "score": 0.70, "atr": 10.0,
         "drop_pct": 0.0, "volume_ratio": 0.0, "window_days": 0,
         "signal_type": "顶背离", "mode": "divergence"},
    ]
    config = SignalConfig(min_score=0.6, atr_sl_multiplier=2.0, atr_tp_multiplier=3.0,
                          max_stop_loss=0.05)
    signals = generate_signals(matches, config)

    assert len(signals) == 1
    s = signals[0]
    assert s.sl_capped is True
    assert abs(s.stop_loss_price - 107.625) < 0.01   # 102.5 * 1.05


def test_tp_capped_when_atr_makes_it_negative():
    """高波动小币: 3×ATR 超过价格本身导致止盈变负 → 应被 max_take_profit 截断为正值。"""
    # price=100, score=0.70 → entry=102.5, ATR=40 → raw_tp=102.5-3*40=-17.5 (负!)
    # capped: tp = 102.5 * (1 - 0.30) = 71.75
    matches = [
        {"symbol": "X/USDT", "price": 100.0, "score": 0.70, "atr": 40.0,
         "drop_pct": 0.0, "volume_ratio": 0.0, "window_days": 0,
         "signal_type": "顶背离", "mode": "divergence"},
    ]
    config = SignalConfig(min_score=0.6, atr_sl_multiplier=2.0, atr_tp_multiplier=3.0,
                          max_stop_loss=0.05, max_take_profit=0.30)
    signals = generate_signals(matches, config)

    assert len(signals) == 1
    s = signals[0]
    assert s.take_profit_price > 0
    assert abs(s.take_profit_price - 71.75) < 0.01   # 102.5 * (1 - 0.30)


def test_bullish_tp_capped():
    """底背离 ATR 止盈超出 max_take_profit 时截断。"""
    # price=100, score=0.70 → entry=97.5, ATR=40 → raw_tp=97.5+3*40=217.5 (距离123%) > 30%
    # capped: tp = 97.5 * (1 + 0.30) = 126.75
    matches = [
        {"symbol": "Y/USDT", "price": 100.0, "score": 0.70, "atr": 40.0,
         "drop_pct": 0.0, "volume_ratio": 0.0, "window_days": 0,
         "signal_type": "底背离", "mode": "divergence"},
    ]
    config = SignalConfig(min_score=0.6, atr_sl_multiplier=2.0, atr_tp_multiplier=3.0,
                          max_stop_loss=0.05, max_take_profit=0.30)
    signals = generate_signals(matches, config)

    assert len(signals) == 1
    s = signals[0]
    assert abs(s.take_profit_price - 126.75) < 0.01   # 97.5 * 1.30


def test_tp_not_capped_when_within_limit():
    """止盈幅度在 max_take_profit 以内时不截断。"""
    # price=100, score=0.70 → entry=102.5, ATR=2 → tp=102.5-3*2=96.5 (距离5.9%) < 30%
    matches = [
        {"symbol": "X/USDT", "price": 100.0, "score": 0.70, "atr": 2.0,
         "drop_pct": 0.0, "volume_ratio": 0.0, "window_days": 0,
         "signal_type": "顶背离", "mode": "divergence"},
    ]
    config = SignalConfig(min_score=0.6, atr_sl_multiplier=2.0, atr_tp_multiplier=3.0,
                          max_take_profit=0.30)
    signals = generate_signals(matches, config)

    assert len(signals) == 1
    assert abs(signals[0].take_profit_price - 96.5) < 0.01   # 未截断


def test_market_cap_m_copied_from_match():
    """generate_signals 应将 match 里的 market_cap_m 复制到 TradeSignal。"""
    matches = [
        {"symbol": "X/USDT", "price": 100.0, "score": 0.70, "atr": 2.0,
         "drop_pct": 0.10, "volume_ratio": 0.3, "window_days": 14,
         "market_cap_m": 999.5},
    ]
    config = SignalConfig(min_score=0.6, atr_sl_multiplier=2.0, atr_tp_multiplier=3.0)
    signals = generate_signals(matches, config)
    assert len(signals) == 1
    assert signals[0].market_cap_m == 999.5


def test_market_cap_m_defaults_to_zero():
    """match 没有 market_cap_m 时，TradeSignal.market_cap_m 默认为 0。"""
    matches = [
        {"symbol": "X/USDT", "price": 100.0, "score": 0.70, "atr": 2.0,
         "drop_pct": 0.10, "volume_ratio": 0.3, "window_days": 14},
    ]
    config = SignalConfig(min_score=0.6, atr_sl_multiplier=2.0, atr_tp_multiplier=3.0)
    signals = generate_signals(matches, config)
    assert signals[0].market_cap_m == 0.0


def test_sr_path_used_when_levels_found():
    """有效支撑/阻力时走 SR 路径，entry_method='support_resistance'。"""
    price = 100.0
    support = 97.0    # (100-97)/100 = 3% < max_stop_loss=5%
    resistance = 108.0
    df = _make_sr_df(support, resistance, price)
    matches = [{"symbol": "A/USDT", "price": price, "score": 0.85,
                "drop_pct": 0.10, "volume_ratio": 0.3, "window_days": 14}]
    config = SignalConfig(min_score=0.8, max_stop_loss=0.05)
    signals = generate_signals(matches, config, klines_map={"A/USDT": df})
    assert len(signals) == 1
    s = signals[0]
    assert s.entry_method == "support_resistance"
    assert abs(s.entry_price - support * 1.005) < 0.01
    assert abs(s.take_profit_price - resistance * 0.995) < 0.01
    assert s.stop_loss_price < s.entry_price


def test_sr_path_falls_back_when_support_too_far():
    """支撑超出 max_stop_loss 时退回折扣逻辑。"""
    price = 100.0
    support = 93.0    # (100-93)/100 = 7% > max_stop_loss=5%
    resistance = 110.0
    df = _make_sr_df(support, resistance, price)
    matches = [{"symbol": "B/USDT", "price": price, "score": 0.85,
                "drop_pct": 0.10, "volume_ratio": 0.3, "window_days": 14}]
    config = SignalConfig(min_score=0.8, max_stop_loss=0.05)
    signals = generate_signals(matches, config, klines_map={"B/USDT": df})
    assert len(signals) == 1
    assert signals[0].entry_method == "score_discount"


def test_sr_path_falls_back_when_no_klines_map():
    """klines_map=None 时退回折扣逻辑。"""
    matches = [{"symbol": "C/USDT", "price": 100.0, "score": 0.85,
                "drop_pct": 0.10, "volume_ratio": 0.3, "window_days": 14}]
    config = SignalConfig(min_score=0.8)
    signals = generate_signals(matches, config, klines_map=None)
    assert signals[0].entry_method == "score_discount"


def test_sr_path_falls_back_when_symbol_not_in_map():
    """symbol 不在 klines_map 时退回折扣逻辑。"""
    matches = [{"symbol": "D/USDT", "price": 100.0, "score": 0.85,
                "drop_pct": 0.10, "volume_ratio": 0.3, "window_days": 14}]
    config = SignalConfig(min_score=0.8)
    signals = generate_signals(matches, config, klines_map={"OTHER/USDT": pd.DataFrame()})
    assert signals[0].entry_method == "score_discount"


def test_existing_tests_unaffected_without_klines_map():
    """不传 klines_map 时，已有行为完全不变（entry_method='score_discount'）。"""
    matches = [{"symbol": "X/USDT", "price": 100.0, "score": 0.70,
                "drop_pct": 0.10, "volume_ratio": 0.3, "window_days": 14}]
    config = SignalConfig(min_score=0.6, stop_loss=0.05, take_profit=0.08, hold_days=3)
    signals = generate_signals(matches, config)
    s = signals[0]
    assert abs(s.entry_price - 97.5) < 0.01
    assert s.entry_method == "score_discount"


def test_sr_path_bearish_used_when_levels_found():
    """空头（顶背离）有效阻力/支撑时走 SR 路径。
    对称逻辑：entry = resistance*0.995，TP = support*1.005（支撑上方平仓），SL 在阻力上方。
    """
    price = 100.0
    resistance = 103.0   # (103-100)/100 = 3% < max_stop_loss=5%，阻力在附近
    support = 90.0       # 支撑在下方，作为 TP 目标
    df = _make_sr_df(support, resistance, price)
    matches = [{"symbol": "E/USDT", "price": price, "score": 0.85,
                "drop_pct": 0.0, "volume_ratio": 0.0, "window_days": 0,
                "signal_type": "顶背离", "mode": "divergence"}]
    config = SignalConfig(min_score=0.8, max_stop_loss=0.05)
    signals = generate_signals(matches, config, klines_map={"E/USDT": df})
    assert len(signals) == 1
    s = signals[0]
    assert s.entry_method == "support_resistance"
    assert abs(s.entry_price - resistance * 0.995) < 0.01   # 入场：阻力下方 0.5%
    assert abs(s.take_profit_price - support * 1.005) < 0.01 # TP：支撑上方 0.5%（空头平仓前于支撑）
    assert s.stop_loss_price > s.entry_price                  # 止损在入场价上方（空头）


def test_fib_long_signal_uses_precomputed_points():
    matches = [{
        "symbol": "AAA/USDT", "price": 138.0, "score": 0.90,
        "signal_type": "斐波回调多", "mode": "fib",
        "fib_entry": 138.2, "fib_sl": 132.0, "fib_tp": 200.0,
        "drop_pct": 0, "volume_ratio": 2.0, "window_days": 0,
    }]
    sigs = generate_signals(matches, SignalConfig(min_score=0.84, max_stop_loss=0.99, max_take_profit=0.99))
    assert len(sigs) == 1
    s = sigs[0]
    assert s.entry_method == "fib"
    assert s.entry_price == 138.2
    assert s.stop_loss_price == 132.0
    assert s.take_profit_price == 200.0


def test_fib_short_is_bearish():
    assert "斐波回调空" in BEARISH_SIGNAL_TYPES
    assert "结构突破空" in BEARISH_SIGNAL_TYPES
    matches = [{
        "symbol": "BBB/USDT", "price": 150.0, "score": 0.90,
        "signal_type": "斐波回调空", "mode": "fib",
        "fib_entry": 150.0, "fib_sl": 156.0, "fib_tp": 100.0,
        "drop_pct": 0, "volume_ratio": 2.0, "window_days": 0,
    }]
    sigs = generate_signals(matches, SignalConfig(min_score=0.84, max_stop_loss=0.99, max_take_profit=0.99))
    assert len(sigs) == 1
    assert sigs[0].stop_loss_price > sigs[0].entry_price


def test_sr_path_bearish_fallback_when_resistance_too_far():
    """空头阻力超出 max_stop_loss 时退回折扣逻辑。"""
    price = 100.0
    resistance = 108.0   # (108-100)/100 = 8% > max_stop_loss=5%
    support = 90.0
    df = _make_sr_df(support, resistance, price)
    matches = [{"symbol": "F/USDT", "price": price, "score": 0.85,
                "drop_pct": 0.0, "volume_ratio": 0.0, "window_days": 0,
                "signal_type": "顶背离", "mode": "divergence"}]
    config = SignalConfig(min_score=0.8, max_stop_loss=0.05)
    signals = generate_signals(matches, config, klines_map={"F/USDT": df})
    assert len(signals) == 1
    assert signals[0].entry_method == "score_discount"
