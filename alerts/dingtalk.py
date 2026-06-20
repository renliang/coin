"""钉钉自定义机器人推送。

把每日晨报(markdown)通过钉钉群机器人 webhook 推送到群里。

配置(环境变量,符合本项目 secret 走 env 的约定):
    DINGTALK_WEBHOOK   机器人 webhook 完整地址(含 access_token)
    DINGTALK_SECRET    安全设置「加签」的密钥(以 SEC 开头);
                       若机器人用「自定义关键词」安全模式则留空。

设计要点:
- 加签算法严格对齐钉钉官方(HMAC-SHA256 → base64 → urlencode)。
- 未配置 webhook 时静默跳过(返回 False),不抛异常、不发请求,
  方便本地/未配置环境下 serve 正常运行。
- 任何网络/接口错误都吞掉并返回 False,推送失败绝不影响主扫描流程。

用法:
    from alerts.dingtalk import send_markdown
    send_markdown("Coin Quant 晨报 2026-06-21", markdown_text)
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import time
import urllib.parse

import requests

ENV_WEBHOOK = "DINGTALK_WEBHOOK"
ENV_SECRET = "DINGTALK_SECRET"

DEFAULT_TIMEOUT = 10


def sign_url(webhook: str, secret: str, timestamp_ms: int) -> str:
    """对 webhook 加签,返回带 timestamp/sign 的完整 URL。

    钉钉官方算法: HMAC-SHA256(secret, "{ts}\\n{secret}") → base64 → urlencode。
    """
    string_to_sign = f"{timestamp_ms}\n{secret}"
    hmac_code = hmac.new(
        secret.encode("utf-8"),
        string_to_sign.encode("utf-8"),
        hashlib.sha256,
    ).digest()
    sign = urllib.parse.quote_plus(base64.b64encode(hmac_code))
    sep = "&" if "?" in webhook else "?"
    return f"{webhook}{sep}timestamp={timestamp_ms}&sign={sign}"


def build_markdown_payload(title: str, text: str) -> dict:
    """构造钉钉 markdown 类型消息体。title 用于通知栏摘要。"""
    return {"msgtype": "markdown", "markdown": {"title": title, "text": text}}


def send_markdown(
    title: str,
    text: str,
    *,
    webhook: str | None = None,
    secret: str | None = None,
    timeout: int = DEFAULT_TIMEOUT,
) -> bool:
    """推送一条 markdown 消息到钉钉。成功返回 True,否则 False。

    webhook/secret 缺省从环境变量读取;未配置 webhook 时静默跳过。
    """
    webhook = webhook if webhook is not None else os.environ.get(ENV_WEBHOOK, "")
    secret = secret if secret is not None else os.environ.get(ENV_SECRET, "")

    if not webhook:
        return False

    url = sign_url(webhook, secret, int(time.time() * 1000)) if secret else webhook

    try:
        resp = requests.post(
            url, json=build_markdown_payload(title, text), timeout=timeout
        )
        data = resp.json()
    except Exception:
        return False

    return data.get("errcode") == 0
