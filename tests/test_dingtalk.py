"""钉钉机器人推送模块测试。

覆盖:加签算法、markdown 消息体构造、环境变量回退、发送结果判定。
不发真实网络请求(mock requests.post)。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import urllib.parse
from unittest.mock import MagicMock, patch

import pytest

from alerts import dingtalk


# --- 加签 sign_url -------------------------------------------------------

def test_sign_url_appends_timestamp_and_sign():
    webhook = "https://oapi.dingtalk.com/robot/send?access_token=abc"
    secret = "SECabc123"
    ts = 1718900000000

    url = dingtalk.sign_url(webhook, secret, ts)

    assert f"timestamp={ts}" in url
    assert "&sign=" in url
    # 原 webhook 已有 query，应以 & 续接而非再开 ?
    assert url.startswith(webhook + "&")


def test_sign_url_matches_dingtalk_algorithm():
    """签名必须与钉钉官方算法逐字节一致。"""
    webhook = "https://oapi.dingtalk.com/robot/send?access_token=abc"
    secret = "mysecret"
    ts = 1718900000000

    string_to_sign = f"{ts}\n{secret}"
    hmac_code = hmac.new(
        secret.encode("utf-8"), string_to_sign.encode("utf-8"), hashlib.sha256
    ).digest()
    expected_sign = urllib.parse.quote_plus(base64.b64encode(hmac_code))

    url = dingtalk.sign_url(webhook, secret, ts)
    sign = url.split("&sign=")[1]
    assert sign == expected_sign


def test_sign_url_uses_question_mark_when_no_query():
    url = dingtalk.sign_url("https://example.com/robot", "s", 1)
    assert "robot?timestamp=" in url


# --- 消息体构造 ----------------------------------------------------------

def test_build_markdown_payload_structure():
    payload = dingtalk.build_markdown_payload("标题", "# 正文\n- 一条")
    assert payload == {
        "msgtype": "markdown",
        "markdown": {"title": "标题", "text": "# 正文\n- 一条"},
    }


# --- send_markdown -------------------------------------------------------

def test_send_markdown_no_webhook_returns_false_without_request(monkeypatch):
    monkeypatch.delenv("DINGTALK_WEBHOOK", raising=False)
    monkeypatch.delenv("DINGTALK_SECRET", raising=False)
    with patch("alerts.dingtalk.requests.post") as mock_post:
        ok = dingtalk.send_markdown("t", "body")
    assert ok is False
    mock_post.assert_not_called()


def test_send_markdown_posts_signed_url_and_returns_true():
    resp = MagicMock()
    resp.json.return_value = {"errcode": 0, "errmsg": "ok"}
    with patch("alerts.dingtalk.requests.post", return_value=resp) as mock_post:
        ok = dingtalk.send_markdown(
            "晨报", "# Coin Quant", webhook="https://h/robot?access_token=x", secret="sec"
        )
    assert ok is True
    called_url = mock_post.call_args.args[0]
    assert "timestamp=" in called_url and "&sign=" in called_url
    payload = mock_post.call_args.kwargs["json"]
    assert payload["msgtype"] == "markdown"
    assert payload["markdown"]["text"] == "# Coin Quant"


def test_send_markdown_without_secret_uses_raw_webhook():
    resp = MagicMock()
    resp.json.return_value = {"errcode": 0}
    with patch("alerts.dingtalk.requests.post", return_value=resp) as mock_post:
        ok = dingtalk.send_markdown(
            "t", "b", webhook="https://h/robot?access_token=x", secret=""
        )
    assert ok is True
    called_url = mock_post.call_args.args[0]
    assert "sign=" not in called_url


def test_send_markdown_returns_false_on_dingtalk_error():
    resp = MagicMock()
    resp.json.return_value = {"errcode": 310000, "errmsg": "keyword not in content"}
    with patch("alerts.dingtalk.requests.post", return_value=resp):
        ok = dingtalk.send_markdown("t", "b", webhook="https://h/robot", secret="")
    assert ok is False


def test_send_markdown_returns_false_on_network_exception():
    with patch("alerts.dingtalk.requests.post", side_effect=Exception("timeout")):
        ok = dingtalk.send_markdown("t", "b", webhook="https://h/robot", secret="")
    assert ok is False
