"""CLI 子命令入口 — 用 argparse subparsers 组织所有命令。"""

import argparse
import sys

from dataclasses import replace


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="coin",
        description="Coin Quant — 币种形态筛选与量化交易工具",
    )
    parser.add_argument("--config", default="config.yaml", help="配置文件路径")
    sub = parser.add_subparsers(dest="command")

    # ── scan ──────────────────────────────────────────────
    p_scan = sub.add_parser("scan", help="扫描信号（斐波/背离）")
    p_scan.add_argument(
        "--mode", "-m",
        choices=["accumulation", "divergence", "fib"],
        default="fib",
        help="扫描模式 (默认: fib)",
    )
    p_scan.add_argument("--top", type=int, help="输出前 N 个结果")
    p_scan.add_argument("--symbols", nargs="+", help="直接指定交易对")
    p_scan.add_argument("--no-confirm", action="store_true", help="关闭多指标共振过滤")

    # ── backtest ──────────────────────────────────────────
    p_bt = sub.add_parser("backtest", help="回测验证形态有效性")
    p_bt.add_argument(
        "--mode", "-m",
        choices=["accumulation", "divergence", "fib"],
        default="fib",
        help="回测模式 (默认: fib)",
    )
    p_bt.add_argument("--days", type=int, default=180, help="历史 K 线天数 (默认 180)")
    p_bt.add_argument("--symbols", nargs="+", help="直接指定交易对")
    p_bt.add_argument("--verify-signal", action="store_true", help="对比 signal 门槛下收益 (仅 accumulation)")
    p_bt.add_argument("--sensitivity", action="store_true", help="输出参数敏感性表 (仅 accumulation)")
    # divergence 大盘过滤覆盖 (仅 mode=divergence 生效)
    p_bt.add_argument("--btc-filter", dest="btc_filter", action="store_true", default=None,
                      help="[divergence] 强制开启 BTC EMA 过滤 (覆盖 config)")
    p_bt.add_argument("--no-btc-filter", dest="btc_filter", action="store_false",
                      help="[divergence] 强制关闭 BTC EMA 过滤 (覆盖 config)")
    p_bt.add_argument("--btc-ema", type=int, default=None,
                      help="[divergence] BTC EMA 周期 (默认 50)")

    # ── track ─────────────────────────────────────────────
    sub.add_parser("track", help="查看所有跟踪中的币种")

    # ── history ────────────────────────────────────────────
    p_hist = sub.add_parser("history", help="查看某币种历史记录")
    p_hist.add_argument("symbol", help="交易对，如 ZIL/USDT")

    # ── serve ─────────────────────────────────────────────
    sub.add_parser("serve", help="常驻模式：定时扫描 + 自动下单 + 订单监控")

    # ── stats ─────────────────────────────────────────────
    p_stats = sub.add_parser("stats", help="信号成功率统计")
    p_stats.add_argument("--json-only", action="store_true", help="仅导出 JSON")

    # ── optimize ──────────────────────────────────────────
    p_opt = sub.add_parser("optimize", help="参数优化与模型管理")
    p_opt.add_argument(
        "action",
        nargs="?",
        default="run",
        choices=["run", "report"],
        help="run=运行优化, report=查看当前参数 (默认: run)",
    )
    p_opt.add_argument("--days", type=int, default=180, help="回测历史天数")
    p_opt.add_argument("--symbols", nargs="+", help="直接指定交易对")
    p_opt.add_argument("--mode", default="accumulation",
                       choices=["accumulation", "fib"], help="优化哪个模式 (默认: accumulation)")

    # ── retrain ───────────────────────────────────────────
    sub.add_parser("retrain", help="收集反馈 + 重训练 ML 模型")

    # ── sentiment ─────────────────────────────────────────
    p_sent = sub.add_parser("sentiment", help="舆情采集与情绪信号")
    p_sent.add_argument(
        "action",
        nargs="?",
        default="scan",
        choices=["scan", "status"],
        help="scan=采集舆情, status=查看最新信号 (默认: scan)",
    )
    p_sent.add_argument("--symbols", nargs="+", help="直接指定交易对")

    # ── digest ────────────────────────────────────────────
    p_digest = sub.add_parser("digest", help="生成每日 Markdown 晨报 (BTC regime + Top N 信号)")
    p_digest.add_argument("--top", type=int, default=5, help="Top N 信号 (默认 5)")
    p_digest.add_argument("--ema", type=int, default=50, help="BTC EMA 周期 (默认 50)")
    p_digest.add_argument("--min-rr", type=float, default=1.5,
                          help="过滤 R:R < N 的信号 (默认 1.5, 设 0 关闭)")
    p_digest.add_argument("--quiet", action="store_true", help="不在终端打印正文")

    # ── onchain-signal ────────────────────────────────────
    p_oc = sub.add_parser("onchain-signal", help="链上聪明钱信号（Binance Web3 公开端点，免 API key）")
    p_oc.add_argument("--chain", default="solana", choices=["solana", "bsc"],
                      help="链 (默认 solana)")
    p_oc.add_argument("--limit", type=int, default=20,
                      help="拉取条数 pageSize (默认 20, 最大 100)")
    p_oc.add_argument("--direction", choices=["buy", "sell"],
                      help="只看某方向 (buy/sell)")
    p_oc.add_argument("--min-smart-money", dest="min_smart_money", type=int,
                      help="只看聪明钱数 ≥ N 的信号")
    p_oc.add_argument("--json", dest="as_json", action="store_true",
                      help="输出原始 JSON")

    # ── positioning ───────────────────────────────────────
    p_pos = sub.add_parser("positioning", help="大户多空比 / 持仓结构（聪明钱方向）")
    p_pos.add_argument("symbol", help="交易对，如 OPN/USDT 或 OPN")

    # ── levels ────────────────────────────────────────────
    p_lv = sub.add_parser("levels", help="K 线关键点位（支撑/阻力/趋势/波动率）")
    p_lv.add_argument("symbol", help="交易对，如 OPN/USDT 或 OPN")

    # ── order ─────────────────────────────────────────────
    p_order = sub.add_parser("order", help="手动限价下单（入场/止损/止盈 + 保证金/杠杆）")
    p_order.add_argument("symbol", help="交易对，如 OPN 或 OPN/USDT")
    p_order.add_argument("--side", required=True, choices=["long", "short"], help="方向")
    p_order.add_argument("--entry", required=True, type=float, help="入场价（限价）")
    p_order.add_argument("--sl", required=True, type=float, dest="sl", help="止损价")
    p_order.add_argument("--tp", required=True, type=float, dest="tp", help="止盈价")
    p_order.add_argument("--margin", required=True, type=float, help="保证金 USDT")
    p_order.add_argument("--lev", required=True, type=int, help="杠杆")
    p_order.add_argument("--yes", action="store_true", help="跳过 yes 确认")

    # ── portfolio ─────────────────────────────────────────
    p_port = sub.add_parser("portfolio", help="组合权重管理")
    p_port.add_argument(
        "action",
        nargs="?",
        default="status",
        choices=["status", "rebalance", "report"],
        help="status=查看权重, rebalance=再平衡, report=生成报告 (默认: status)",
    )

    args = parser.parse_args(argv)

    if args.command is None:
        parser.print_help()
        sys.exit(0)

    # onchain-signal 走公开端点，无需 config/代理，提前分发避免多余加载。
    if args.command == "onchain-signal":
        from cli.onchain_signal import run_onchain_signal_cli
        run_onchain_signal_cli(
            chain=args.chain, limit=args.limit, direction=args.direction,
            min_smart_money=args.min_smart_money, as_json=args.as_json,
        )
        return

    # ── 延迟导入，只在实际运行时加载 ──
    from main import (
        load_config,
        run,
        run_divergence,
        run_fib,
        run_backtest_cli,
        run_serve,
        run_stats,
        run_optimize_cli,
        run_retrain_cli,
        run_optimize_report_cli,
        run_sentiment_scan,
        run_sentiment_status,
        run_portfolio_status,
        run_portfolio_rebalance,
        run_portfolio_report,
        run_positioning_cli,
        run_levels_cli,
        run_order_cli,
        show_tracking,
        show_history,
        execute_trading_pipeline,
    )

    config, signal_config, trading_config, schedule_config, sentiment_config, portfolio_config = load_config(args.config)

    if args.command == "scan":
        if args.no_confirm:
            signal_config = replace(signal_config, confirmation=False)
        if args.mode == "divergence":
            # CLI 手动扫描只刷数据，不自动下单。下单由 serve 模式的每日 cron 统一负责。
            run_divergence(config, signal_config, top_n=args.top, symbols_override=args.symbols)
        elif args.mode == "fib":
            run_fib(config, signal_config, top_n=args.top, symbols_override=args.symbols)
        else:
            run(config, signal_config, top_n=args.top, symbols_override=args.symbols)

    elif args.command == "backtest":
        # CLI 显式覆盖 divergence.btc_filter / btc_ema(便于 A/B 对比),仅 divergence 生效。
        if args.mode == "divergence":
            div_cfg = config.get("divergence", {}) if isinstance(config.get("divergence"), dict) else {}
            div_cfg = dict(div_cfg)
            if args.btc_filter is not None:
                div_cfg["btc_filter"] = args.btc_filter
            if args.btc_ema is not None:
                div_cfg["btc_ema"] = args.btc_ema
            config = dict(config)
            config["divergence"] = div_cfg
        run_backtest_cli(
            config, signal_config,
            days=args.days,
            mode=args.mode,
            symbols_override=args.symbols,
            verify_signal=args.verify_signal,
            run_sensitivity=args.sensitivity,
        )

    elif args.command == "track":
        show_tracking()

    elif args.command == "history":
        show_history(args.symbol)

    elif args.command == "serve":
        run_serve(config, signal_config, trading_config, schedule_config,
                  sentiment_config=sentiment_config, portfolio_config=portfolio_config)

    elif args.command == "stats":
        run_stats(json_only=args.json_only)

    elif args.command == "optimize":
        if args.action == "report":
            run_optimize_report_cli(mode=args.mode)
        else:
            run_optimize_cli(config, signal_config, days=args.days,
                             symbols_override=args.symbols, mode=args.mode)

    elif args.command == "retrain":
        run_retrain_cli()

    elif args.command == "sentiment":
        if args.action == "status":
            run_sentiment_status()
        else:
            run_sentiment_scan(sentiment_config, symbols_override=args.symbols)

    elif args.command == "digest":
        from cli.digest import run_digest_cli
        run_digest_cli(
            top_n=args.top, ema_period=args.ema,
            min_rr=args.min_rr, print_body=not args.quiet,
        )

    elif args.command == "positioning":
        run_positioning_cli(args.symbol)

    elif args.command == "levels":
        run_levels_cli(args.symbol)

    elif args.command == "order":
        run_order_cli(
            args.symbol, args.side, args.entry, args.sl, args.tp,
            args.margin, args.lev, trading_config, skip_confirm=args.yes,
        )

    elif args.command == "portfolio":
        if args.action == "rebalance":
            run_portfolio_rebalance(portfolio_config)
        elif args.action == "report":
            run_portfolio_report(portfolio_config)
        else:
            run_portfolio_status(portfolio_config)
