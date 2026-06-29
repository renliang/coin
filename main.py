import argparse
import json
import os

from dotenv import load_dotenv

load_dotenv()

from dataclasses import dataclass, replace
from datetime import datetime

import yaml
from tabulate import tabulate

from scanner.kline import fetch_klines, fetch_klines_batch, fetch_futures_symbols, set_proxy as set_kline_proxy
from scanner.scorer import rank_results
from scanner.tracker import save_scan, get_tracked_symbols, get_history, get_closed_trades
from scanner.signal import SignalConfig, TradeSignal, generate_signals, calculate_atr
from scanner.confirmation import confirm_signal
from scanner.stats import (
    compute_stats,
    compute_stats_by_mode,
    compute_stats_by_score_tier,
    compute_stats_by_month,
    format_stats_report,
    export_stats_json,
)


@dataclass
class TradingConfig:
    enabled: bool = False
    api_key_env: str = "BINANCE_API_KEY"
    api_secret_env: str = "BINANCE_API_SECRET"
    max_positions: int = 5
    order_timeout_minutes: int = 30
    score_sizing: dict[float, float] | None = None
    safety_factor: float = 1.5
    max_leverage: int = 20
    score_leverage: dict[float, float] | None = None
    # 固定模式（0/0.0 表示沿用动态评分逻辑，向后兼容）
    daily_top_n: int = 0          # >0 时每日只取评分最高的 N 个信号下单
    fixed_leverage: int = 0       # >0 时固定杠杆（受交易所上限与止损安全闸约束）
    fixed_position_pct: float = 0.0  # >0 时固定保证金占可用余额比例

    def __post_init__(self):
        if self.score_sizing is None:
            self.score_sizing = {0.6: 0.02, 0.7: 0.03, 0.8: 0.04, 0.9: 0.05}
        if self.score_leverage is None:
            self.score_leverage = {0.6: 0.4, 0.7: 0.6, 0.8: 0.8, 0.9: 1.0}

    def get_api_key(self) -> str:
        return os.environ.get(self.api_key_env, "")

    def get_api_secret(self) -> str:
        return os.environ.get(self.api_secret_env, "")


@dataclass
class ScheduleConfig:
    scan_time: str = "08:00"          # 仍提供 minute（分钟对齐 4h 收盘后）
    monitor_interval: int = 60
    scan_cron_hours: str = "0,4,8,12,16,20"  # 每 4h 触发扫描


def load_config(
    path: str = "config.yaml",
) -> tuple[dict, SignalConfig, TradingConfig, ScheduleConfig, dict]:
    with open(path) as f:
        raw = yaml.safe_load(f)
    proxy = (raw.get("proxy") or {}).get("https", "")
    if proxy:
        set_kline_proxy(proxy)
        print(f"[代理] 使用 {proxy}")
    sig = raw.get("signal", {})
    signal_config = SignalConfig(
        min_score=sig.get("min_score", 0.6),
        max_score=sig.get("max_score"),
        hold_days=sig.get("hold_days", 3),
        stop_loss=sig.get("stop_loss", 0.05),
        take_profit=sig.get("take_profit", 0.08),
        atr_period=sig.get("atr_period", 14),
        atr_sl_multiplier=sig.get("atr_sl_multiplier", 2.0),
        atr_tp_multiplier=sig.get("atr_tp_multiplier", 3.0),
        confirmation=sig.get("confirmation", True),
        confirmation_min_pass=sig.get("confirmation_min_pass", 3),
        max_stop_loss=sig.get("max_stop_loss", 0.05),
    )
    scanner_cfg = dict(raw.get("scanner", {}))
    if "divergence" in raw:
        scanner_cfg["divergence"] = raw["divergence"]
    if "fib" in raw:
        scanner_cfg["fib"] = raw["fib"]
    if "rebound" in raw:
        scanner_cfg["rebound"] = raw["rebound"]

    # trading config
    t = raw.get("trading", {})
    score_sizing_raw = t.get("score_sizing")
    score_sizing = {float(k): float(v) for k, v in score_sizing_raw.items()} if score_sizing_raw else None
    score_leverage_raw = t.get("score_leverage")
    score_leverage = {float(k): float(v) for k, v in score_leverage_raw.items()} if score_leverage_raw else None
    trading_config = TradingConfig(
        enabled=t.get("enabled", False),
        api_key_env=t.get("api_key_env", "BINANCE_API_KEY"),
        api_secret_env=t.get("api_secret_env", "BINANCE_API_SECRET"),
        max_positions=t.get("max_positions", 5),
        order_timeout_minutes=t.get("order_timeout_minutes", 30),
        score_sizing=score_sizing,
        safety_factor=float(t.get("safety_factor", 1.5)),
        max_leverage=int(t.get("max_leverage", 20)),
        score_leverage=score_leverage,
        daily_top_n=int(t.get("daily_top_n", 0)),
        fixed_leverage=int(t.get("fixed_leverage", 0)),
        fixed_position_pct=float(t.get("fixed_position_pct", 0.0)),
    )

    # schedule config
    s = raw.get("schedule", {})
    schedule_config = ScheduleConfig(
        scan_time=s.get("scan_time", "08:00"),
        monitor_interval=s.get("monitor_interval", 60),
        scan_cron_hours=s.get("scan_cron_hours", "0,4,8,12,16,20"),
    )

    # portfolio config
    portfolio_cfg = dict(raw.get("portfolio", {}))
    if "enabled" not in portfolio_cfg:
        portfolio_cfg["enabled"] = False

    return scanner_cfg, signal_config, trading_config, schedule_config, portfolio_cfg


def run_divergence(config: dict, signal_config: SignalConfig, top_n: int | None = None, symbols_override: list[str] | None = None) -> list[TradeSignal]:
    from scanner.divergence import detect_divergence
    div_cfg = config.get("divergence", {}) if isinstance(config.get("divergence"), dict) else {}
    top_n = top_n or div_cfg.get("top_n") or config.get("top_n", 20)

    # divergence 可单独设置 min_score / max_score(否则沿用 signal.* 主阈值)。
    # max_score 用于剔除极高分(校准发现 score>0.75 区间反向劣化)。
    div_min_score = div_cfg.get("min_score")
    if div_min_score is not None and div_min_score != signal_config.min_score:
        signal_config = replace(signal_config, min_score=div_min_score)
    div_max_score = div_cfg.get("max_score")
    if div_max_score is not None and div_max_score != signal_config.max_score:
        signal_config = replace(signal_config, max_score=div_max_score)

    # Step 1: 获取交易对列表
    if symbols_override:
        symbols = symbols_override
        print(f"[1/3] 使用指定的 {len(symbols)} 个交易对")
    else:
        print(f"[1/3] 获取Binance U本位永续与现货交集列表...")
        symbols = fetch_futures_symbols()
        print(f"       共 {len(symbols)} 个合约交易对")

    if not symbols:
        print("没有找到交易对。")
        return []

    # Step 2: 拉K线（背离模式需要90天）
    print(f"[2/3] 从Binance拉取K线数据（{len(symbols)}个交易对，90天）...")
    klines = fetch_klines_batch(symbols, days=90, delay=0.5)
    print(f"       成功获取 {len(klines)} 个交易对的K线")

    # 大盘过滤: 若 div_cfg.btc_filter=True, 仅在 BTC > EMA(btc_ema) 时放行 bullish 信号。
    # 顶背离(bearish) 不受此过滤影响(我们没有 short side 校准数据)。
    # btc_filter_min_score: 仅对 score >= 该阈值的高分启用 BTC 过滤
    #   依据 2026-05-11 365d 数据: 甜区 [0.65, 0.75) 开过滤反而 3d 胜率 -2%, 高分 ≥0.75 开过滤
    #   胜率 +9.5% / 7d 均值 +7%。默认 0.75 = 只过滤高分, 甜区放行。
    btc_filter = bool(div_cfg.get("btc_filter", False))
    btc_ema = int(div_cfg.get("btc_ema", 50))
    btc_filter_min_score = float(div_cfg.get("btc_filter_min_score", 0.75))
    btc_bullish = True
    if btc_filter:
        btc_df = klines.get("BTC/USDT")
        if btc_df is None:
            btc_df = klines.get("BTCUSDT")
        if btc_df is None or len(btc_df) < btc_ema:
            print(f"[divergence] btc_filter 开启但无 BTC 数据(或不足 {btc_ema} 天),退化为不过滤")
        else:
            btc_close = btc_df["close"].astype(float)
            ema_val = float(btc_close.ewm(span=btc_ema, adjust=False).mean().iloc[-1])
            btc_bullish = float(btc_close.iloc[-1]) > ema_val
            regime = "牛市(BTC>EMA)" if btc_bullish else "熊市(BTC<EMA)"
            print(f"[divergence] BTC EMA({btc_ema}) 状态: {regime}, 过滤阈值 score≥{btc_filter_min_score}")

    # Step 3: 背离检测
    # direction: bullish_only / bearish_only / both(默认)。源头守卫跳过不需要的方向。
    direction = div_cfg.get("direction", "both")
    print("[3/3] MACD背离检测中...")
    matches = []
    suppressed_bullish = 0
    for symbol, df in klines.items():
        result = detect_divergence(df, direction=direction)
        if result.divergence_type == "none":
            continue
        is_bullish = result.divergence_type == "bullish"
        # 分级 BTC 过滤: 只对高分信号 (score >= btc_filter_min_score) 要求 BTC 牛市
        if btc_filter and is_bullish and not btc_bullish and result.score >= btc_filter_min_score:
            suppressed_bullish += 1
            continue
        price = float(df["close"].iloc[-1])
        atr = calculate_atr(df, period=signal_config.atr_period)
        signal_type = "底背离" if is_bullish else "顶背离"
        matches.append({
            "symbol": symbol,
            "price": price,
            "drop_pct": 0,
            "volume_ratio": 0,
            "window_days": result.pivot_distance,
            "score": result.score,
            "signal_type": signal_type,
            "mode": "divergence",
            "atr": atr,
            "score_breakdown": result.score_breakdown_dict(),
        })

    if suppressed_bullish:
        print(f"       BTC 大盘过滤拦截 {suppressed_bullish} 个底背离信号")
    print(f"       背离命中 {len(matches)} 个")

    if not matches:
        print("\n未找到MACD背离的币种。")
        return []

    ranked = rank_results(matches, top_n=top_n)

    # 确认层过滤 + 加分
    if signal_config.confirmation:
        confirmed = []
        filtered_names = []
        for m in ranked:
            direction = "short" if m.get("signal_type") == "顶背离" else "long"
            result = confirm_signal(klines[m["symbol"]], direction, signal_config.confirmation_min_pass)
            if result.passed:
                m["base_score"] = m["score"]
                m["confirm_bonus"] = result.bonus
                m["score"] = round(m["base_score"] + result.bonus, 4)
                confirmed.append(m)
            else:
                filtered_names.append(m["symbol"])
        if filtered_names:
            print(f"[确认] {len(ranked)} -> {len(confirmed)} 个 (过滤: {', '.join(filtered_names[:5])}{'...' if len(filtered_names) > 5 else ''})")
        ranked = confirmed
        # 按新分数重新排序
        ranked.sort(key=lambda x: x["score"], reverse=True)

    if not ranked:
        print("\n确认层过滤后没有剩余信号。")
        return

    # 信号过滤
    signals = generate_signals(ranked, signal_config, klines_map=klines)
    band_label = f"评分≥{signal_config.min_score}"
    if signal_config.max_score is not None:
        band_label += f" 且 <{signal_config.max_score}"
    print(f"[信号] {band_label} 过滤: {len(ranked)} -> {len(signals)} 个")

    if not signals:
        print("\n没有达到信号门槛的币种。")
        return []

    # 保存到数据库（存信号，含点位）
    scan_id = save_scan(signals, mode="divergence")
    print(f"\n[跟踪] 本次扫描ID: {scan_id}，已记录 {len(signals)} 个信号")

    # 记录信号到 feedback 表
    try:
        from scanner.optimize.feedback import ensure_outcomes_table, record_signal_outcome
        from scanner.optimize.feature_engine import extract_features
        import json as _json

        ensure_outcomes_table()
        btc_df = fetch_klines("BTC/USDT", days=30)
        today = datetime.now().strftime("%Y-%m-%d")
        for s in signals:
            df = klines.get(s.symbol) if klines else None
            if df is None:
                continue
            match_dict = {
                "symbol": s.symbol, "score": s.score,
                "volume_ratio": s.volume_ratio, "drop_pct": s.drop_pct,
                "r_squared": 0, "max_daily_pct": 0, "window_days": s.window_days,
            }
            features = extract_features(match_dict, df, btc_df)
            record_signal_outcome(
                db_path=os.environ.get("COIN_DB_PATH", "scanner.db"),
                scan_result_id=None, symbol=s.symbol,
                signal_date=today, signal_price=s.price,
                features_json=_json.dumps(features),
                btc_price=float(btc_df["close"].iloc[-1]) if btc_df is not None else 0,
            )
    except Exception as e:
        print(f"[feedback] 记录失败（不影响扫描）: {e}")

    # 输出交易建议表格
    table_data = []
    for i, s in enumerate(signals, 1):
        entry_tag = " [SR]" if s.entry_method == "support_resistance" else " [SD]"
        table_data.append([
            i,
            s.symbol,
            s.signal_type,
            f"{s.price:.4f}",
            f"{s.score:.2f}",
            f"{s.entry_price:.4f}" + entry_tag,
            f"{s.stop_loss_price:.4f}" + (" [已收紧]" if s.sl_capped else ""),
            f"{s.take_profit_price:.4f}",
            s.hold_days,
        ])

    headers = ["排名", "币种", "类型", "价格", "评分", "入场价", "止损价", "止盈价", "持仓天数"]
    print(f"\n找到 {len(signals)} 个交易信号（止损{signal_config.stop_loss:.0%} / 止盈{signal_config.take_profit:.0%} / 持仓{signal_config.hold_days}天）:\n")
    print(tabulate(table_data, headers=headers, tablefmt="simple"))

    # 保存文件
    os.makedirs("results", exist_ok=True)
    ts = datetime.now().strftime("%Y-%m-%d_%H%M%S")
    json_data = [
        {
            "symbol": s.symbol,
            "signal_type": s.signal_type,
            "price": s.price,
            "score": s.score,
            "entry_price": s.entry_price,
            "stop_loss_price": s.stop_loss_price,
            "take_profit_price": s.take_profit_price,
            "hold_days": s.hold_days,
        }
        for s in signals
    ]
    json_path = f"results/divergence_{ts}.json"
    with open(json_path, "w") as f:
        json.dump(json_data, f, ensure_ascii=False, indent=2)
    txt_path = f"results/divergence_{ts}.txt"
    with open(txt_path, "w") as f:
        f.write(f"扫描时间: {ts}\n")
        f.write(f"模式: MACD背离\n")
        f.write(f"信号参数: 止损{signal_config.stop_loss:.0%} / 止盈{signal_config.take_profit:.0%} / 持仓{signal_config.hold_days}天\n")
        f.write(f"找到 {len(signals)} 个交易信号:\n\n")
        f.write(tabulate(table_data, headers=headers, tablefmt="simple"))
        f.write("\n")
    print(f"结果已保存到 {json_path} 和 {txt_path}")
    return signals


def run_fib(
    config: dict,
    signal_config: SignalConfig,
    top_n: int | None = None,
    symbols_override: list[str] | None = None,
) -> list[TradeSignal]:
    """斐波那契价格行为扫描（fib 模式）。不做市值过滤，所有币种在范围内。"""
    from scanner.fib_detector import detect_fib_setup

    fib_cfg = config.get("fib", {}) if isinstance(config.get("fib"), dict) else {}
    top_n = top_n or fib_cfg.get("top_n") or config.get("top_n", 20)

    fib_min_score = fib_cfg.get("min_score")
    if fib_min_score is not None and fib_min_score != signal_config.min_score:
        signal_config = replace(signal_config, min_score=fib_min_score)

    direction = fib_cfg.get("direction", "both")

    from scanner.trend_gate import ema_alignment
    gate_cfg = fib_cfg.get("trend_gate", {}) if isinstance(fib_cfg.get("trend_gate"), dict) else {}
    gate_enabled = gate_cfg.get("enabled", True)

    if symbols_override:
        symbols = symbols_override
        print(f"[1/3] 使用指定的 {len(symbols)} 个交易对")
    else:
        print("[1/3] 获取Binance U本位永续与现货交集列表...")
        symbols = fetch_futures_symbols()
        print(f"       共 {len(symbols)} 个合约交易对")
    if not symbols:
        print("没有找到交易对。")
        return []

    print(f"[2/3] 从Binance拉取4h K线（{len(symbols)}个交易对，约120天）...")
    klines = fetch_klines_batch(symbols, timeframe="4h", limit=720, delay=0.5)
    print(f"       成功获取 {len(klines)} 个交易对的K线")

    print("[3/3] 斐波价格行为检测中...")
    matches = []
    for symbol, df in klines.items():
        if gate_enabled:
            gate = ema_alignment(df, gate_cfg)
            if gate.allow == "none":
                continue
            sym_direction = "long_only" if gate.allow == "long" else "short_only"
        else:
            gate = None
            sym_direction = direction
        setup = detect_fib_setup(df, direction=sym_direction, cfg=fib_cfg)
        if not setup.matched:
            continue
        matches.append({
            "symbol": symbol,
            "price": float(df["close"].iloc[-1]),
            "drop_pct": 0,
            "volume_ratio": setup.volume_ratio,
            "window_days": 0,
            "score": setup.score,
            "signal_type": setup.signal_type,
            "mode": "fib",
            "atr": calculate_atr(df, period=signal_config.atr_period),
            "fib_entry": setup.entry_price,
            "fib_sl": setup.stop_loss_price,
            "fib_tp": setup.take_profit_price,
            "market_cap_m": 0,
            "score_breakdown": setup.breakdown,
            "trend_gate": (gate.detail if (gate_enabled and gate is not None) else None),
        })
    print(f"       斐波命中 {len(matches)} 个")
    if not matches:
        print("\n未找到符合条件的斐波形态。")
        return []

    ranked = rank_results(matches, top_n=top_n)

    if signal_config.confirmation:
        confirmed = []
        for m in ranked:
            conf_dir = "short" if m.get("signal_type") in ("斐波回调空", "结构突破空") else "long"
            result = confirm_signal(klines[m["symbol"]], conf_dir, signal_config.confirmation_min_pass)
            if result.passed:
                m["base_score"] = m["score"]
                m["confirm_bonus"] = result.bonus
                m["score"] = round(m["base_score"] + result.bonus, 4)
                confirmed.append(m)
        ranked = sorted(confirmed, key=lambda x: x["score"], reverse=True)

    if not ranked:
        print("\n确认层过滤后没有剩余信号。")
        return []

    signals = generate_signals(ranked, signal_config, klines_map=klines)
    print(f"[信号] 评分≥{signal_config.min_score} 过滤: {len(ranked)} -> {len(signals)} 个")
    if not signals:
        print("\n没有达到信号门槛的币种。")
        return []

    scan_id = save_scan(signals, mode="fib")
    print(f"\n[跟踪] 本次扫描ID: {scan_id}，已记录 {len(signals)} 个信号")

    table_data = []
    for i, s in enumerate(signals, 1):
        table_data.append([
            i, s.symbol, s.signal_type,
            f"{s.price:.4f}", f"{s.score:.2f}",
            f"{s.entry_price:.4f}",
            f"{s.stop_loss_price:.4f}" + (" [已收紧]" if s.sl_capped else ""),
            f"{s.take_profit_price:.4f}",
            s.hold_days,
        ])
    headers = ["排名", "币种", "类型", "价格", "评分", "入场价", "止损价", "止盈价", "持仓天数"]
    print(f"\n找到 {len(signals)} 个斐波信号:\n")
    print(tabulate(table_data, headers=headers, tablefmt="simple"))

    os.makedirs("results", exist_ok=True)
    ts = datetime.now().strftime("%Y-%m-%d_%H%M%S")
    json_path = f"results/fib_{ts}.json"
    with open(json_path, "w") as f:
        json.dump([{
            "symbol": s.symbol, "signal_type": s.signal_type,
            "price": s.price, "score": s.score,
            "entry_price": s.entry_price, "stop_loss_price": s.stop_loss_price,
            "take_profit_price": s.take_profit_price, "hold_days": s.hold_days,
        } for s in signals], f, ensure_ascii=False, indent=2)
    print(f"结果已保存到 {json_path}")
    return signals


def run_rebound(
    config: dict,
    signal_config: SignalConfig,
    top_n: int | None = None,
    symbols_override: list[str] | None = None,
) -> list[TradeSignal]:
    """4h 筑底反弹扫描（rebound）。逆势，只做多，不套趋势门。"""
    from scanner.rebound_detector import detect_rebound_setup

    rb_cfg = config.get("rebound", {}) if isinstance(config.get("rebound"), dict) else {}
    top_n = top_n or rb_cfg.get("top_n") or config.get("top_n", 20)
    # rebound 自有评分尺度（检测器默认门槛 0.6），不沿用 accumulation 的 0.84 默认。
    rb_min_score = rb_cfg.get("min_score", 0.6)
    if rb_min_score != signal_config.min_score:
        signal_config = replace(signal_config, min_score=rb_min_score)

    if symbols_override:
        symbols = symbols_override
        print(f"[1/3] 使用指定的 {len(symbols)} 个交易对")
    else:
        print("[1/3] 获取Binance U本位永续与现货交集列表...")
        symbols = fetch_futures_symbols()
        print(f"       共 {len(symbols)} 个合约交易对")
    if not symbols:
        print("没有找到交易对。")
        return []

    print(f"[2/3] 拉取 4h(720) 与 15m(1500) K线（{len(symbols)}个交易对）...")
    kl_4h = fetch_klines_batch(symbols, timeframe="4h", limit=720, delay=0.5)
    kl_15m = fetch_klines_batch(symbols, timeframe="15m", limit=1500, delay=0.5)
    print(f"       4h {len(kl_4h)} 个 / 15m {len(kl_15m)} 个")

    print("[3/3] 筑底反弹检测中...")
    matches = []
    for symbol, df4 in kl_4h.items():
        df15 = kl_15m.get(symbol)
        setup = detect_rebound_setup(df4, df15, cfg=rb_cfg)
        if not setup.matched:
            continue
        matches.append({
            "symbol": symbol,
            "price": float(df4["close"].iloc[-1]),
            "drop_pct": round(setup.drop_pct, 4),
            "volume_ratio": setup.climax_vol_ratio,
            "window_days": 0,
            "score": setup.score,
            "signal_type": "筑底反弹",
            "mode": "rebound",
            "atr": calculate_atr(df4, period=signal_config.atr_period),
            "fib_entry": setup.entry_price,
            "fib_sl": setup.stop_loss_price,
            "fib_tp": setup.take_profit_price,
            "market_cap_m": 0,
            "score_breakdown": setup.breakdown,
        })
    print(f"       筑底反弹命中 {len(matches)} 个")
    if not matches:
        print("\n未找到符合条件的筑底反弹形态。")
        return []

    ranked = rank_results(matches, top_n=top_n)

    signals = generate_signals(ranked, signal_config, klines_map=kl_4h)
    print(f"[信号] 评分≥{signal_config.min_score} 过滤: {len(ranked)} -> {len(signals)} 个")
    if not signals:
        print("\n没有达到信号门槛的币种。")
        return []

    scan_id = save_scan(signals, mode="rebound")
    print(f"\n[跟踪] 本次扫描ID: {scan_id}，已记录 {len(signals)} 个信号")

    table_data = []
    for i, s in enumerate(signals, 1):
        table_data.append([
            i, s.symbol, s.signal_type,
            f"{s.price:.4f}", f"{s.score:.2f}",
            f"{s.entry_price:.4f}",
            f"{s.stop_loss_price:.4f}" + (" [已收紧]" if s.sl_capped else ""),
            f"{s.take_profit_price:.4f}",
            s.hold_days,
        ])
    headers = ["排名", "币种", "类型", "价格", "评分", "入场价", "止损价", "止盈价", "持仓天数"]
    print(f"\n找到 {len(signals)} 个筑底反弹信号:\n")
    print(tabulate(table_data, headers=headers, tablefmt="simple"))

    os.makedirs("results", exist_ok=True)
    ts = datetime.now().strftime("%Y-%m-%d_%H%M%S")
    json_path = f"results/rebound_{ts}.json"
    with open(json_path, "w") as f:
        json.dump([{
            "symbol": s.symbol, "signal_type": s.signal_type,
            "price": s.price, "score": s.score,
            "entry_price": s.entry_price, "stop_loss_price": s.stop_loss_price,
            "take_profit_price": s.take_profit_price, "hold_days": s.hold_days,
        } for s in signals], f, ensure_ascii=False, indent=2)
    print(f"结果已保存到 {json_path}")
    return signals


def show_tracking():
    """显示所有跟踪中的币种"""
    tracked = get_tracked_symbols()
    if not tracked:
        print("还没有跟踪数据，先运行一次扫描。")
        return
    table_data = []
    for t in tracked:
        price_change = ""
        if t["first_price"] and t["last_price"] and t["times"] > 1:
            pct = (t["last_price"] - t["first_price"]) / t["first_price"] * 100
            price_change = f"{pct:+.1f}%"
        table_data.append([
            t["symbol"],
            t["times"],
            f"{t['last_price']:.4f}" if t["last_price"] else "-",
            price_change,
            t["last_seen"],
        ])
    headers = ["币种", "命中次数", "最新价格", "价格变化", "最后出现"]
    print(tabulate(table_data, headers=headers, tablefmt="simple"))


def show_history(symbol: str):
    """显示某币种的历史记录"""
    records = get_history(symbol, limit=20)
    if not records:
        print(f"没有 {symbol} 的跟踪记录。")
        return
    table_data = []
    for r in records:
        table_data.append([
            r["scan_time"],
            f"{r['price']:.4f}",
            f"{r['drop_pct'] * 100:.1f}%",
            f"{r['volume_ratio']:.2f}",
            r["window_days"],
            f"{r['score']:.2f}",
        ])
    headers = ["扫描时间", "价格", "跌幅", "缩量比", "天数", "评分"]
    print(f"{symbol} 历史记录:\n")
    print(tabulate(table_data, headers=headers, tablefmt="simple"))


def run_backtest_cli(
    config: dict,
    signal_config: SignalConfig,
    days: int,
    mode: str = "fib",
    symbols_override: list[str] | None = None,
    verify_signal: bool = False,
):
    """运行回测：拉取历史K线，滑动窗口检测，统计收益。

    Args:
        mode: divergence | fib | rebound
    """
    from scanner.backtest import (
        run_backtest,
        compute_stats,
        format_stats,
        compute_signal_verification_splits,
        format_signal_verification,
        VALID_MODES,
    )

    if mode not in VALID_MODES:
        print(f"未知模式: {mode}, 可选: {VALID_MODES}")
        return

    fetch_days = days

    # Step 1: 获取交易对列表
    if symbols_override:
        symbols = symbols_override
        print(f"[1/3] 使用指定的 {len(symbols)} 个交易对")
    else:
        print(f"[1/3] 获取Binance U本位永续与现货交集列表...")
        symbols = fetch_futures_symbols()
        print(f"       共 {len(symbols)} 个合约交易对")

    if not symbols:
        print("没有找到交易对。")
        return

    # Step 2: 拉取历史K线
    if mode in ("fib", "rebound"):
        bars = min(days * 6, 1500)  # 4h：每天 6 根，Binance fetch_ohlcv 单次上限 1500
        print(f"[2/3] 从Binance拉取 4h K线（约{days}天≈{bars}根，{len(symbols)}个交易对）...")
        klines = fetch_klines_batch(symbols, timeframe="4h", limit=bars, delay=0.5)
    else:
        print(f"[2/3] 从Binance拉取 {fetch_days} 天K线数据({len(symbols)}个交易对)...")
        klines = fetch_klines_batch(symbols, days=fetch_days, delay=0.5)
    print(f"       成功获取 {len(klines)} 个交易对的K线")

    # Step 3: 回测
    print(f"[3/3] 滑动窗口回扫中 (mode={mode})...")
    hits = run_backtest(klines, config, mode=mode)
    print(f"       总命中 {len(hits)} 次形态")

    if not hits:
        print(f"\n历史数据中未检测到 {mode} 模式的形态。")
        return

    stats = compute_stats(hits)
    output = format_stats(stats)
    print(f"\n{output}")

    if verify_signal:
        period = f"{signal_config.hold_days}d"
        sv = compute_signal_verification_splits(
            hits,
            min_score=signal_config.min_score,
            period=period,
        )
        print("\n" + format_signal_verification(sv))

    # 保存结果
    os.makedirs("results", exist_ok=True)
    ts = datetime.now().strftime("%Y-%m-%d_%H%M%S")

    json_path = f"results/backtest_{mode}_{ts}.json"
    json_data = {
        "mode": mode,
        "days": days,
        "stats": stats,
        "hits": [
            {
                "symbol": h.symbol,
                "detect_date": h.detect_date,
                "window_days": h.window_days,
                "drop_pct": h.drop_pct,
                "volume_ratio": h.volume_ratio,
                "score": h.score,
                "returns": h.returns,
                "mode": h.mode,
                "extras": h.extras,
            }
            for h in hits
        ],
    }
    with open(json_path, "w") as f:
        json.dump(json_data, f, ensure_ascii=False, indent=2)

    txt_path = f"results/backtest_{mode}_{ts}.txt"
    with open(txt_path, "w") as f:
        f.write(f"回测时间: {ts}\n")
        f.write(f"模式: {mode}\n")
        f.write(f"历史天数: {days}\n")
        f.write(f"币种数: {len(klines)}\n\n")
        f.write(output)
        f.write("\n")

    print(f"结果已保存到 {json_path} 和 {txt_path}")


def run_serve(
    config: dict,
    signal_config: SignalConfig,
    trading_config: TradingConfig,
    schedule_config: ScheduleConfig,
    portfolio_config: dict | None = None,
) -> None:
    """常驻模式：APScheduler 定时扫描 + 生成晨报 + 钉钉推送（只推荐，不下单）。

    trading_config 仅为兼容保留，不再用于下单（直连币安下单链路已移除）。
    """
    import logging
    import signal
    from apscheduler.schedulers.blocking import BlockingScheduler

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
        handlers=[
            logging.FileHandler("logs/trader.log"),
            logging.StreamHandler(),
        ],
    )
    logger = logging.getLogger("serve")
    os.makedirs("logs", exist_ok=True)

    # 容器默认 UTC，APScheduler 按系统时区解释 cron 表达式。
    # 显式注入本地时区保证 scan_time=08:10 指北京时间 08:10，而非 UTC 08:10（=北京 16:10）。
    try:
        from zoneinfo import ZoneInfo
        scheduler = BlockingScheduler(timezone=ZoneInfo("Asia/Shanghai"))
    except Exception:
        scheduler = BlockingScheduler()

    # 定时扫描任务
    from datetime import datetime, timedelta
    hour, minute = map(int, schedule_config.scan_time.split(":"))

    def _scan_all_modes() -> None:
        """跑 fib + divergence + rebound 三个模式扫描，结果入库供晨报展示。

        所有模式只产出推荐，不下单。accumulation 已下线删除。
        """
        for name, fn in (("fib", run_fib), ("divergence", run_divergence), ("rebound", run_rebound)):
            try:
                fn(config, signal_config)
            except Exception as e:
                logger.error("%s 扫描异常: %s", name, e)

    def _generate_digest_safe() -> None:
        """扫描后生成晨报。失败不影响主流程。"""
        try:
            from cli.digest import write_digest
            path = write_digest()
            logger.info("[digest] 已生成: %s", path)
        except Exception as e:
            logger.error("digest 生成失败: %s", e)

    def _push_dingtalk_safe() -> None:
        """把当日晨报推送到钉钉群机器人。失败/未配置都不影响主流程。"""
        try:
            from pathlib import Path
            from alerts.dingtalk import send_markdown
            date = datetime.now().strftime("%Y-%m-%d")
            digest_file = Path("digests") / f"{date}.md"
            if not digest_file.exists():
                logger.warning("[dingtalk] 晨报文件 %s 不存在，跳过推送", digest_file)
                return
            text = digest_file.read_text(encoding="utf-8")
            ok = send_markdown(f"Coin Quant 晨报 {date}", text)
            logger.info(
                "[dingtalk] 晨报推送%s", "成功" if ok else "跳过（未配置 webhook）或失败"
            )
        except Exception as e:
            logger.error("[dingtalk] 推送异常: %s", e)

    def startup_scan():
        """容器启动立即跑：扫描 + 生成晨报（启动不推送，避免重启刷屏）。"""
        logger.info("=== 启动扫描开始（fib + divergence + rebound，只推荐）===")
        _scan_all_modes()
        _generate_digest_safe()
        logger.info("=== 启动扫描结束 ===")

    def daily_scan():
        """每 4h cron 触发：扫描全模式 → 生成晨报 → 推送钉钉（只推荐，不下单）。"""
        logger.info("=== 定时扫描开始（fib + divergence + rebound + 晨报 + 钉钉）===")
        _scan_all_modes()
        _generate_digest_safe()
        _push_dingtalk_safe()
        logger.info("=== 定时扫描结束 ===")

    # 启动时立即跑一次（避免进程在收盘后启动导致当天扫描被跳过）
    scheduler.add_job(startup_scan, "date",
                      run_date=datetime.now() + timedelta(seconds=10),
                      id="startup_scan")
    scheduler.add_job(daily_scan, "cron",
                      hour=schedule_config.scan_cron_hours, minute=minute,
                      id="daily_scan")
    logger.info("定时扫描已注册: 启动后10秒执行一次，之后每 4h (%s) 第 %d 分扫描+晨报+钉钉",
                schedule_config.scan_cron_hours, minute)

    # 信号生命周期刷新任务（每 5 分钟）
    def scheduled_lifecycle():
        try:
            from scanner.lifecycle import refresh_signal_prices, check_lifecycle_transitions, expire_stale_signals
            from scanner.kline import fetch_ticker_price
            updated = refresh_signal_prices(fetch_ticker_price)
            transitions = check_lifecycle_transitions()
            expired = expire_stale_signals(hold_days=signal_config.hold_days)
            if updated or any(transitions.values()) or expired:
                logger.info("[lifecycle] 刷新 %d 个, 转换 %s, 过期 %d 个", updated, transitions, expired)
        except Exception as e:
            logger.error("lifecycle 刷新异常: %s", e)

    scheduler.add_job(scheduled_lifecycle, "interval", minutes=5, id="lifecycle_refresh")
    logger.info("信号生命周期刷新已注册: 每 5 分钟")

    if portfolio_config and portfolio_config.get("enabled"):
        scheduler.add_job(run_portfolio_rebalance, "cron",
            day_of_week="mon", hour=8, minute=0,
            args=[portfolio_config], id="portfolio_rebalance")
        logger.info("组合再平衡已注册: 每周一 08:00")

    print(f"[serve] 常驻模式启动 — 扫描时间: {schedule_config.scan_time}（只推荐 + 钉钉推送，不下单）")
    print("[serve] 按 Ctrl+C 退出")

    try:
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):
        logger.info("常驻模式退出")


def run_stats(json_only: bool = False) -> None:
    """输出信号成功率统计。"""
    trades = get_closed_trades()
    if not trades:
        print("暂无已关仓交易数据。")
        return

    overall = compute_stats(trades)
    by_mode = compute_stats_by_mode(trades)
    by_score = compute_stats_by_score_tier(trades)
    by_month = compute_stats_by_month(trades)

    if not json_only:
        print(format_stats_report(overall, by_mode, by_score, by_month))

    path = export_stats_json(overall, by_mode, by_score, by_month, trades=trades)
    print(f"\n[导出] {path}")


def run_optimize_cli(
    config: dict,
    signal_config: SignalConfig,
    days: int = 180,
    symbols_override: list[str] | None = None,
    mode: str = "fib",
) -> None:
    """运行 Optuna 参数优化（仅 fib），基于回测数据搜索最优参数后写入 fib_optimized.json。"""
    if mode != "fib":
        print(f"[optimize] 仅支持 fib 模式参数优化（当前 mode={mode}）。")
        return

    # 1. 获取交易对 + K线
    if symbols_override:
        symbols = symbols_override
        print(f"[optimize] 使用指定的 {len(symbols)} 个交易对")
    else:
        print("[optimize] 获取交易对列表...")
        symbols = fetch_futures_symbols()
        print(f"[optimize] 共 {len(symbols)} 个合约交易对")

    if not symbols:
        print("[optimize] 没有找到交易对，退出。")
        return

    if mode == "fib":
        bars = min(days * 6, 1500)  # 4h：每天 6 根，Binance fetch_ohlcv 单次上限 1500
        print(f"[optimize] 拉取 4h K线（约{days}天≈{bars}根）...")
        klines = fetch_klines_batch(symbols, timeframe="4h", limit=bars, delay=0.5)
    else:
        print(f"[optimize] 拉取 {days} 天K线数据...")
        klines = fetch_klines_batch(symbols, days=days, delay=0.5)
    print(f"[optimize] 成功获取 {len(klines)} 个交易对的K线")

    # fib 模式分支
    if mode == "fib":
        from scanner.backtest import run_backtest, MODE_FIB, compute_stats, format_stats
        from scanner.optimize.fib_optimizer import (
            optimize_fib_params, save_fib_params, is_healthy)
        hits = run_backtest(klines, config, mode=MODE_FIB)
        print(f"[optimize] fib 总命中 {len(hits)} 次形态")
        if not hits:
            print("[optimize] 无 fib 命中，退出。")
            return
        print(f"\n[optimize] fib 基准回测:\n{format_stats(compute_stats(hits))}")
        print("\n[optimize] 开始 fib Optuna 搜索（n_trials=200）...")
        p = optimize_fib_params(hits, n_trials=200)
        print("\n[optimize] ===== fib 最优参数 =====")
        print(f"  权重 pa/fib/vol/struct = {p.w_pa:.3f}/{p.w_fib:.3f}/{p.w_vol:.3f}/{p.w_struct:.3f}")
        print(f"  黄金区 = [{p.golden_zone_lo:.3f}, {p.golden_zone_hi:.3f}]  量比阈值 = {p.volume_spike_ratio:.2f}")
        print(f"  形态乘子 = {p.pattern_mult}")
        print(f"  类型乘子 = {p.type_mult}")
        print(f"  min_score = {p.min_score:.3f}")
        print(f"  训练胜率 = {p.train_win_rate:.1%}  验证胜率 = {p.val_win_rate:.1%}"
              f"  验证平均收益 = {p.val_mean_return:+.2%}  合格样本 = {p.n_qualified}")
        if not is_healthy(p):
            print("\n[optimize] ⚠ 验证集不达标（合格样本不足或样本外期望收益<=0），"
                  "判为过拟合，拒绝写入，保留现有参数/回退默认。")
            print("[optimize] 建议：拉长回测窗口（--days 更大）攒够样本后重跑。")
            return
        path = save_fib_params(p)
        print(f"\n[optimize] 验收通过，已写入 {path}")
        return


def run_retrain_cli() -> None:
    """收集信号反馈并重训练 ML 模型。"""
    from scanner.optimize.feedback import ensure_outcomes_table
    from scanner.optimize.retrain import run_retrain

    print("[retrain] 确保 signal_outcomes 表存在...")
    ensure_outcomes_table()
    print("[retrain] 开始重训练...")
    report = run_retrain()

    print("\n[retrain] ===== 重训练报告 =====")
    print(f"  时间:         {report.timestamp}")
    print(f"  样本数:       {report.samples_used}")
    print(f"  新模型准确率: {report.new_accuracy:.4f}")
    if report.old_accuracy is not None:
        print(f"  旧模型准确率: {report.old_accuracy:.4f}")
    else:
        print(f"  旧模型准确率: (无旧模型)")
    print(f"  是否提升:     {'是' if report.improved else '否'}")
    if report.model_path:
        print(f"  模型路径:     {report.model_path}")
    if report.report_path:
        print(f"  报告路径:     {report.report_path}")
    if report.samples_used < 100:
        print(f"\n[retrain] 样本数不足（{report.samples_used}/100），尚未训练模型。")
        print("[retrain] 请先运行扫描积累信号，待 return_7d 回填后再重训练。")


def run_optimize_report_cli(mode: str = "fib") -> None:
    """查看当前最优参数和模型表现。"""
    from scanner.optimize.fib_optimizer import load_fib_params
    p = load_fib_params()
    if p is None:
        print("[optimize] 尚未运行过 optimize run --mode fib，无 fib_optimized.json。")
    else:
        print("===== fib 最优参数 =====")
        print(f"  权重 pa/fib/vol/struct = {p.w_pa:.3f}/{p.w_fib:.3f}/{p.w_vol:.3f}/{p.w_struct:.3f}")
        print(f"  黄金区 = [{p.golden_zone_lo:.3f}, {p.golden_zone_hi:.3f}]")
        print(f"  量比阈值 = {p.volume_spike_ratio:.2f}  min_score = {p.min_score:.3f}")
        print(f"  形态乘子 = {p.pattern_mult}")
        print(f"  类型乘子 = {p.type_mult}")
        print(f"  验证胜率 = {p.val_win_rate:.1%}  验证平均收益 = {p.val_mean_return:+.2%}")

    from scanner.optimize.ml_filter import load_latest_model

    print("\n[report] ===== ML 模型状态 =====")
    model_info = load_latest_model()
    if model_info is None:
        print("  尚未运行过 --retrain，models 目录中没有训练好的模型。")
    else:
        print(f"  训练时间:   {model_info.trained_at}")
        print(f"  样本数:     {model_info.sample_count}")
        print(f"  验证准确率: {model_info.validation_accuracy:.4f}")
        print(f"  特征数量:   {len(model_info.feature_names)}")


def run_portfolio_status(portfolio_config: dict) -> None:
    """查看组合最新状态：权重 + NAV。"""
    from portfolio.store import query_latest_weights, query_nav_history

    weights = query_latest_weights()
    nav_history = query_nav_history(limit=1)
    nav = nav_history[0]["nav"] if nav_history else None

    if not weights:
        print("[portfolio] 暂无组合权重数据，请先运行 portfolio rebalance")
        return

    table_data = [[sid, f"{w:.4f}"] for sid, w in sorted(weights.items())]
    headers = ["Strategy", "Weight"]
    nav_str = f"{nav:.4f}" if nav is not None else "N/A"
    print(f"\n[portfolio] 组合权重 (NAV={nav_str}):\n")
    print(tabulate(table_data, headers=headers, tablefmt="simple"))


def run_portfolio_rebalance(portfolio_config: dict) -> None:
    """重新计算组合权重并保存。"""
    if not portfolio_config.get("enabled"):
        print("[portfolio] 组合管理未启用（portfolio.enabled=false）")
        return

    from scanner.tracker import get_closed_trades
    from portfolio.tracker import compute_strategy_stats
    from portfolio.allocator import optimize_weights
    from portfolio.models import StrategyResult
    from portfolio.store import save_weights

    trades = get_closed_trades()
    if not trades:
        print("[portfolio] 暂无已关仓交易数据，无法计算权重")
        return

    # 按模式分组计算日收益
    returns_by_mode: dict[str, list[float]] = {}
    for t in trades:
        mode = t.get("mode", "fib") or "fib"
        ret = t.get("return_pct", 0.0) or 0.0
        returns_by_mode.setdefault(mode, []).append(ret)

    strategies = []
    for mode, rets in returns_by_mode.items():
        stats = compute_strategy_stats(mode, rets)
        strategies.append(StrategyResult(
            strategy_id=mode,
            sharpe=stats["sharpe"],
            win_rate=stats["win_rate"],
            max_drawdown=stats["max_drawdown"],
            daily_returns=rets,
        ))

    max_weight = portfolio_config.get("max_strategy_weight", 0.5)
    min_weight = portfolio_config.get("min_strategy_weight", 0.05)
    weights = optimize_weights(strategies, max_weight=max_weight, min_weight=min_weight)

    if not weights:
        print("[portfolio] 权重优化失败，无可用数据")
        return

    save_weights(weights)
    table_data = [[sid, f"{w:.4f}"] for sid, w in sorted(weights.items())]
    headers = ["Strategy", "Weight"]
    print("\n[portfolio] 组合再平衡完成:\n")
    print(tabulate(table_data, headers=headers, tablefmt="simple"))


def run_portfolio_report(portfolio_config: dict) -> None:
    """生成组合绩效 HTML 报告。"""
    from scanner.tracker import get_closed_trades
    from portfolio.tracker import generate_portfolio_report
    from portfolio.store import query_latest_weights

    trades = get_closed_trades()
    if not trades:
        print("[portfolio] 暂无已关仓交易数据")
        return

    returns_by_mode: dict[str, list[float]] = {}
    for t in trades:
        mode = t.get("mode", "fib") or "fib"
        ret = t.get("return_pct", 0.0) or 0.0
        returns_by_mode.setdefault(mode, []).append(ret)

    weights = query_latest_weights()
    if not weights:
        # 等权回退
        n = len(returns_by_mode)
        weights = {k: 1.0 / n for k in returns_by_mode} if n > 0 else {}

    os.makedirs("results", exist_ok=True)
    ts = datetime.now().strftime("%Y-%m-%d_%H%M%S")
    output_path = f"results/portfolio_report_{ts}.html"
    generate_portfolio_report(returns_by_mode, weights, output_path)
    print(f"[portfolio] 绩效报告已生成: {output_path}")


def _build_legacy_argv(args: argparse.Namespace) -> list[str]:
    """将旧 flag 风格参数转换为新子命令 argv。"""
    argv = ["--config", args.config]

    if args.optimize:
        argv += ["optimize", "run", "--days", str(args.days)]
        if args.symbols:
            argv += ["--symbols"] + args.symbols
        return argv
    if args.retrain:
        return argv + ["retrain"]
    if args.optimize_report:
        return argv + ["optimize", "report"]
    if args.serve:
        return argv + ["serve"]
    if args.stats:
        cmd = argv + ["stats"]
        if args.json_only:
            cmd.append("--json-only")
        return cmd
    if args.track:
        return argv + ["track"]
    if args.history:
        return argv + ["history", args.history]
    if args.backtest:
        bt_mode = args.mode or "fib"
        cmd = argv + ["backtest", "--mode", bt_mode, "--days", str(args.days)]
        if args.symbols:
            cmd += ["--symbols"] + args.symbols
        if args.verify_signal:
            cmd.append("--verify-signal")
        return cmd

    # scan mode (default)
    scan_mode = args.mode or "divergence"
    cmd = argv + ["scan", "--mode", scan_mode]
    if args.top:
        cmd += ["--top", str(args.top)]
    if args.symbols:
        cmd += ["--symbols"] + args.symbols
    if args.no_confirm:
        cmd.append("--no-confirm")
    return cmd


def run_levels_cli(symbol: str) -> None:
    """打印单个交易对的关键点位（日线 + 4h 支撑/阻力/趋势/波动率）。"""
    from scanner.levels import fetch_levels

    if "/" not in symbol:
        symbol = f"{symbol.upper()}/USDT"

    r = fetch_levels(symbol)
    if r is None:
        print(f"[错误] 无法获取 {symbol} 的 K 线数据（合约不存在或网络异常）")
        return

    vol_warn = "  ⚠️ 高波动" if r.atr_pct > 50 else ""
    print(f"\n📈 {r.symbol} 关键点位（日线 + 4h）")
    print(f"   现价 {r.last_price:g}   趋势 {r.trend}")
    print(f"   日线 EMA20 {r.ema20_d:g}  EMA50 {r.ema50_d:g}  "
          f"RSI {r.rsi_d:.0f}  ATR {r.atr_d:g} ({r.atr_pct:.0f}%){vol_warn}")
    print(f"   4h   EMA20 {r.ema20_4h:g}  RSI {r.rsi_4h:.0f}")
    print(f"   近30日  高 {r.swing_high_30d:g}  低 {r.swing_low_30d:g}")
    print()
    print("   🔺 阻力位（由近及远）")
    for lv in r.resistances:
        print(f"      {lv:g}   (+{(lv / r.last_price - 1) * 100:.1f}%)")
    print(f"   ──────── 现价 {r.last_price:g} ────────")
    print("   🔻 支撑位（由近及远）")
    for lv in r.supports:
        print(f"      {lv:g}   ({(lv / r.last_price - 1) * 100:.1f}%)")
    print()


def run_positioning_cli(symbol: str) -> None:
    """打印单个永续的大户多空比 / 持仓结构（聪明钱方向替代）。

    代理已在 load_config 注入 kline 单例，此处直接拉取即可。
    """
    from scanner.positioning import fetch_positioning

    if "/" not in symbol:
        symbol = f"{symbol.upper()}/USDT"

    r = fetch_positioning(symbol)
    if r is None:
        print(f"[错误] 无法获取 {symbol} 的持仓数据（合约不存在或网络异常）")
        return

    bias_icon = {"偏多": "🟢", "偏空": "🔴", "中性": "⚪"}.get(r.bias, "")
    print(f"\n📊 {r.symbol} 持仓结构（大户多空比 / 聪明钱方向）")
    print(f"   现价 {r.mark_price:g}   24h {r.price_change_pct:+.1f}%   "
          f"资金费率 {r.funding_rate * 100:+.4f}%")
    print("   " + "─" * 40)
    print(f"   大户持仓多空比   {r.top_position_ls:>6.2f}   → {r.bias} {bias_icon}")
    print(f"   大户账户多空比   {r.top_account_ls:>6.2f}")
    print(f"   散户账户多空比   {r.global_account_ls:>6.2f}")
    print(f"   主动买卖比       {r.taker_buy_sell:>6.2f}   ({'买盘占优' if r.taker_buy_sell > 1 else '卖盘占优'})")
    print(f"   持仓量(OI) 变化  {r.oi_change_pct:>+6.1f}%")
    print(f"   持仓结构         {r.structure}")
    print(f"\n💡 {r.summary}\n")


def main():
    import sys

    # 检测是否使用了新子命令格式
    known_subcommands = {"scan", "backtest", "track", "history", "serve", "stats", "optimize", "retrain", "portfolio", "digest", "positioning", "levels", "onchain-signal"}
    if len(sys.argv) > 1 and sys.argv[1] in known_subcommands:
        from cli import main as cli_main
        cli_main(sys.argv[1:])
        return

    # 兼容旧 flag 格式 — 解析后转换为新子命令
    parser = argparse.ArgumentParser(description="币种形态筛选器（旧命令格式，建议使用子命令：coin scan / coin backtest / ...）")
    # default=None: 让 _build_legacy_argv 区分"用户未传 --mode"与"显式传了"。
    # scan 路径默认补 divergence,backtest 路径默认补 fib。
    parser.add_argument("--mode", choices=["divergence", "fib", "rebound"], default=None)
    parser.add_argument("--top", type=int)
    parser.add_argument("--config", default="config.yaml")
    parser.add_argument("--symbols", nargs="+")
    parser.add_argument("--track", action="store_true")
    parser.add_argument("--history", type=str)
    parser.add_argument("--backtest", action="store_true")
    parser.add_argument("--verify-signal", action="store_true")
    parser.add_argument("--days", type=int, default=180)
    parser.add_argument("--no-confirm", action="store_true")
    parser.add_argument("--serve", action="store_true")
    parser.add_argument("--stats", action="store_true")
    parser.add_argument("--json-only", action="store_true")
    parser.add_argument("--optimize", action="store_true")
    parser.add_argument("--retrain", action="store_true")
    parser.add_argument("--optimize-report", action="store_true")
    args = parser.parse_args()

    new_argv = _build_legacy_argv(args)
    print(f"[提示] 旧命令格式仍可用，推荐使用: python main.py {' '.join(new_argv[2:])}")

    from cli import main as cli_main
    cli_main(new_argv)


if __name__ == "__main__":
    main()
