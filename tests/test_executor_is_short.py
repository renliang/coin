"""验证 execute_trade 的 is_short 参数决定开仓方向，且向后兼容旧的 signal_type 逻辑。"""

from unittest.mock import MagicMock

import pytest

from scanner.signal import TradeSignal
from scanner.trader import executor


def _signal(signal_type=""):
    return TradeSignal(
        symbol="OPN/USDT", price=0.222, score=0.0, drop_pct=0.0, volume_ratio=0.0,
        window_days=0, entry_price=0.222, stop_loss_price=0.206, take_profit_price=0.293,
        hold_days=0, signal_type=signal_type, mode="manual",
    )


@pytest.fixture
def patched(monkeypatch):
    """把落库函数替换为 no-op，position_side_params 返回空。"""
    monkeypatch.setattr(executor, "save_order", lambda **k: None)
    monkeypatch.setattr(executor, "save_position", lambda **k: None)
    monkeypatch.setattr(executor, "update_order_status", lambda *a, **k: None)
    monkeypatch.setattr(executor, "position_side_params", lambda is_short, ex: {})


def _mock_exchange():
    ex = MagicMock()
    ex.create_order.return_value = {"id": "OID"}
    return ex


def test_is_short_true_opens_sell(patched):
    ex = _mock_exchange()
    executor.execute_trade(ex, _signal(), amount=100.0, leverage=3, is_short=True)
    first = ex.create_order.call_args_list[0]
    assert first.kwargs["side"] == "sell"


def test_is_short_false_opens_buy(patched):
    ex = _mock_exchange()
    executor.execute_trade(ex, _signal(), amount=100.0, leverage=3, is_short=False)
    first = ex.create_order.call_args_list[0]
    assert first.kwargs["side"] == "buy"


def test_backward_compat_uses_signal_type(patched):
    # 不传 is_short → 沿用旧逻辑：signal_type == "顶背离" 即做空
    ex = _mock_exchange()
    executor.execute_trade(ex, _signal(signal_type="顶背离"), amount=100.0, leverage=3)
    first = ex.create_order.call_args_list[0]
    assert first.kwargs["side"] == "sell"


@pytest.mark.parametrize("bearish_type", ["斐波回调空", "结构突破空", "看空结构"])
def test_fib_bearish_without_is_short_opens_sell(patched, bearish_type):
    # 不传 is_short 时，所有看空类型（含 fib 空单）都应做空（sell）。
    # 回归：旧逻辑只认 "顶背离"，会把 fib 空单错误地开成 buy（做多）。
    ex = _mock_exchange()
    executor.execute_trade(ex, _signal(signal_type=bearish_type), amount=100.0, leverage=3)
    first = ex.create_order.call_args_list[0]
    assert first.kwargs["side"] == "sell"


@pytest.mark.parametrize("bullish_type", ["斐波回调多", "结构突破多", ""])
def test_bullish_without_is_short_opens_buy(patched, bullish_type):
    # 多单与空字符串在不传 is_short 时应做多（buy）。
    ex = _mock_exchange()
    executor.execute_trade(ex, _signal(signal_type=bullish_type), amount=100.0, leverage=3)
    first = ex.create_order.call_args_list[0]
    assert first.kwargs["side"] == "buy"
