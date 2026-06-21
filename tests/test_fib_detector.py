import pandas as pd

from scanner.fib_detector import FibSetup, _fib_score, _volume_score


def test_fib_score_golden_zone_is_max():
    assert _fib_score(0.618, golden_zone=(0.5, 0.618)) == 1.0
    assert _fib_score(0.5, golden_zone=(0.5, 0.618)) == 1.0


def test_fib_score_outside_zone_lower():
    s = _fib_score(0.382, golden_zone=(0.5, 0.618))
    assert abs(s - 0.823) < 0.001


def test_volume_score_spike_high():
    vols = [100.0] * 20 + [300.0]  # 末根放量 3x
    df = pd.DataFrame({"volume": vols})
    ratio, score = _volume_score(df, period=20, spike_ratio=1.2)
    assert ratio > 2.0
    assert score == 1.0


def test_volume_score_dryup_partial():
    vols = [100.0] * 20 + [50.0]  # 末根缩量
    df = pd.DataFrame({"volume": vols})
    ratio, score = _volume_score(df, period=20, spike_ratio=1.2)
    assert ratio < 1.0
    assert 0.0 <= score < 0.5


def test_fib_score_above_zone():
    # ratio 高于上界 hi=0.618：dist=0.786-0.618=0.168 → score=1-0.252=0.748
    s = _fib_score(0.786, golden_zone=(0.5, 0.618))
    assert abs(s - 0.748) < 0.001


def test_fib_score_floor_is_0_4():
    # 极端远离黄金区，衰减触底 0.4
    assert _fib_score(2.0, golden_zone=(0.5, 0.618)) == 0.4


def test_volume_score_insufficient_data():
    df = pd.DataFrame({"volume": [100.0] * 5})
    assert _volume_score(df, period=20, spike_ratio=1.2) == (0.0, 0.0)


def test_volume_score_period_zero():
    df = pd.DataFrame({"volume": [100.0] * 21})
    assert _volume_score(df, period=0, spike_ratio=1.2) == (0.0, 0.0)


def test_fibsetup_default_no_match():
    s = FibSetup(matched=False, signal_type="", direction="none", score=0.0,
                 entry_price=0.0, stop_loss_price=0.0, take_profit_price=0.0,
                 fib_ratio=0.0, pattern="", volume_ratio=0.0,
                 structure_aligned=False, breakdown={})
    assert s.matched is False
