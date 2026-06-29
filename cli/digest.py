"""每日 Markdown 晨报 — 把 fib + divergence 的最新信号合并成一份可读报告。

fib 为主策略优先展示，divergence 次、rebound（筑底反弹）往后；accumulation 已下线删除。

数据流:
  scanner.db (今日 fib/divergence 最新扫描) + BTC EMA50 大盘状态 → Markdown → digests/YYYY-MM-DD.md

设计原则:
  - 纯读 DB, 不触发扫描 (扫描由 serve cron 负责)
  - 找不到今日数据时退化到最近一次扫描
  - 始终带 BTC 大盘 regime, 熊市加风控提醒
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

from scanner.kline import fetch_klines
from scanner.tracker import _get_conn, get_today_scans


def _fetch_btc_regime(ema_period: int = 50) -> dict:
    """BTC 大盘状态: close > EMA(period) ⇒ 牛, else 熊。"""
    df = fetch_klines("BTC/USDT", days=max(ema_period * 2, 120))
    if df is None or len(df) < ema_period:
        return {"price": None, "ema": None, "ema_period": ema_period, "bullish": None}
    closes = df["close"].astype(float)
    ema = float(closes.ewm(span=ema_period, adjust=False).mean().iloc[-1])
    price = float(closes.iloc[-1])
    return {
        "price": price,
        "ema": ema,
        "ema_period": ema_period,
        "bullish": price > ema,
    }


def _fallback_latest_scan() -> tuple[list[dict], str | None]:
    """没有今日数据时, 各模式独立取最近一次扫描合并。"""
    conn = _get_conn()
    try:
        all_signals: list[dict] = []
        latest_time: str | None = None
        for mode in ("fib", "divergence"):
            scan_row = conn.execute(
                """SELECT MAX(s.id) AS max_id, MAX(s.scan_time) AS scan_time
                   FROM scans s JOIN scan_results r ON r.scan_id = s.id
                   WHERE r.mode = ?""",
                (mode,),
            ).fetchone()
            max_id = scan_row["max_id"] if scan_row else None
            if max_id is None:
                continue
            t = scan_row["scan_time"]
            if t and (latest_time is None or t > latest_time):
                latest_time = t
            rows = conn.execute(
                """SELECT r.symbol, r.price, r.score, r.entry_price,
                          r.stop_loss_price, r.take_profit_price,
                          r.signal_type, r.mode
                   FROM scan_results r WHERE r.scan_id = ? ORDER BY r.score DESC""",
                (max_id,),
            ).fetchall()
            all_signals.extend(dict(r) for r in rows)
        return all_signals, latest_time
    finally:
        conn.close()


def _is_valid_signal(s: dict) -> bool:
    """过滤无效信号: 早期扫描没存 entry/SL/TP, 这些条目对晨报没意义。"""
    return bool(s.get("entry_price") and s.get("stop_loss_price") and s.get("take_profit_price"))


def _signal_rr(s: dict) -> float:
    """计算 R:R = (TP - entry) / (entry - SL)。"""
    entry = s.get("entry_price") or 0
    sl = s.get("stop_loss_price") or 0
    tp = s.get("take_profit_price") or 0
    if entry <= 0 or sl <= 0 or tp <= 0:
        return 0.0
    risk = abs(entry - sl)
    reward = abs(tp - entry)
    return reward / risk if risk > 0 else 0.0


def _load_signals(min_rr: float = 0.0) -> tuple[list[dict], str, bool, dict]:
    """返回 (signals 按 score 降序, scan_time_label, is_today, debug_counts)。

    debug_counts 含: raw, valid_format, after_rr_filter — 便于晨报里说明过滤过程。
    """
    div = get_today_scans("divergence")
    fib = get_today_scans("fib")
    reb = get_today_scans("rebound")
    today = datetime.now().strftime("%Y-%m-%d")

    # fib 主策略优先、divergence 次、rebound 往后：同分时按此顺序排序。
    _MODE_RANK = {"fib": 0, "divergence": 1, "rebound": 2}

    def pipeline(raw: list[dict]) -> tuple[list[dict], dict]:
        valid = [s for s in raw if _is_valid_signal(s)]
        kept = [s for s in valid if _signal_rr(s) >= min_rr]
        kept.sort(key=lambda s: (-(s.get("score", 0) or 0), _MODE_RANK.get(s.get("mode"), 9)))
        return kept, {
            "raw": len(raw),
            "valid_format": len(valid),
            "after_rr_filter": len(kept),
        }

    if div or fib or reb:
        merged, counts = pipeline(fib + div + reb)
        return merged, today, True, counts

    fallback, last_time = _fallback_latest_scan()
    merged, counts = pipeline(fallback)
    label = (last_time or "未知")[:16]
    return merged, label, False, counts


def _format_signal(rank: int, sig: dict) -> str:
    symbol = sig.get("symbol", "?")
    mode = sig.get("mode", "?")
    sig_type = sig.get("signal_type", "") or ""
    score = sig.get("score") or 0.0
    price = sig.get("price") or 0.0
    entry = sig.get("entry_price") or 0.0
    sl = sig.get("stop_loss_price") or 0.0
    tp = sig.get("take_profit_price") or 0.0

    sl_pct = abs(entry - sl) / entry if entry > 0 else 0.0
    tp_pct = abs(tp - entry) / entry if entry > 0 else 0.0
    rr = tp_pct / sl_pct if sl_pct > 0 else 0.0

    _MODE_TAG = {"divergence": "「背离」", "fib": "「斐波」", "rebound": "「反弹」"}
    tag = _MODE_TAG.get(mode, f"[{mode}]")
    label = tag + (f" {sig_type}" if sig_type else "")
    fmt = "${:,.6f}" if price < 1 else "${:,.4f}"
    return "\n".join([
        f"### {rank}. {symbol} — {label} (score {score:.2f})",
        "",
        f"- 当前价: {fmt.format(price)}",
        f"- 入场区: {fmt.format(entry)}",
        f"- 止损: {fmt.format(sl)} ({sl_pct:.1%})",
        f"- 止盈: {fmt.format(tp)} ({tp_pct:.1%})",
        f"- R:R = 1:{rr:.1f}",
    ])


def _render(
    btc: dict,
    signals: list[dict],
    scan_label: str,
    is_today: bool,
    top_n: int,
    min_rr: float,
    counts: dict,
) -> str:
    today = datetime.now().strftime("%Y-%m-%d")
    parts: list[str] = [f"# Coin Quant 晨报 {today}", ""]

    parts += ["## 大盘状态", ""]
    if btc["price"] is None:
        parts.append("- ⚠️ BTC 数据获取失败,跳过 regime 判断")
    else:
        regime = "🟢 牛市 (BTC>EMA)" if btc["bullish"] else "🔴 熊市 (BTC<EMA)"
        parts.append(
            f"- BTC: ${btc['price']:,.0f} | EMA{btc['ema_period']}: ${btc['ema']:,.0f}"
        )
        parts.append(f"- 状态: {regime}")
        if not btc["bullish"]:
            parts.append(
                "- ⚠️ **熊市状态: 信号兑现率显著降低,建议观望或减半仓位**"
            )
    parts.append("")

    src = "今日扫描" if is_today else f"最近扫描 ({scan_label})"
    parts += [f"## Top {top_n} 候选 — {src}", ""]
    parts.append(
        f"数据源: fib（主）+ divergence（次）合并按 score 排序，同分 fib 优先 | R:R 门槛 ≥ {min_rr}"
    )
    parts.append(
        f"过滤过程: 入库 {counts['raw']} → 有效字段 {counts['valid_format']} "
        f"→ R:R 过滤后 {counts['after_rr_filter']}"
    )
    parts.append("")

    if not signals:
        parts.append("_无符合条件的信号 (调整 --min-rr 或检查扫描日志)_")
    else:
        for i, sig in enumerate(signals[:top_n], 1):
            parts.append(_format_signal(i, sig))
            parts.append("")

    parts += [
        "---",
        "",
        "## 风控提醒",
        "",
        "- **持仓周期 ≤ 3 天** (回测甜区: divergence 3d 中位 +2.13%)",
        "- 触及 entry+1.5×ATR 后, 止损上移到 entry+0.5×ATR (锁盈)",
        "- 不要扛 14 天+, 期望转负",
        "- 熊市禁开多, 等 BTC 站回 EMA50 再恢复",
        "",
    ]
    return "\n".join(parts)


def build_digest(
    top_n: int = 5,
    ema_period: int = 50,
    min_rr: float = 1.5,
) -> dict:
    """生成晨报结构化数据 + Markdown。

    返回 {"date", "btc", "signals", "scan_label", "is_today", "counts",
            "min_rr", "top_n", "markdown"}
    供 API endpoint 和 write_digest 共享。
    """
    btc = _fetch_btc_regime(ema_period=ema_period)
    signals, scan_label, is_today, counts = _load_signals(min_rr=min_rr)
    md = _render(btc, signals, scan_label, is_today, top_n, min_rr, counts)
    today = datetime.now().strftime("%Y-%m-%d")

    enriched_signals: list[dict] = []
    for s in signals[:top_n]:
        enriched_signals.append({
            **s,
            "rr": _signal_rr(s),
        })

    return {
        "date": today,
        "btc": btc,
        "signals": enriched_signals,
        "scan_label": scan_label,
        "is_today": is_today,
        "counts": counts,
        "min_rr": min_rr,
        "top_n": top_n,
        "markdown": md,
    }


def write_digest(
    output_dir: str = "digests",
    top_n: int = 5,
    ema_period: int = 50,
    min_rr: float = 1.5,
) -> str:
    """生成今日晨报到磁盘, 返回文件路径。"""
    data = build_digest(top_n=top_n, ema_period=ema_period, min_rr=min_rr)
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / f"{data['date']}.md"
    out_file.write_text(data["markdown"], encoding="utf-8")
    return str(out_file)


def run_digest_cli(
    top_n: int = 5,
    ema_period: int = 50,
    min_rr: float = 1.5,
    print_body: bool = True,
) -> None:
    """CLI 入口, 由 cli/__init__.py 调用。"""
    path = write_digest(top_n=top_n, ema_period=ema_period, min_rr=min_rr)
    print(f"[digest] 已生成: {path}\n")
    if print_body:
        print(Path(path).read_text(encoding="utf-8"))
