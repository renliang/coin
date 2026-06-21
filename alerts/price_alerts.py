#!/usr/bin/env python3
"""
关键位价格监控 / 报警器
========================
读取 alerts/levels.json，定时拉取 CoinGecko 现价，与配置的关键位逐一比对，
只在价格「穿越」某一关键位的那一刻报警（不会每轮刷屏）。

报警通道：终端输出 + 日志文件 + macOS 桌面通知。
状态持久化在 logs/alert_state.json，记录每个关键位当前在价格的上方/下方，
据此判断「穿越事件」，避免重复报警。

用法:
    .venv/bin/python alerts/price_alerts.py --once       # 单次检查(适合 cron)
    .venv/bin/python alerts/price_alerts.py --status      # 只看现价与各位距离，不报警
    .venv/bin/python alerts/price_alerts.py --watch 300   # 常驻，每 300 秒检查一次
    .venv/bin/python alerts/price_alerts.py --watch 300 --no-notify   # 关掉桌面通知
"""
from __future__ import annotations
import argparse
import datetime as dt
import json
import os
import subprocess
import sys
import time

import requests

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_DIR = os.path.dirname(BASE_DIR)
CONFIG_PATH = os.path.join(BASE_DIR, "levels.json")
LOG_DIR = os.path.join(PROJECT_DIR, "logs")
STATE_PATH = os.path.join(LOG_DIR, "alert_state.json")
LOG_PATH = os.path.join(LOG_DIR, "price_alerts.log")

CG_SIMPLE_PRICE = "https://api.coingecko.com/api/v3/simple/price"
# CoinGecko 会 403 掉默认的 python-urllib UA，必须伪装成浏览器
HEADERS = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"}


def now_str() -> str:
    return dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def load_config() -> dict:
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        cfg = json.load(f)
    tokens = cfg.get("tokens", {})
    if not tokens:
        raise ValueError("levels.json 里没有任何 token 配置")
    return tokens


def load_state() -> dict:
    if os.path.exists(STATE_PATH):
        try:
            with open(STATE_PATH, "r", encoding="utf-8") as f:
                return json.load(f)
        except (json.JSONDecodeError, OSError):
            return {}
    return {}


def save_state(state: dict) -> None:
    os.makedirs(LOG_DIR, exist_ok=True)
    tmp = STATE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
    os.replace(tmp, STATE_PATH)


def fetch_prices(cg_ids: list[str]) -> dict[str, float]:
    """一次调用拿全部现价，对 rate limit 友好。"""
    params = {"ids": ",".join(cg_ids), "vs_currencies": "usd"}
    resp = requests.get(CG_SIMPLE_PRICE, params=params, headers=HEADERS, timeout=30)
    resp.raise_for_status()
    data = resp.json()
    out: dict[str, float] = {}
    for cid in cg_ids:
        node = data.get(cid)
        if node and "usd" in node:
            out[cid] = float(node["usd"])
    return out


def fmt(x: float) -> str:
    if x >= 100:
        return f"{x:.2f}"
    if x >= 1:
        return f"{x:.3f}"
    if x >= 0.01:
        return f"{x:.4f}"
    return f"{x:.6f}"


def notify_mac(title: str, message: str) -> None:
    """macOS 原生桌面通知；非 mac 或失败则静默跳过。"""
    if sys.platform != "darwin":
        return
    safe_t = title.replace('"', "'")
    safe_m = message.replace('"', "'")
    script = f'display notification "{safe_m}" with title "{safe_t}" sound name "Submarine"'
    try:
        subprocess.run(["osascript", "-e", script], check=False, timeout=10,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        pass


def log_line(line: str) -> None:
    os.makedirs(LOG_DIR, exist_ok=True)
    with open(LOG_PATH, "a", encoding="utf-8") as f:
        f.write(line + "\n")


def side_of(price: float, level: float) -> str:
    return "above" if price >= level else "below"


def level_key(sym: str, lv: dict) -> str:
    return f"{sym}@{lv['price']}:{lv['dir']}"


def run_once(tokens: dict, *, notify: bool = True, status_only: bool = False) -> list[str]:
    cg_ids = [t["cg_id"] for t in tokens.values()]
    id_to_sym = {t["cg_id"]: sym for sym, t in tokens.items()}
    try:
        prices = fetch_prices(cg_ids)
    except Exception as e:  # noqa: BLE001 — 网络/限速统一兜底，不让监控进程崩掉
        msg = f"[{now_str()}] 拉价失败: {e}"
        print(msg)
        log_line(msg)
        return []

    state = load_state()
    alerts: list[str] = []

    print(f"\n[{now_str()}] 现价 / 关键位距离")
    print("-" * 64)
    for sym, t in tokens.items():
        cid = t["cg_id"]
        price = prices.get(cid)
        if price is None:
            print(f"{sym:<6} 无数据")
            continue
        print(f"{sym:<6} {fmt(price):>10}   {t.get('note','')}")
        for lv in t.get("levels", []):
            key = level_key(sym, lv)
            cur = side_of(price, lv["price"])
            prev = state.get(key)
            dist = (price / lv["price"] - 1) * 100
            arrow = "↑" if lv["dir"] == "above" else "↓"
            print(f"        {arrow} {lv['tag']:<8} {fmt(lv['price']):>10}  ({dist:+.1f}%)")

            if status_only:
                continue

            # 触发判定：dir=above 需 below→above；dir=below 需 above→below
            triggered = False
            if prev is not None and prev != cur:
                if lv["dir"] == "above" and cur == "above":
                    triggered = True
                if lv["dir"] == "below" and cur == "below":
                    triggered = True

            state[key] = cur  # 始终更新当前位置（首轮只记录不报警）

            if triggered:
                line = (f"🚨 [{now_str()}] {sym} {lv['tag']} | 现价 {fmt(price)} "
                        f"{'突破' if lv['dir']=='above' else '跌破'} {fmt(lv['price'])} —— {lv['msg']}")
                alerts.append(line)

    if not status_only:
        save_state(state)
        for a in alerts:
            print(a)
            log_line(a)
            if notify:
                sym = a.split("] ")[1].split(" ")[0]
                notify_mac(f"价位提醒 · {sym}", a.split("—— ")[-1])
        if not alerts:
            print("（无穿越事件）")

    return alerts


def main() -> int:
    p = argparse.ArgumentParser(description="AI/DePIN 关键位价格监控")
    g = p.add_mutually_exclusive_group()
    g.add_argument("--once", action="store_true", help="单次检查后退出(适合 cron)")
    g.add_argument("--status", action="store_true", help="只显示现价与各位距离，不报警")
    g.add_argument("--watch", type=int, metavar="SEC", help="常驻，每 SEC 秒检查一次")
    p.add_argument("--no-notify", action="store_true", help="关闭 macOS 桌面通知")
    args = p.parse_args()

    tokens = load_config()
    notify = not args.no_notify

    if args.status:
        run_once(tokens, notify=False, status_only=True)
        return 0
    if args.watch:
        interval = max(30, args.watch)  # CoinGecko 免费版限速，最小 30s
        print(f"开始监控 {len(tokens)} 个币，每 {interval}s 检查一次。Ctrl+C 停止。")
        try:
            while True:
                run_once(tokens, notify=notify)
                time.sleep(interval)
        except KeyboardInterrupt:
            print("\n已停止监控。")
        return 0
    # 默认 --once
    run_once(tokens, notify=notify)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
