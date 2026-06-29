"""链上聪明钱信号 — 拉取 Binance Web3 公开端点并展示。

数据源: Binance Web3 公开 API (免 API key)
  POST https://web3.binance.com/.../signal/smart-money/ai
  Body: {"page":1,"pageSize":<limit>,"chainId":"<chainId>"}

设计原则:
  - 纯读远端公开端点, 不需要鉴权
  - 每条信号用 frozen dataclass 表示 (immutable)
  - 网络/超时/业务错误码/空数据都给清晰中文报错, 不静默吞错、不伪造数据
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import requests

_API_URL = (
    "https://web3.binance.com/bapi/defi/v1/public/wallet-direct/buw"
    "/wallet/web/signal/smart-money/ai"
)
_HEADERS = {
    "Content-Type": "application/json",
    "Accept-Encoding": "identity",
    "User-Agent": "binance-web3/1.1 (Skill)",
}
_TIMEOUT = 25  # 秒
_MAX_PAGE_SIZE = 100

# 链名 → Binance Web3 chainId 映射
_CHAIN_IDS = {
    "solana": "CT_501",
    "bsc": "56",
}

# 离场率 ≥ 此阈值时标记提醒 (聪明钱已大量离场)
_HIGH_EXIT_RATE = 80.0


class OnchainSignalError(Exception):
    """链上信号获取/解析失败（网络、超时、业务错误码等）。"""


@dataclass(frozen=True)
class SmartMoneySignal:
    """一条链上聪明钱信号（不可变）。"""

    ticker: str
    direction: str
    smart_money_count: int
    alert_price: float
    current_price: float
    max_gain: float
    exit_rate: float
    launch_platform: str
    status: str
    contract_address: str
    trigger_time_ms: int
    tags: tuple[str, ...]

    @property
    def trigger_time_str(self) -> str:
        if self.trigger_time_ms <= 0:
            return "—"
        return datetime.fromtimestamp(self.trigger_time_ms / 1000).strftime("%m-%d %H:%M")

    @property
    def high_exit(self) -> bool:
        return self.exit_rate >= _HIGH_EXIT_RATE


def _to_float(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _to_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _extract_tags(token_tag: Any) -> tuple[str, ...]:
    """tokenTag 是嵌套 dict, 各分组 value 是 list, 元素含 tagName。"""
    if not isinstance(token_tag, dict):
        return ()
    names: list[str] = []
    for group in token_tag.values():
        if not isinstance(group, list):
            continue
        for item in group:
            if isinstance(item, dict):
                name = item.get("tagName")
                if name:
                    names.append(str(name))
    return tuple(names)


def _parse_signal(raw: dict) -> SmartMoneySignal:
    return SmartMoneySignal(
        ticker=str(raw.get("ticker", "?")),
        direction=str(raw.get("direction", "")).lower(),
        smart_money_count=_to_int(raw.get("smartMoneyCount")),
        alert_price=_to_float(raw.get("alertPrice")),
        current_price=_to_float(raw.get("currentPrice")),
        max_gain=_to_float(raw.get("maxGain")),
        exit_rate=_to_float(raw.get("exitRate")),
        launch_platform=str(raw.get("launchPlatform", "") or "—"),
        status=str(raw.get("status", "") or "—"),
        contract_address=str(raw.get("contractAddress", "") or ""),
        trigger_time_ms=_to_int(raw.get("signalTriggerTime")),
        tags=_extract_tags(raw.get("tokenTag")),
    )


def resolve_chain_id(chain: str) -> str:
    """链名 → chainId, 不识别时报错。"""
    chain_id = _CHAIN_IDS.get(chain.lower())
    if chain_id is None:
        supported = ", ".join(sorted(_CHAIN_IDS))
        raise OnchainSignalError(f"不支持的链: {chain}（支持: {supported}）")
    return chain_id


def fetch_smart_money(chain: str = "solana", limit: int = 20) -> tuple[list[SmartMoneySignal], dict]:
    """拉取链上聪明钱信号, 返回 (信号列表, 原始 JSON)。

    网络失败/超时/业务错误码非 000000 时抛 OnchainSignalError。
    """
    chain_id = resolve_chain_id(chain)
    page_size = max(1, min(limit, _MAX_PAGE_SIZE))
    body = {"page": 1, "pageSize": page_size, "chainId": chain_id}

    try:
        resp = requests.post(_API_URL, headers=_HEADERS, json=body, timeout=_TIMEOUT)
    except requests.Timeout as e:
        raise OnchainSignalError(f"请求超时（>{_TIMEOUT}s）: {e}") from e
    except requests.RequestException as e:
        raise OnchainSignalError(f"网络请求失败: {e}") from e

    if resp.status_code != 200:
        raise OnchainSignalError(f"HTTP {resp.status_code}: {resp.text[:200]}")

    try:
        payload = resp.json()
    except ValueError as e:
        raise OnchainSignalError(f"响应非合法 JSON: {resp.text[:200]}") from e

    code = payload.get("code")
    if code != "000000" or not payload.get("success", False):
        msg = payload.get("message") or payload.get("messageDetail") or "未知错误"
        raise OnchainSignalError(f"接口返回错误 code={code}: {msg}")

    raw_list = payload.get("data") or []
    if not isinstance(raw_list, list):
        raise OnchainSignalError(f"响应 data 字段格式异常: {type(raw_list).__name__}")

    signals = [_parse_signal(r) for r in raw_list if isinstance(r, dict)]
    return signals, payload


def _filter_signals(
    signals: list[SmartMoneySignal],
    direction: str | None,
    min_smart_money: int | None,
) -> list[SmartMoneySignal]:
    out = signals
    if direction:
        out = [s for s in out if s.direction == direction.lower()]
    if min_smart_money is not None:
        out = [s for s in out if s.smart_money_count >= min_smart_money]
    return out


def _format_signal(rank: int, s: SmartMoneySignal) -> str:
    dir_icon = {"buy": "🟢买", "sell": "🔴卖"}.get(s.direction, s.direction or "?")
    fmt = "{:,.6f}" if s.current_price < 1 else "{:,.4f}"
    price_flow = f"${fmt.format(s.alert_price)} → ${fmt.format(s.current_price)}"
    exit_flag = "  ⚠️离场率高" if s.high_exit else ""
    addr = s.contract_address or "—"

    lines = [
        f"{rank}. {s.ticker}  {dir_icon}  聪明钱 {s.smart_money_count}",
        f"   触发→现价: {price_flow}",
        f"   最大涨幅: {s.max_gain:g}x   离场率: {s.exit_rate:g}%{exit_flag}",
        f"   平台: {s.launch_platform}   状态: {s.status}   时间: {s.trigger_time_str}",
        f"   合约: {addr}",
    ]
    if s.tags:
        lines.append(f"   标签: {', '.join(s.tags)}")
    return "\n".join(lines)


def run_onchain_signal_cli(
    chain: str = "solana",
    limit: int = 20,
    direction: str | None = None,
    min_smart_money: int | None = None,
    as_json: bool = False,
) -> None:
    """CLI 入口, 由 cli/__init__.py 调用。"""
    try:
        signals, payload = fetch_smart_money(chain=chain, limit=limit)
    except OnchainSignalError as e:
        print(f"[onchain] 获取失败: {e}")
        return

    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return

    filtered = _filter_signals(signals, direction, min_smart_money)

    print(f"\n📡 链上聪明钱信号 — {chain}（拉取 {len(signals)} 条，展示 {len(filtered)} 条）\n")
    if not filtered:
        print("_无符合条件的信号（调整 --direction / --min-smart-money，或换条链试试）_\n")
        return

    for i, sig in enumerate(filtered, 1):
        print(_format_signal(i, sig))
        print()
