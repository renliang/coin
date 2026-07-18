import numpy as np
import pandas as pd
import pytest

from scanner.backtest import (
    MODE_E0V1E,
    MODE_MACD,
    MODE_SMC,
    VALID_MODES,
    BacktestHit,
    compute_stats,
    format_stats,
    run_backtest,
    simulate_bracket_exit,
    simulate_e0v1e_exit,
    simulate_macd_exit,
    split_hits_by_median_date,
)
from scanner.e0v1e_detector import DEFAULT_CFG


def _make_klines(closes: list[float], freq: str = "5min") -> pd.DataFrame:
    n = len(closes)
    s = pd.Series(closes, dtype=float)
    return pd.DataFrame({
        "timestamp": pd.date_range("2026-01-01", periods=n, freq=freq),
        "open": s.shift(1).fillna(s.iloc[0]),
        "high": s * 1.003,
        "low": s * 0.997,
        "close": s,
        "volume": [1000.0] * n,
    })


# ─── simulate_e0v1e_exit ─────────────────────────────────────────────────

def test_e0v1e_exit_fastk_profit():
    """盈利时 fastk 超阈值 → 收盘获利离场。"""
    entry = 100.0
    closes = np.array([100.5, 101.0, 102.0])
    highs = closes + 0.2
    lows = closes - 0.2
    fastk = np.array([50.0, 60.0, 90.0])
    cci = np.array([0.0, 0.0, 0.0])
    sim = simulate_e0v1e_exit(highs, lows, closes, fastk, cci, entry, DEFAULT_CFG)
    assert sim.exit_reason == "fastk_profit"
    assert sim.return_pct > 0
    assert sim.exit_idx == 3


def test_e0v1e_exit_trailing():
    """涨超 +3% 启动跟踪，从峰值回撤 0.2% 触发。"""
    entry = 100.0
    highs = np.array([101.0, 104.0, 104.0])
    lows = np.array([100.5, 103.0, 103.0])   # 峰值 104 → 103.792 触发
    closes = np.array([100.8, 103.9, 103.2])
    fastk = np.zeros(3)
    cci = np.zeros(3)
    sim = simulate_e0v1e_exit(highs, lows, closes, fastk, cci, entry, DEFAULT_CFG)
    assert sim.exit_reason == "trailing"
    assert sim.return_pct > 0.03


def test_e0v1e_exit_hard_stop():
    entry = 100.0
    closes = np.array([90.0, 70.0])
    highs = closes + 1
    lows = closes - 1
    sim = simulate_e0v1e_exit(highs, lows, closes, np.zeros(2), np.zeros(2), entry, DEFAULT_CFG)
    assert sim.exit_reason == "stop_loss"
    assert abs(sim.return_pct + DEFAULT_CFG["hard_stop_loss"]) < 1e-9


def test_e0v1e_exit_cci_loss():
    """小亏（>-3%）时 cci>80 → 提前离场。"""
    entry = 100.0
    closes = np.array([99.5, 99.0])
    highs = closes + 0.2
    lows = closes - 0.2
    fastk = np.array([50.0, 50.0])
    cci = np.array([0.0, 100.0])
    sim = simulate_e0v1e_exit(highs, lows, closes, fastk, cci, entry, DEFAULT_CFG)
    assert sim.exit_reason == "cci_loss"
    assert -0.03 < sim.return_pct < 0


def test_e0v1e_exit_time():
    entry = 100.0
    n = 5
    closes = np.full(n, 100.1)
    cfg = {**DEFAULT_CFG, "max_hold_bars": n}
    sim = simulate_e0v1e_exit(closes + 0.1, closes - 0.1, closes, np.zeros(n), np.zeros(n), entry, cfg)
    assert sim.exit_reason == "time"
    assert sim.exit_idx == n


def test_e0v1e_exit_no_data():
    sim = simulate_e0v1e_exit(np.array([]), np.array([]), np.array([]),
                              np.array([]), np.array([]), 100.0, DEFAULT_CFG)
    assert sim.exit_reason == "no_data"


# ─── simulate_bracket_exit ───────────────────────────────────────────────

def test_bracket_long_take_profit():
    sim = simulate_bracket_exit(
        highs=np.array([101.0, 105.0]), lows=np.array([99.5, 102.0]),
        closes=np.array([100.5, 104.0]),
        entry_price=100.0, stop_loss=98.0, take_profit=104.0, max_hold_bars=10,
    )
    assert sim.exit_reason == "take_profit"
    assert abs(sim.return_pct - 0.04) < 1e-9


def test_bracket_long_stop_loss_conservative_same_bar():
    """同一根 bar 双触发按止损计（保守）。"""
    sim = simulate_bracket_exit(
        highs=np.array([106.0]), lows=np.array([97.0]), closes=np.array([100.0]),
        entry_price=100.0, stop_loss=98.0, take_profit=104.0, max_hold_bars=10,
    )
    assert sim.exit_reason == "stop_loss"


def test_bracket_short_directions():
    sim = simulate_bracket_exit(
        highs=np.array([100.5, 101.0]), lows=np.array([99.0, 95.0]),
        closes=np.array([100.0, 96.0]),
        entry_price=100.0, stop_loss=103.0, take_profit=96.0, max_hold_bars=10,
        is_short=True,
    )
    assert sim.exit_reason == "take_profit"
    assert abs(sim.return_pct - 0.04) < 1e-9


def test_bracket_time_exit():
    sim = simulate_bracket_exit(
        highs=np.array([101.0] * 3), lows=np.array([99.5] * 3),
        closes=np.array([100.2] * 3),
        entry_price=100.0, stop_loss=98.0, take_profit=104.0, max_hold_bars=3,
    )
    assert sim.exit_reason == "time"


# ─── run_backtest 集成 ───────────────────────────────────────────────────

def _oversold_wave_df(n_waves: int = 3) -> pd.DataFrame:
    """多次「陡升→急跌→回升」波，让 e0v1e 有多个入场点。"""
    closes: list[float] = [100.0]
    for _ in range(n_waves):
        p = closes[-1]
        closes += list(p * np.cumprod([1.006] * 120))           # 陡升
        peak = closes[-1]
        closes += list(peak * np.cumprod([(1 - 0.06) ** (1 / 5)] * 5))  # 急跌 6%
        closes += list(np.linspace(closes[-1], peak * 0.99, 60))        # 回升
    return _make_klines(closes)


def test_run_backtest_e0v1e_finds_hits():
    klines = {"AAA/USDT": _oversold_wave_df()}
    hits = run_backtest(klines, {"btc_gate": {"enabled": False}}, mode=MODE_E0V1E)
    assert len(hits) >= 1
    h = hits[0]
    assert h.mode == MODE_E0V1E
    assert h.exit_reason in ("fastk_profit", "trailing", "cci_loss", "stop_loss", "time", "no_data")
    assert h.signal_type in ("buy_1", "buy_new")


def test_run_backtest_e0v1e_cooldown_dedup():
    """冷却期内不重复入场：命中间隔 ≥ cooldown_bars。"""
    klines = {"AAA/USDT": _oversold_wave_df()}
    config = {"btc_gate": {"enabled": False}, "e0v1e": {"cooldown_bars": 96}}
    hits = run_backtest(klines, config, mode=MODE_E0V1E)
    times = [pd.Timestamp(h.detect_date) for h in hits]
    for a, b in zip(times, times[1:]):
        assert (b - a) >= pd.Timedelta(minutes=5 * 96)


def test_run_backtest_btc_gate_blocks_long():
    """BTC 全程走熊时（低于 EMA），e0v1e 多头信号应被拦截。"""
    sym_df = _oversold_wave_df()
    n = len(sym_df)
    btc_df = _make_klines(list(np.linspace(60000, 40000, n)))  # 持续阴跌 → 熊市
    klines = {"AAA/USDT": sym_df, "BTC/USDT": btc_df}
    hits_gated = run_backtest(klines, {"btc_gate": {"enabled": True}}, mode=MODE_E0V1E)
    hits_free = run_backtest(klines, {"btc_gate": {"enabled": False}}, mode=MODE_E0V1E)
    gated_aaa = [h for h in hits_gated if h.symbol == "AAA/USDT"]
    free_aaa = [h for h in hits_free if h.symbol == "AAA/USDT"]
    assert len(free_aaa) > 0
    assert len(gated_aaa) < len(free_aaa)


def test_run_backtest_smc_smoke():
    """SMC 回测在随机游走数据上跑通不抛异常。"""
    rng = np.random.default_rng(7)
    closes = list(100 * np.exp(np.cumsum(rng.normal(0, 0.012, 400))))
    klines = {"BBB/USDT": _make_klines(closes, freq="4h")}
    hits = run_backtest(klines, {"btc_gate": {"enabled": False}}, mode=MODE_SMC)
    for h in hits:
        assert h.mode == MODE_SMC
        assert h.exit_reason in ("stop_loss", "take_profit", "time", "no_data")


def test_run_backtest_invalid_mode():
    with pytest.raises(ValueError):
        run_backtest({}, {}, mode="fib")
    assert VALID_MODES == ("e0v1e", "smc", "macd")


# ─── 统计 ────────────────────────────────────────────────────────────────

def _hit(ret: float | None, reason: str = "fastk_profit", date: str = "2026-01-01") -> BacktestHit:
    return BacktestHit(
        symbol="X/USDT", detect_date=date, score=0.5,
        exit_reason=reason, exit_return=ret, bars_held=10,
        returns={"1h": ret},
    )


def test_compute_stats_exit_based():
    hits = [_hit(0.02), _hit(0.03), _hit(-0.01, reason="cci_loss"), _hit(None, reason="no_data")]
    stats = compute_stats(hits)
    assert stats["total_hits"] == 4
    assert stats["exit"]["count"] == 3
    assert abs(stats["exit"]["win_rate"] - 2 / 3) < 1e-9
    assert "cci_loss" in stats["by_exit_reason"]
    assert stats["horizon"]["1h"]["count"] == 3


def test_format_stats_renders():
    hits = [_hit(0.02), _hit(-0.01, reason="stop_loss")]
    out = format_stats(compute_stats(hits))
    assert "出场模拟统计" in out
    assert "按出场原因" in out
    assert "固定持有期对照" in out


def test_split_hits_by_median_date():
    hits = [_hit(0.01, date=f"2026-01-0{i}") for i in range(1, 5)]
    early, late = split_hits_by_median_date(hits)
    assert len(early) == 2 and len(late) == 2


# ─── macd 回测 ───────────────────────────────────────────────────────────

def _macd_klines():
    # 上涨→浅回调→再上放量(零轴上金叉命中)→回落跌破SMA(触发 sma_break 出场)
    closes = (
        [100.0]*10
        + list(np.linspace(100, 135, 30))
        + list(np.linspace(135, 128, 7))
        + list(np.linspace(128, 150, 15))
        + list(np.linspace(150, 120, 15))
    )
    n = len(closes)
    vols = [1.0]*n
    for k in range(47, 62):
        vols[k] = 3.0
    s = pd.Series(closes, dtype=float)
    return pd.DataFrame({
        "timestamp": pd.date_range("2026-01-01", periods=n, freq="1D"),
        "open": s, "high": s*1.01, "low": s*0.99, "close": s, "volume": pd.Series(vols),
    })


def test_simulate_macd_exit_sma_break():
    # 入场后价格跌破 SMA20 → 次日开盘出场
    closes = np.array([100.0, 101.0, 95.0, 96.0])
    sma20 = np.array([98.0, 98.0, 98.0, 98.0])
    opens = np.array([100.0, 101.0, 95.0, 94.0])
    sim = simulate_macd_exit(closes, sma20, opens, entry_price=100.0, max_hold_bars=10)
    assert sim.exit_reason == "sma_break"
    assert sim.exit_price == 94.0            # closes[2]<sma → 次日 opens[3]


def test_run_backtest_macd_smoke():
    klines = {"AAA/USDT": _macd_klines()}
    hits = run_backtest(klines, {"btc_gate": {"enabled": False}}, mode=MODE_MACD)
    assert len(hits) >= 1                      # 构造数据应至少 1 次命中
    assert all(h.mode == MODE_MACD for h in hits)
    assert all(h.signal_type == "MACD金叉" for h in hits)
    assert any(h.exit_reason == "sma_break" for h in hits)   # 回落跌破SMA → 生死线出场


def test_run_backtest_macd_btc_gate_blocks_long():
    # BTC<EMA → 禁多，macd(纯多)应 0 命中
    btc_bear = pd.DataFrame({
        "timestamp": pd.date_range("2026-01-01", periods=60, freq="1D"),
        "open":[50000.0]*40+list(np.linspace(50000,46000,20)),
        "high":[50500.0]*60, "low":[49500.0]*60,
        "close":[50000.0]*40+list(np.linspace(50000,46000,20)),
        "volume":[1.0]*60,
    })
    klines = {"BTC/USDT": btc_bear, "AAA/USDT": _macd_klines()}
    hits = run_backtest(klines, {"btc_gate": {"enabled": True}}, mode=MODE_MACD)
    assert all(h.symbol != "AAA/USDT" for h in hits) or hits == []
