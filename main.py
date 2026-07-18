import argparse
import json
import os

from dotenv import load_dotenv

load_dotenv()

from dataclasses import dataclass, replace
from datetime import datetime

import yaml
from tabulate import tabulate

from scanner.kline import (
    fetch_futures_symbols,
    fetch_klines,
    fetch_klines_batch,
    set_proxy as set_kline_proxy,
)
from scanner.scorer import rank_results
from scanner.signal import SignalConfig, TradeSignal, generate_signals, calculate_atr
from scanner.tracker import save_scan, get_tracked_symbols, get_history, get_closed_trades
from scanner.stats import (
    compute_stats,
    compute_stats_by_mode,
    compute_stats_by_score_tier,
    compute_stats_by_month,
    format_stats_report,
    export_stats_json,
)


@dataclass
class ScheduleConfig:
    scan_time: str = "08:00"          # 提供 minute（分钟对齐收盘后）
    monitor_interval: int = 60
    scan_cron_hours: str = "0,4,8,12,16,20"  # smc(4h) + 晨报触发时刻
    e0v1e_cron_hours: str = "*"       # e0v1e 跑 1h 周期，需逐小时扫描


def load_config(
    path: str = "config.yaml",
) -> tuple[dict, SignalConfig, ScheduleConfig, dict]:
    with open(path) as f:
        raw = yaml.safe_load(f)
    proxy = (raw.get("proxy") or {}).get("https", "")
    if proxy:
        set_kline_proxy(proxy)
        print(f"[代理] 使用 {proxy}")
    sig = raw.get("signal", {})
    signal_config = SignalConfig(
        min_score=sig.get("min_score", 0.0),
        max_score=sig.get("max_score"),
        hold_days=sig.get("hold_days", 3),
        stop_loss=sig.get("stop_loss", 0.05),
        take_profit=sig.get("take_profit", 0.08),
        atr_period=sig.get("atr_period", 14),
        atr_sl_multiplier=sig.get("atr_sl_multiplier", 2.0),
        atr_tp_multiplier=sig.get("atr_tp_multiplier", 3.0),
        max_stop_loss=sig.get("max_stop_loss", 0.05),
    )
    scanner_cfg = dict(raw.get("scanner", {}))
    for key in ("e0v1e", "smc", "btc_gate"):
        if key in raw:
            scanner_cfg[key] = raw[key]

    s = raw.get("schedule", {})
    schedule_config = ScheduleConfig(
        scan_time=s.get("scan_time", "08:00"),
        monitor_interval=s.get("monitor_interval", 60),
        scan_cron_hours=s.get("scan_cron_hours", "0,4,8,12,16,20"),
        e0v1e_cron_hours=str(s.get("e0v1e_cron_hours", "*")),
    )

    portfolio_cfg = dict(raw.get("portfolio", {}))
    if "enabled" not in portfolio_cfg:
        portfolio_cfg["enabled"] = False

    return scanner_cfg, signal_config, schedule_config, portfolio_cfg


# ─── 扫描公共流程 ────────────────────────────────────────────────────────

def _resolve_symbols(symbols_override: list[str] | None) -> list[str]:
    if symbols_override:
        print(f"[1/3] 使用指定的 {len(symbols_override)} 个交易对")
        return symbols_override
    print("[1/3] 获取Binance U本位永续与现货交集列表...")
    symbols = fetch_futures_symbols()
    print(f"       共 {len(symbols)} 个合约交易对")
    return symbols


def _fetch_btc_gate(config: dict) -> "object":
    """拉取 BTC 4h K 线并计算全局保护门。"""
    from scanner.btc_gate import btc_gate

    gate_cfg = config.get("btc_gate") or {}
    btc_df = fetch_klines("BTC/USDT", timeframe="4h", limit=200)
    gate = btc_gate(btc_df, gate_cfg)
    print(f"[BTC门] 放行方向: {gate.allow}  {gate.detail}")
    return gate


def _output_signals(
    signals: list[TradeSignal], mode: str, signal_config: SignalConfig, extra_note: str = "",
) -> None:
    """打印交易建议表格并落盘 results/{mode}_{ts}.json/.txt。"""
    scan_id = save_scan(signals, mode=mode)
    print(f"\n[跟踪] 本次扫描ID: {scan_id}，已记录 {len(signals)} 个信号")

    table_data = []
    for i, s in enumerate(signals, 1):
        table_data.append([
            i, s.symbol, s.signal_type,
            f"{s.price:.4f}", f"{s.score:.2f}",
            f"{s.entry_price:.4f}",
            f"{s.stop_loss_price:.4f}" + (" [已收紧]" if s.sl_capped else ""),
            f"{s.take_profit_price:.4f}",
        ])
    headers = ["排名", "币种", "类型", "价格", "评分", "入场价", "止损价", "止盈价"]
    print(f"\n找到 {len(signals)} 个 {mode} 信号:\n")
    print(tabulate(table_data, headers=headers, tablefmt="simple"))
    if extra_note:
        print(f"\n{extra_note}")

    os.makedirs("results", exist_ok=True)
    ts = datetime.now().strftime("%Y-%m-%d_%H%M%S")
    json_path = f"results/{mode}_{ts}.json"
    with open(json_path, "w") as f:
        json.dump([{
            "symbol": s.symbol, "signal_type": s.signal_type,
            "price": s.price, "score": s.score,
            "entry_price": s.entry_price, "stop_loss_price": s.stop_loss_price,
            "take_profit_price": s.take_profit_price,
        } for s in signals], f, ensure_ascii=False, indent=2)
    txt_path = f"results/{mode}_{ts}.txt"
    with open(txt_path, "w") as f:
        f.write(f"扫描时间: {ts}\n模式: {mode}\n")
        if extra_note:
            f.write(extra_note + "\n")
        f.write(f"找到 {len(signals)} 个交易信号:\n\n")
        f.write(tabulate(table_data, headers=headers, tablefmt="simple"))
        f.write("\n")
    print(f"结果已保存到 {json_path} 和 {txt_path}")


# ─── e0v1e 扫描 ──────────────────────────────────────────────────────────

def run_e0v1e(
    config: dict,
    signal_config: SignalConfig,
    top_n: int | None = None,
    symbols_override: list[str] | None = None,
) -> list[TradeSignal]:
    """E0V1E 均值回归扫描（5m，只做多）。

    来源: ssssi/freqtrade_strs 的 E0V1E 策略。出场为动态规则
    （fastk 获利了结 + 跟踪止盈），表格中的止盈价仅为参考位。
    """
    from scanner.e0v1e_detector import DEFAULT_CFG, detect_e0v1e

    e_cfg = {**DEFAULT_CFG, **(config.get("e0v1e") or {})}
    top_n = top_n or e_cfg.get("top_n") or config.get("top_n", 20)
    signal_config = replace(
        signal_config,
        min_score=e_cfg.get("min_score", 0.0),
        hold_days=int(e_cfg.get("hold_days", 1)),
    )

    gate = _fetch_btc_gate(config)
    if gate.allow in ("short", "none"):
        print("[e0v1e] BTC 全局保护触发（禁多），本轮不产出多头信号。")
        return []

    symbols = _resolve_symbols(symbols_override)
    if not symbols:
        print("没有找到交易对。")
        return []

    timeframe = e_cfg.get("timeframe", "1h")
    scan_bars = int(e_cfg.get("scan_bars", 500))
    print(f"[2/3] 拉取 {timeframe} K线（{len(symbols)}个交易对，{scan_bars}根）...")
    klines = fetch_klines_batch(symbols, timeframe=timeframe, limit=scan_bars, delay=0.5)
    print(f"       成功获取 {len(klines)} 个交易对的K线")

    print("[3/3] E0V1E 超卖回归检测中...")
    matches = []
    for symbol, df in klines.items():
        res = detect_e0v1e(df, cfg=e_cfg)
        if not res.matched:
            continue
        matches.append({
            "symbol": symbol,
            "price": float(df["close"].iloc[-1]),
            "drop_pct": 0,
            "volume_ratio": 0,
            "window_days": 0,
            "score": res.score,
            "signal_type": f"超卖反弹·{res.tag.split()[0]}",
            "mode": "e0v1e",
            "atr": calculate_atr(df, period=signal_config.atr_period),
            "preset_entry": res.entry_price,
            "preset_sl": res.stop_loss_price,
            "preset_tp": res.take_profit_price,
            "score_breakdown": res.breakdown,
        })
    print(f"       E0V1E 命中 {len(matches)} 个")
    if not matches:
        print("\n未找到符合 E0V1E 条件的币种。")
        return []

    ranked = rank_results(matches, top_n=top_n)
    signals = generate_signals(ranked, signal_config, klines_map=klines)
    print(f"[信号] 评分≥{signal_config.min_score} 过滤: {len(ranked)} -> {len(signals)} 个")
    if not signals:
        print("\n没有达到信号门槛的币种。")
        return []

    note = ("出场规则（动态）: fastk>84 获利离场 / 涨幅≥3%后启动跟踪止盈(回撤0.2%触发) / "
            "cci>80 且亏损<3% 提前离场。表中止盈价为跟踪启动参考位。")
    _output_signals(signals, "e0v1e", signal_config, extra_note=note)
    return signals


# ─── smc 扫描 ────────────────────────────────────────────────────────────

def run_smc(
    config: dict,
    signal_config: SignalConfig,
    top_n: int | None = None,
    symbols_override: list[str] | None = None,
) -> list[TradeSignal]:
    """SMC 结构回踩扫描（4h，多空双向，方向受 BTC 门约束）。

    基于开源库 smartmoneyconcepts：BOS/CHoCH 结构确认 + 未失效
    Order Block 回踩，SL/TP 按 OB 边界与 RR 预计算。
    """
    from scanner.btc_gate import btc_gate as _btc_gate_fn
    from scanner.smc_detector import detect_smc

    s_cfg = dict(config.get("smc") or {})
    top_n = top_n or s_cfg.get("top_n") or config.get("top_n", 20)
    signal_config = replace(
        signal_config,
        min_score=s_cfg.get("min_score", 0.5),
        hold_days=int(s_cfg.get("hold_days", 7)),
    )

    symbols = _resolve_symbols(symbols_override)
    if not symbols:
        print("没有找到交易对。")
        return []

    scan_bars = int(s_cfg.get("scan_bars", 720))
    print(f"[2/3] 拉取 4h K线（{len(symbols)}个交易对，{scan_bars}根）...")
    klines = fetch_klines_batch(symbols, timeframe="4h", limit=scan_bars, delay=0.5)
    print(f"       成功获取 {len(klines)} 个交易对的K线")

    gate_cfg = config.get("btc_gate") or {}
    btc_df = klines.get("BTC/USDT")
    gate = _btc_gate_fn(btc_df, gate_cfg)
    print(f"[BTC门] 放行方向: {gate.allow}  {gate.detail}")
    if gate.allow == "none":
        print("[smc] BTC 全局保护触发（多空皆禁），本轮不产出信号。")
        return []
    direction = {"long": "long_only", "short": "short_only"}.get(gate.allow, "both")

    print("[3/3] SMC 结构回踩检测中...")
    matches = []
    for symbol, df in klines.items():
        res = detect_smc(df, cfg=s_cfg, direction=direction)
        if not res.matched:
            continue
        matches.append({
            "symbol": symbol,
            "price": float(df["close"].iloc[-1]),
            "drop_pct": 0,
            "volume_ratio": 0,
            "window_days": 0,
            "score": res.score,
            "signal_type": res.signal_type,
            "mode": "smc",
            "atr": calculate_atr(df, period=signal_config.atr_period),
            "preset_entry": res.entry_price,
            "preset_sl": res.stop_loss_price,
            "preset_tp": res.take_profit_price,
            "score_breakdown": res.breakdown,
        })
    print(f"       SMC 命中 {len(matches)} 个")
    if not matches:
        print("\n未找到符合 SMC 条件的币种。")
        return []

    ranked = rank_results(matches, top_n=top_n)
    signals = generate_signals(ranked, signal_config, klines_map=klines)
    print(f"[信号] 评分≥{signal_config.min_score} 过滤: {len(ranked)} -> {len(signals)} 个")
    if not signals:
        print("\n没有达到信号门槛的币种。")
        return []

    _output_signals(signals, "smc", signal_config)
    return signals


def run_macd(
    config: dict,
    signal_config: SignalConfig,
    top_n: int | None = None,
    symbols_override: list[str] | None = None,
) -> list[TradeSignal]:
    """MACD 日线做多选币：零轴上金叉 + 站上 SMA20 + 放量。纯多头，受 BTC 门约束。"""
    from scanner.macd_detector import DEFAULT_CFG, detect_macd

    m_cfg = {**DEFAULT_CFG, **(config.get("macd") or {})}
    top_n = top_n or m_cfg.get("top_n") or config.get("top_n", 20)
    signal_config = replace(
        signal_config,
        min_score=m_cfg.get("min_score", 0.0),
        hold_days=int(m_cfg.get("hold_days", 7)),
    )

    gate = _fetch_btc_gate(config)
    if gate.allow in ("short", "none"):
        print("[macd] BTC 全局保护触发（禁多），本轮不产出多头信号。")
        return []

    symbols = _resolve_symbols(symbols_override)
    if not symbols:
        print("没有找到交易对。")
        return []

    timeframe = m_cfg.get("timeframe", "1d")
    scan_bars = int(m_cfg.get("scan_bars", 400))
    print(f"[2/3] 拉取 {timeframe} K线（{len(symbols)}个交易对，{scan_bars}根）...")
    klines = fetch_klines_batch(symbols, timeframe=timeframe, limit=scan_bars, delay=0.5)
    print(f"       成功获取 {len(klines)} 个交易对的K线")

    print("[3/3] MACD 金叉检测中...")
    matches = []
    for symbol, df in klines.items():
        res = detect_macd(df, cfg=m_cfg, direction=gate.allow)
        if not res.matched:
            continue
        matches.append({
            "symbol": symbol,
            "price": float(df["close"].iloc[-1]),
            "drop_pct": 0,
            "volume_ratio": 0,
            "window_days": 0,
            "score": res.score,
            "signal_type": res.signal_type,
            "mode": "macd",
            "atr": calculate_atr(df, period=signal_config.atr_period),
            "preset_entry": res.entry_price,
            "preset_sl": res.stop_loss_price,
            "preset_tp": res.take_profit_price,
            "score_breakdown": res.breakdown,
        })
    print(f"       MACD 命中 {len(matches)} 个")
    if not matches:
        print("\n未找到符合 MACD 条件的币种。")
        return []

    ranked = rank_results(matches, top_n=top_n)
    signals = generate_signals(ranked, signal_config, klines_map=klines)
    print(f"[信号] 评分≥{signal_config.min_score} 过滤: {len(ranked)} -> {len(signals)} 个")
    if not signals:
        print("\n没有达到信号门槛的币种。")
        return []

    _output_signals(signals, "macd", signal_config)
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
    mode: str = "e0v1e",
    symbols_override: list[str] | None = None,
):
    """运行回测：拉取历史K线，按策略真实出场规则模拟，统计收益。

    Args:
        mode: e0v1e | smc
    """
    from scanner.backtest import (
        VALID_MODES,
        compute_stats,
        format_stats,
        run_backtest,
    )

    if mode not in VALID_MODES:
        print(f"未知模式: {mode}, 可选: {VALID_MODES}")
        return

    symbols = _resolve_symbols(symbols_override)
    if not symbols:
        print("没有找到交易对。")
        return

    if mode == "e0v1e":
        from scanner.backtest import TF_BARS_PER_HOUR
        timeframe = (config.get("e0v1e") or {}).get("timeframe", "1h")
        bars = days * 24 * TF_BARS_PER_HOUR.get(timeframe, 1)
        print(f"[2/3] 拉取 {timeframe} K线（约{days}天≈{bars}根，{len(symbols)}个交易对，分页）...")
        klines = fetch_klines_batch(symbols, timeframe=timeframe, limit=bars, delay=0.5)
    else:
        bars = min(days * 6, 1500)
        print(f"[2/3] 拉取 4h K线（约{days}天≈{bars}根，{len(symbols)}个交易对）...")
        klines = fetch_klines_batch(symbols, timeframe="4h", limit=bars, delay=0.5)
    print(f"       成功获取 {len(klines)} 个交易对的K线")

    print(f"[3/3] 回扫中 (mode={mode}，含出场模拟)...")
    hits = run_backtest(klines, config, mode=mode)
    print(f"       总命中 {len(hits)} 次")

    if not hits:
        print(f"\n历史数据中未检测到 {mode} 模式的信号。")
        return

    stats = compute_stats(hits)
    output = format_stats(stats)
    print(f"\n{output}")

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
                "score": h.score,
                "signal_type": h.signal_type,
                "exit_reason": h.exit_reason,
                "exit_return": h.exit_return,
                "bars_held": h.bars_held,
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
        f.write(f"回测时间: {ts}\n模式: {mode}\n历史天数: {days}\n币种数: {len(klines)}\n\n")
        f.write(output)
        f.write("\n")

    print(f"结果已保存到 {json_path} 和 {txt_path}")


def run_serve(
    config: dict,
    signal_config: SignalConfig,
    schedule_config: ScheduleConfig,
    portfolio_config: dict | None = None,
) -> None:
    """常驻模式：APScheduler 定时扫描 + 生成晨报 + 钉钉推送（只推荐，不下单）。"""
    import logging
    from apscheduler.schedulers.blocking import BlockingScheduler

    os.makedirs("logs", exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
        handlers=[
            logging.FileHandler("logs/trader.log"),
            logging.StreamHandler(),
        ],
    )
    logger = logging.getLogger("serve")

    # 容器默认 UTC，显式注入本地时区保证 cron 按北京时间解释。
    try:
        from zoneinfo import ZoneInfo
        scheduler = BlockingScheduler(timezone=ZoneInfo("Asia/Shanghai"))
    except Exception:
        scheduler = BlockingScheduler()

    from datetime import datetime, timedelta
    hour, minute = map(int, schedule_config.scan_time.split(":"))

    def _scan_all_modes() -> None:
        """跑 e0v1e + smc 两个模式扫描，结果入库供晨报展示。只推荐，不下单。"""
        for name, fn in (("e0v1e", run_e0v1e), ("smc", run_smc), ("macd", run_macd)):
            try:
                fn(config, signal_config)
            except Exception as e:
                logger.error("%s 扫描异常: %s", name, e)

    def _generate_digest_safe() -> None:
        try:
            from cli.digest import write_digest
            path = write_digest()
            logger.info("[digest] 已生成: %s", path)
        except Exception as e:
            logger.error("digest 生成失败: %s", e)

    def _push_dingtalk_safe() -> None:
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
        logger.info("=== 启动扫描开始（e0v1e + smc，只推荐）===")
        _scan_all_modes()
        _generate_digest_safe()
        logger.info("=== 启动扫描结束 ===")

    def hourly_e0v1e_scan():
        """e0v1e 跑 1h 周期，入场条件仅在当根 bar 成立——逐小时扫描才不漏窗口。"""
        logger.info("=== e0v1e 逐小时扫描开始 ===")
        try:
            run_e0v1e(config, signal_config)
        except Exception as e:
            logger.error("e0v1e 扫描异常: %s", e)
        logger.info("=== e0v1e 逐小时扫描结束 ===")

    def smc_digest_scan():
        logger.info("=== 定时扫描开始（smc + 晨报 + 钉钉）===")
        try:
            run_smc(config, signal_config)
        except Exception as e:
            logger.error("smc 扫描异常: %s", e)
        _generate_digest_safe()
        _push_dingtalk_safe()
        logger.info("=== 定时扫描结束 ===")

    def macd_scan():
        logger.info("=== macd 日线扫描开始 ===")
        try:
            run_macd(config, signal_config)
        except Exception as e:
            logger.error("macd 扫描异常: %s", e)
        logger.info("=== macd 日线扫描结束 ===")

    scheduler.add_job(startup_scan, "date",
                      run_date=datetime.now() + timedelta(seconds=10),
                      id="startup_scan")
    scheduler.add_job(hourly_e0v1e_scan, "cron",
                      hour=schedule_config.e0v1e_cron_hours, minute=minute,
                      id="e0v1e_scan")
    scheduler.add_job(smc_digest_scan, "cron",
                      hour=schedule_config.scan_cron_hours, minute=minute,
                      id="smc_digest_scan")
    scheduler.add_job(macd_scan, "cron",
                      hour="8", minute=minute,
                      id="macd_scan")
    logger.info("定时扫描已注册: 启动后10秒三模式扫一次; e0v1e 每小时(%s)第 %d 分; smc+晨报+钉钉每 4h (%s) 第 %d 分; macd 每天 08:%02d",
                schedule_config.e0v1e_cron_hours, minute,
                schedule_config.scan_cron_hours, minute, minute)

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

    print(f"[serve] 常驻模式启动 — 扫描时间: {schedule_config.scan_time}（e0v1e + smc，只推荐 + 钉钉推送）")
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

    returns_by_mode: dict[str, list[float]] = {}
    for t in trades:
        mode = t.get("mode", "e0v1e") or "e0v1e"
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
        mode = t.get("mode", "e0v1e") or "e0v1e"
        ret = t.get("return_pct", 0.0) or 0.0
        returns_by_mode.setdefault(mode, []).append(ret)

    weights = query_latest_weights()
    if not weights:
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
        bt_mode = args.mode or "e0v1e"
        cmd = argv + ["backtest", "--mode", bt_mode, "--days", str(args.days)]
        if args.symbols:
            cmd += ["--symbols"] + args.symbols
        return cmd

    # scan mode (default)
    scan_mode = args.mode or "e0v1e"
    cmd = argv + ["scan", "--mode", scan_mode]
    if args.top:
        cmd += ["--top", str(args.top)]
    if args.symbols:
        cmd += ["--symbols"] + args.symbols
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
    """打印单个永续的大户多空比 / 持仓结构（聪明钱方向替代）。"""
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
    known_subcommands = {"scan", "backtest", "track", "history", "serve", "stats", "portfolio", "digest", "positioning", "levels", "onchain-signal"}
    if len(sys.argv) > 1 and sys.argv[1] in known_subcommands:
        from cli import main as cli_main
        cli_main(sys.argv[1:])
        return

    # 兼容旧 flag 格式 — 解析后转换为新子命令
    parser = argparse.ArgumentParser(description="币种形态筛选器（旧命令格式，建议使用子命令：coin scan / coin backtest / ...）")
    parser.add_argument("--mode", choices=["e0v1e", "smc"], default=None)
    parser.add_argument("--top", type=int)
    parser.add_argument("--config", default="config.yaml")
    parser.add_argument("--symbols", nargs="+")
    parser.add_argument("--track", action="store_true")
    parser.add_argument("--history", type=str)
    parser.add_argument("--backtest", action="store_true")
    parser.add_argument("--days", type=int, default=30)
    parser.add_argument("--serve", action="store_true")
    parser.add_argument("--stats", action="store_true")
    parser.add_argument("--json-only", action="store_true")
    args = parser.parse_args()

    new_argv = _build_legacy_argv(args)
    print(f"[提示] 旧命令格式仍可用，推荐使用: python main.py {' '.join(new_argv[2:])}")

    from cli import main as cli_main
    cli_main(new_argv)


if __name__ == "__main__":
    main()
