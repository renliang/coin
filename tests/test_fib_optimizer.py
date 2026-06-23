from scanner.backtest import BacktestHit, MODE_FIB
from scanner.optimize.fib_optimizer import optimize_fib_params, _win_rate_for_params, FibParams, rescore_hit


def _feat(pattern="pin", signal_type="斐波回调多", fib_ratio=0.5,
          pa_strength=1.0, volume_ratio=1.5, structure_aligned=True):
    return {"pattern": pattern, "signal_type": signal_type, "fib_ratio": fib_ratio,
            "pa_strength": pa_strength, "volume_ratio": volume_ratio,
            "structure_aligned": structure_aligned}


def test_rescore_default_matches_linear_sum():
    p = FibParams(w_pa=0.35, w_fib=0.25, w_vol=0.25, w_struct=0.15,
                  golden_zone_lo=0.5, golden_zone_hi=0.618, volume_spike_ratio=1.2,
                  pattern_mult={}, type_mult={}, min_score=0.8)
    # pin/0.5 黄金区 → fib_sub=1.0; vol 1.5 与 spike 1.2 → vol_score=? ; struct=1.0; pa=1.0
    # base = 0.35*1.0 + 0.25*1.0 + 0.25*vol_score + 0.15*1.0
    from scanner.fib_detector import volume_ratio_score, _fib_score
    expected_vol = volume_ratio_score(1.5, 1.2)
    expected = 0.35*1.0 + 0.25*1.0 + 0.25*expected_vol + 0.15*1.0
    s = rescore_hit(_feat(), p)
    assert abs(s - min(1.0, expected)) < 1e-9


def test_rescore_applies_multipliers():
    p = FibParams(w_pa=0.35, w_fib=0.25, w_vol=0.25, w_struct=0.15,
                  golden_zone_lo=0.5, golden_zone_hi=0.618, volume_spike_ratio=1.2,
                  pattern_mult={"mss": 0.7}, type_mult={"结构突破多": 0.8},
                  min_score=0.8)
    from scanner.fib_detector import volume_ratio_score
    base = 0.35*1.0 + 0.25*1.0 + 0.25*volume_ratio_score(1.5,1.2) + 0.15*0.5  # struct not aligned
    expected = min(1.0, base * 0.7 * 0.8)
    s = rescore_hit(_feat(pattern="mss", signal_type="结构突破多", structure_aligned=False), p)
    assert abs(s - expected) < 1e-9


# ─── optimize_fib_params / _win_rate_for_params tests ───────────────────────

def _hit(date, ret3, pattern="pin", stype="斐波回调多", fib_ratio=0.5,
         pa=1.0, vol=1.5, struct=True):
    return BacktestHit(
        symbol="X/USDT", detect_date=date, window_days=0, drop_pct=0.0,
        volume_ratio=vol, score=0.9, returns={"3d": ret3}, mode=MODE_FIB,
        extras={"pattern": pattern, "signal_type": stype, "fib_ratio": fib_ratio,
                "pa_strength": pa, "structure_aligned": struct, "volume_ratio": vol},
    )


def test_optimize_finds_positive_winrate():
    hits = ([_hit(f"2026-01-{d:02d}", 0.05) for d in range(1, 21)]
            + [_hit(f"2026-03-{d:02d}", 0.04) for d in range(1, 21)])
    res = optimize_fib_params(hits, n_trials=20, min_samples=5)
    assert isinstance(res, FibParams)
    assert res.n_qualified > 0
    assert res.val_win_rate == 1.0  # 全为正收益，合格集胜率必为 1.0
    for v in list(res.pattern_mult.values()) + list(res.type_mult.values()):
        assert 0.7 <= v <= 1.2


def test_degenerate_few_samples_penalized():
    hits = [_hit(f"2026-01-{d:02d}", 0.1) for d in range(1, 6)]
    p = FibParams(0.35, 0.25, 0.25, 0.15, 0.5, 0.618, 1.2, {}, {}, min_score=0.0)
    assert _win_rate_for_params(hits, p, min_samples=30) is None


# ─── JSON persistence tests ──────────────────────────────────────────────────

def test_save_load_roundtrip(tmp_path):
    from scanner.optimize.fib_optimizer import save_fib_params, load_fib_params, FibParams
    p = FibParams(0.35, 0.25, 0.25, 0.15, 0.5, 0.618, 1.2,
                  {"pin": 1.1}, {"斐波回调多": 0.9}, 0.8)
    path = tmp_path / "fib_optimized.json"
    save_fib_params(p, str(path))
    got = load_fib_params(str(path))
    assert got.pattern_mult["pin"] == 1.1
    assert got.min_score == 0.8
    assert got.type_mult["斐波回调多"] == 0.9


def test_load_missing_returns_none(tmp_path):
    from scanner.optimize.fib_optimizer import load_fib_params
    assert load_fib_params(str(tmp_path / "nope.json")) is None


def test_load_corrupt_returns_none(tmp_path):
    from scanner.optimize.fib_optimizer import load_fib_params
    bad = tmp_path / "bad.json"
    bad.write_text("{not json")
    assert load_fib_params(str(bad)) is None


# ─── winsorized expected return tests ────────────────────────────────────────

def test_winsor_mean_caps_outliers():
    from scanner.optimize.fib_optimizer import _winsor_mean
    vals = [0.05, 0.05, 0.05, 3.0]
    assert abs(_winsor_mean(vals, cap=0.5) - (0.05 + 0.05 + 0.05 + 0.5) / 4) < 1e-9


def test_winrate_result_has_winsor_mean():
    from scanner.optimize.fib_optimizer import _win_rate_for_params, FibParams
    hits = [_hit(f"2026-01-{d:02d}", 0.05) for d in range(1, 12)]
    p = FibParams(0.35, 0.25, 0.25, 0.15, 0.5, 0.618, 1.2, {}, {}, min_score=0.0)
    res = _win_rate_for_params(hits, p, min_samples=5)
    assert res is not None
    assert hasattr(res, "winsor_mean")
    assert abs(res.winsor_mean - 0.05) < 1e-9  # 全 +5% → winsor 均值 0.05


# ─── 过拟合守卫 (guards) tests ────────────────────────────────────────────────

def test_is_healthy_rejects_zero_qualified():
    from scanner.optimize.fib_optimizer import is_healthy, FibParams
    p = FibParams(0.35, 0.25, 0.25, 0.15, 0.5, 0.618, 1.2, {}, {}, 0.8,
                  val_mean_return=0.0, n_qualified=0)
    assert is_healthy(p, min_samples=30) is False


def test_is_healthy_rejects_nonpositive_return():
    from scanner.optimize.fib_optimizer import is_healthy, FibParams
    p = FibParams(0.35, 0.25, 0.25, 0.15, 0.5, 0.618, 1.2, {}, {}, 0.8,
                  val_mean_return=-0.01, n_qualified=50)
    assert is_healthy(p, min_samples=30) is False


def test_is_healthy_accepts_validated_params():
    from scanner.optimize.fib_optimizer import is_healthy, FibParams
    p = FibParams(0.35, 0.25, 0.25, 0.15, 0.5, 0.618, 1.2, {}, {}, 0.8,
                  val_mean_return=0.03, n_qualified=40)
    assert is_healthy(p, min_samples=30) is True


def test_score_params_penalizes_starved_validation():
    # 守卫A：训练集足量合格、验证集样本不足时，目标应判最差(-1.0)，绝不放行。
    from scanner.optimize.fib_optimizer import _score_params, FibParams
    train = [_hit(f"2026-01-{d:02d}", 0.05) for d in range(1, 13)]  # 12 合格
    val = [_hit(f"2026-03-{d:02d}", 0.05) for d in range(1, 4)]     # 仅 3 笔
    p = FibParams(0.35, 0.25, 0.25, 0.15, 0.5, 0.618, 1.2, {}, {}, min_score=0.0)
    assert _score_params(train, val, p, min_samples=10) == -1.0


def test_score_params_uses_worst_split():
    # 守卫B：目标取训练/验证较小者，训练集高分不能掩盖验证集弱表现。
    from scanner.optimize.fib_optimizer import _score_params, FibParams
    train = [_hit(f"2026-01-{d:02d}", 0.08) for d in range(1, 13)]
    val = [_hit(f"2026-03-{d:02d}", 0.02) for d in range(1, 13)]
    p = FibParams(0.35, 0.25, 0.25, 0.15, 0.5, 0.618, 1.2, {}, {}, min_score=0.0)
    assert abs(_score_params(train, val, p, min_samples=10) - 0.02) < 1e-9


def test_optimize_maximizes_expectancy():
    # hi/lo 日期交替，确保训练/验证集各含两类信号；
    # hi: pin 信号 pa_strength=1.0 → 高分；lo: mss 信号 pa_strength=0.0 → 低分，可被 min_score 过滤。
    hi = [_hit(f"2026-0{(d % 2) + 1}-{d:02d}", 0.08, pattern="pin",
               stype="斐波回调空", pa=1.0) for d in range(1, 16)]
    lo = [_hit(f"2026-0{(d % 2) + 1}-{d + 15:02d}", -0.05, pattern="mss",
               stype="结构突破多", pa=0.0) for d in range(1, 16)]
    res = optimize_fib_params(hi + lo, n_trials=60, min_samples=5)
    assert res.val_mean_return >= 0
