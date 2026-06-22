from scanner.optimize.fib_optimizer import FibParams, rescore_hit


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
