"""CLI 子命令入口 — 用 argparse subparsers 组织所有命令。"""

import argparse
import sys


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="coin",
        description="Coin Quant — 币种形态筛选与量化交易工具",
    )
    parser.add_argument("--config", default="config.yaml", help="配置文件路径")
    sub = parser.add_subparsers(dest="command")

    # ── scan ──────────────────────────────────────────────
    p_scan = sub.add_parser("scan", help="扫描信号（e0v1e 超卖回归 / smc 结构回踩）")
    p_scan.add_argument(
        "--mode", "-m",
        choices=["e0v1e", "smc", "macd"],
        default="e0v1e",
        help="扫描模式 (默认: e0v1e)",
    )
    p_scan.add_argument("--top", type=int, help="输出前 N 个结果")
    p_scan.add_argument("--symbols", nargs="+", help="直接指定交易对")

    # ── backtest ──────────────────────────────────────────
    p_bt = sub.add_parser("backtest", help="回测验证（按策略真实出场规则模拟）")
    p_bt.add_argument(
        "--mode", "-m",
        choices=["e0v1e", "smc", "macd"],
        default="e0v1e",
        help="回测模式 (默认: e0v1e)",
    )
    p_bt.add_argument("--days", type=int, default=30,
                      help="历史天数 (默认 30；e0v1e 为 5m 数据自动分页拉取)")
    p_bt.add_argument("--symbols", nargs="+", help="直接指定交易对")
    p_bt.add_argument("--no-btc-gate", dest="btc_gate", action="store_false", default=None,
                      help="强制关闭 BTC 全局保护门 (覆盖 config)")

    # ── track ─────────────────────────────────────────────
    sub.add_parser("track", help="查看所有跟踪中的币种")

    # ── history ────────────────────────────────────────────
    p_hist = sub.add_parser("history", help="查看某币种历史记录")
    p_hist.add_argument("symbol", help="交易对，如 ZIL/USDT")

    # ── serve ─────────────────────────────────────────────
    sub.add_parser("serve", help="常驻模式：定时扫描 + 晨报 + 钉钉推送")

    # ── stats ─────────────────────────────────────────────
    p_stats = sub.add_parser("stats", help="信号成功率统计")
    p_stats.add_argument("--json-only", action="store_true", help="仅导出 JSON")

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
        run_e0v1e,
        run_smc,
        run_macd,
        run_backtest_cli,
        run_serve,
        run_stats,
        run_portfolio_status,
        run_portfolio_rebalance,
        run_portfolio_report,
        run_positioning_cli,
        run_levels_cli,
        show_tracking,
        show_history,
    )

    config, signal_config, schedule_config, portfolio_config = load_config(args.config)

    if args.command == "scan":
        # CLI 手动扫描只刷数据。全系统只推荐，不下单。
        if args.mode == "smc":
            run_smc(config, signal_config, top_n=args.top, symbols_override=args.symbols)
        elif args.mode == "macd":
            run_macd(config, signal_config, top_n=args.top, symbols_override=args.symbols)
        else:
            run_e0v1e(config, signal_config, top_n=args.top, symbols_override=args.symbols)

    elif args.command == "backtest":
        if args.btc_gate is not None:
            gate_cfg = dict(config.get("btc_gate") or {})
            gate_cfg["enabled"] = args.btc_gate
            config = dict(config)
            config["btc_gate"] = gate_cfg
        run_backtest_cli(
            config, signal_config,
            days=args.days,
            mode=args.mode,
            symbols_override=args.symbols,
        )

    elif args.command == "track":
        show_tracking()

    elif args.command == "history":
        show_history(args.symbol)

    elif args.command == "serve":
        run_serve(config, signal_config, schedule_config,
                  portfolio_config=portfolio_config)

    elif args.command == "stats":
        run_stats(json_only=args.json_only)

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

    elif args.command == "portfolio":
        if args.action == "rebalance":
            run_portfolio_rebalance(portfolio_config)
        elif args.action == "report":
            run_portfolio_report(portfolio_config)
        else:
            run_portfolio_status(portfolio_config)
