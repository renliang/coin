"""验证 lifecycle 对 fib 空单的方向判断正确（TP/SL 转换 + 未实现盈亏符号）。

回归：旧逻辑用 signal_type == "顶背离" 判方向，会把 fib 空单（斐波回调空/结构突破空）
当成多单 —— 止盈止损方向反、盈亏符号反。
"""

import pytest

from scanner import lifecycle


def _set_signals(monkeypatch, signals):
    monkeypatch.setattr(lifecycle, "get_active_signals", lambda: signals)


def _capture_update(monkeypatch):
    """捕获 update_signal_lifecycle 的调用 (sig_id, state, kwargs)。"""
    calls = []
    monkeypatch.setattr(
        lifecycle, "update_signal_lifecycle",
        lambda sig_id, state, **kw: calls.append((sig_id, state, kw)),
    )
    return calls


@pytest.mark.parametrize("bearish_type", ["斐波回调空", "结构突破空", "顶背离"])
def test_bearish_tp_hit_when_price_falls(monkeypatch, bearish_type):
    # 空单：entry=100, TP=90(下方), SL=110(上方)。价格跌到 85 → 止盈 tp_hit。
    # bug 下会被当多单：current(85) >= tp(90) 为假，转而命中 SL → 误判 sl_hit。
    _set_signals(monkeypatch, [{
        "id": 1, "symbol": "X/USDT", "signal_type": bearish_type,
        "lifecycle_state": "entered", "current_price": 85.0,
        "entry_price": 100.0, "take_profit_price": 90.0, "stop_loss_price": 110.0,
    }])
    _capture_update(monkeypatch)
    result = lifecycle.check_lifecycle_transitions()
    assert result["tp_hit"] == 1
    assert result["sl_hit"] == 0


def test_bullish_tp_hit_when_price_rises(monkeypatch):
    # 多单：entry=100, TP=110(上方), SL=90(下方)。价格涨到 115 → tp_hit。
    _set_signals(monkeypatch, [{
        "id": 2, "symbol": "Y/USDT", "signal_type": "斐波回调多",
        "lifecycle_state": "entered", "current_price": 115.0,
        "entry_price": 100.0, "take_profit_price": 110.0, "stop_loss_price": 90.0,
    }])
    _capture_update(monkeypatch)
    result = lifecycle.check_lifecycle_transitions()
    assert result["tp_hit"] == 1
    assert result["sl_hit"] == 0


def test_bearish_unrealized_pnl_sign(monkeypatch):
    # fib 空单价格从 100 跌到 90 → 盈利 +10%（bug 会算成 -10%）。
    _set_signals(monkeypatch, [{
        "id": 3, "symbol": "Z/USDT", "signal_type": "斐波回调空",
        "lifecycle_state": "entered", "price": 100.0, "entry_price": 100.0,
    }])
    calls = _capture_update(monkeypatch)
    lifecycle.refresh_signal_prices(lambda sym: 90.0)
    assert calls, "应至少更新一次"
    assert calls[0][2]["unrealized_pnl_pct"] == pytest.approx(10.0)
