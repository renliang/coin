import numpy as np
import pandas as pd

from scanner.backtest import VALID_MODES, run_backtest


def test_fib_in_valid_modes():
    assert "fib" in VALID_MODES


def _make_fib_klines() -> pd.DataFrame:
    """构造一个能可靠触发 fib 命中的 kline DataFrame。

    结构：下降→pivot low(~98)→zigzag 上涨→pivot high(200)→回撤→
    看涨 pin bar 落在 0.618 回调位(~137)，共 41 根 K 线。
    滑动窗口从第 40 根开始扫，最后一根即为 pin bar 命中。
    """
    lst: list[list[float]] = [[], [], [], [], []]  # open, high, low, close, vol

    def add_bar(o: float, h: float, l: float, c: float, v: float = 100.0) -> None:
        lst[0].append(o); lst[1].append(h); lst[2].append(l)
        lst[3].append(c); lst[4].append(v)

    # bars 0-5: 下跌至 pivot low（bar 3 约 98，左右各 3 根满足确认要求）
    for p in [110.0, 105.0, 102.0, 100.0, 103.0, 106.0]:
        add_bar(p, p + 2, p - 2, p)

    # bars 6-34: 仅提供上行结构（终点约 175）；pivot high 在 bar 35 显式置为 200
    base = 106.0
    for i in range(29):
        p = base - 3.0 if i % 5 == 4 else base + 3.5
        base = p
        add_bar(p, p + 2, p - 2, p)

    # bar 35: 明确的 pivot high（high=200，左右各 3 根均低于它）
    add_bar(198.0, 200.0, 196.0, 199.0)

    # bars 36-39: pivot high 右侧确认 + 回撤（pivot_right=3 需要 3 根）
    for p in [195.0, 190.0, 183.0, 142.0]:
        add_bar(p, p + 1, p - 1, p)

    # bar 40: 看涨 pin bar，收盘 138 落在 0.618 fib 位 ~136.96（容差 1.5%）
    # low=98, high=200 → 0.618 回调 = 200 - 0.618*(200-98) = 136.96
    # body=|138-136|=2, full=22, lower_wick=min(136,138)-120=16
    # 16>=2*body(4)✓  16>=0.5*22=11✓  close_pos=(138-120)/22=0.82>=2/3✓ → bullish pin ✓
    add_bar(136.0, 142.0, 120.0, 138.0, v=500.0)

    n = len(lst[0])
    ts = pd.date_range("2025-01-01", periods=n, freq="D")
    return pd.DataFrame({
        "timestamp": ts,
        "open": lst[0], "high": lst[1], "low": lst[2],
        "close": lst[3], "volume": lst[4],
    })


def test_run_fib_backtest_smoke():
    hits = run_backtest(
        {"AAA/USDT": _make_fib_klines()},
        config={"fib": {"pivot_left": 3, "pivot_right": 3}},
        mode="fib",
    )
    assert isinstance(hits, list)
    assert len(hits) >= 1


def test_fib_backtest_hit_records_full_components():
    from scanner.backtest import MODE_FIB
    hits = run_backtest(
        {"TEST/USDT": _make_fib_klines()},
        config={"fib": {"pivot_left": 3, "pivot_right": 3}},
        mode=MODE_FIB,
    )
    assert hits, "应至少有一个 fib 命中"
    ex = hits[0].extras
    assert "pa_strength" in ex
    assert "structure_aligned" in ex
    assert "pattern" in ex and "signal_type" in ex and "fib_ratio" in ex
    assert isinstance(ex["structure_aligned"], bool)


def test_fib_backtest_btc_filter_drops_downtrend_longs(monkeypatch):
    import scanner.backtest as bt
    from scanner.backtest import BacktestHit, MODE_FIB

    def mk(sym, date, stype):
        return BacktestHit(sym, date, 0, 0.0, 1.0, 0.9, {"3d": 0.0}, mode=MODE_FIB,
                           extras={"signal_type": stype, "pattern": "pin", "fib_ratio": 0.5,
                                   "pa_strength": 1.0, "structure_aligned": True, "volume_ratio": 1.0})
    hits = [mk("A/USDT", "2026-01-10", "斐波回调多"),   # 逆势多单
            mk("B/USDT", "2026-01-20", "斐波回调多"),   # 顺势多单
            mk("C/USDT", "2026-01-10", "斐波回调空")]   # 逆势空单
    monkeypatch.setattr(bt, "_sliding_backtest", lambda *a, **k: list(hits))
    monkeypatch.setattr(bt, "_build_btc_bullish_map",
                        lambda klines, ema: {"2026-01-10": False, "2026-01-20": True})
    out = bt._run_fib_backtest({}, {"fib": {"btc_filter": True, "btc_ema": 50}})
    syms = {h.symbol for h in out}
    assert "A/USDT" not in syms
    assert "B/USDT" in syms
    assert "C/USDT" in syms


def test_fib_backtest_btc_filter_off_keeps_all(monkeypatch):
    import scanner.backtest as bt
    from scanner.backtest import BacktestHit, MODE_FIB
    hits = [BacktestHit("A/USDT", "2026-01-10", 0, 0.0, 1.0, 0.9, {"3d": 0.0}, mode=MODE_FIB,
                        extras={"signal_type": "斐波回调多", "pattern": "pin", "fib_ratio": 0.5,
                                "pa_strength": 1.0, "structure_aligned": True, "volume_ratio": 1.0})]
    monkeypatch.setattr(bt, "_sliding_backtest", lambda *a, **k: list(hits))
    out = bt._run_fib_backtest({}, {"fib": {"btc_filter": False}})
    assert len(out) == 1


def test_fib_backtest_btc_filter_no_data_degrades(monkeypatch):
    # btc_filter 开但 _build_btc_bullish_map 返回空（无 BTC 数据）→ 不过滤
    import scanner.backtest as bt
    from scanner.backtest import BacktestHit, MODE_FIB
    hits = [BacktestHit("A/USDT", "2026-01-10", 0, 0.0, 1.0, 0.9, {"3d": 0.0}, mode=MODE_FIB,
                        extras={"signal_type": "斐波回调多", "pattern": "pin", "fib_ratio": 0.5,
                                "pa_strength": 1.0, "structure_aligned": True, "volume_ratio": 1.0})]
    monkeypatch.setattr(bt, "_sliding_backtest", lambda *a, **k: list(hits))
    monkeypatch.setattr(bt, "_build_btc_bullish_map", lambda klines, ema: {})
    out = bt._run_fib_backtest({}, {"fib": {"btc_filter": True}})
    assert len(out) == 1  # 退化为不过滤
