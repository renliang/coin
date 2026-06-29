"""验证 backtest/optimize CLI 在 fib 模式拉取 4h K线，日线模式仍拉日线。

不触网：monkeypatch fetch_klines_batch 捕获参数，返回空 dict 让 CLI 早退。
"""
import main as m
from scanner.signal import SignalConfig


def _fake_batch_factory(captured):
    def fake_batch(symbols, **kwargs):
        captured.clear()
        captured.update(kwargs)
        return {}  # 空 → run_backtest 无命中，CLI 打印提示并提前返回

    return fake_batch


def test_backtest_cli_fib_fetches_4h(monkeypatch):
    captured = {}
    monkeypatch.setattr(m, "fetch_futures_symbols", lambda *a, **k: ["AAA/USDT"])
    monkeypatch.setattr(m, "fetch_klines_batch", _fake_batch_factory(captured))

    m.run_backtest_cli({}, SignalConfig(), days=180, mode="fib")

    assert captured.get("timeframe") == "4h"
    assert captured.get("limit") == min(180 * 6, 1500)
    assert "days" not in captured


def test_backtest_cli_rebound_fetches_4h(monkeypatch):
    captured = {}
    monkeypatch.setattr(m, "fetch_futures_symbols", lambda *a, **k: ["AAA/USDT"])
    monkeypatch.setattr(m, "fetch_klines_batch", _fake_batch_factory(captured))

    m.run_backtest_cli({}, SignalConfig(), days=180, mode="rebound")

    assert captured.get("timeframe") == "4h"
    assert captured.get("limit") == min(180 * 6, 1500)
    assert "days" not in captured


def test_optimize_cli_fib_fetches_4h(monkeypatch):
    captured = {}
    monkeypatch.setattr(m, "fetch_futures_symbols", lambda *a, **k: ["AAA/USDT"])
    monkeypatch.setattr(m, "fetch_klines_batch", _fake_batch_factory(captured))

    m.run_optimize_cli({}, SignalConfig(), days=180, mode="fib")

    assert captured.get("timeframe") == "4h"
    assert captured.get("limit") == min(180 * 6, 1500)
    assert "days" not in captured


def test_optimize_cli_rejects_non_fib(monkeypatch):
    """optimize 仅支持 fib：非 fib 模式直接返回，不拉取任何 K 线。"""
    captured = {}
    monkeypatch.setattr(m, "fetch_futures_symbols", lambda *a, **k: ["AAA/USDT"])
    monkeypatch.setattr(m, "fetch_klines_batch", _fake_batch_factory(captured))

    m.run_optimize_cli({}, SignalConfig(), days=180, mode="rebound")

    assert captured == {}  # 未触发取数
