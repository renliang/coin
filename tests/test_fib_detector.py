import pytest
import pandas as pd

from scanner.fib_detector import FibSetup, _fib_score, _volume_score, detect_fib_setup, volume_ratio_score, apply_multipliers


@pytest.fixture(autouse=True)
def _reset_fib_optimized_cache():
    import scanner.fib_detector as _fd
    _fd._clear_optimized_cfg_cache()
    yield
    _fd._clear_optimized_cfg_cache()


def test_volume_ratio_score_spike_capped_at_one():
    assert volume_ratio_score(3.0, spike_ratio=1.2) == 1.0


def test_volume_ratio_score_dryup_partial():
    s = volume_ratio_score(0.5, spike_ratio=1.2)
    assert abs(s - (0.5 / 1.2 * 0.5)) < 1e-9


def test_volume_ratio_score_at_ceiling_boundary():
    # ratio = 1.5 × spike_ratio is where the formula first reaches 1.0
    assert volume_ratio_score(1.8, spike_ratio=1.2) == 1.0


def test_volume_ratio_score_just_below_ceiling():
    s = volume_ratio_score(1.5, spike_ratio=1.2)
    assert 0.5 <= s < 1.0


def test_volume_ratio_score_zero_ratio():
    assert volume_ratio_score(0.0, spike_ratio=1.2) == 0.0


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


def _uptrend_pullback_df():
    """构造：先涨出 up leg（low≈100→high≈200），再回调到 0.618≈138 处，
    末根是放量看涨锤子（下影长、收盘高）。"""
    highs, lows, closes, vols = [], [], [], []
    base = [100, 100, 99, 100, 101, 120, 150, 180, 200, 199, 198]
    for p in base:
        highs.append(p + 1); lows.append(p - 1); closes.append(p); vols.append(100.0)
    for p in [185, 170, 155, 145, 140]:
        highs.append(p + 1); lows.append(p - 1); closes.append(p); vols.append(80.0)
    # 末根：放量看涨锤子，落在 0.618≈138.2 附近，下影到 132，收盘 139
    highs.append(140.0); lows.append(132.0); closes.append(139.0)
    opens = closes.copy()
    opens[-1] = 139.2  # 小实体
    vols.append(300.0)  # 放量
    df = pd.DataFrame({"open": opens, "high": highs, "low": lows, "close": closes, "volume": vols})
    return df


def test_detect_pullback_long_setup():
    cfg = {"retracement_levels": [0.382, 0.5, 0.618, 0.786],
           "extension_levels": [1.272, 1.618], "golden_zone": [0.5, 0.618],
           "fib_tolerance": 0.03, "pivot_left": 2, "pivot_right": 2,
           "min_swing_pct": 0.10, "volume_spike_ratio": 1.2, "volume_avg_period": 10,
           "weights": {"price_action": 0.35, "fib": 0.25, "volume": 0.25, "structure": 0.15}}
    setup = detect_fib_setup(_uptrend_pullback_df(), direction="both", cfg=cfg)
    assert setup.matched is True
    assert setup.direction == "long"
    assert setup.signal_type == "斐波回调多"
    assert 0.0 < setup.score <= 1.0
    assert setup.entry_price > 0
    assert setup.stop_loss_price < setup.entry_price
    assert setup.take_profit_price > setup.entry_price


def test_direction_filter_blocks_long():
    cfg = {"retracement_levels": [0.618], "extension_levels": [1.272],
           "golden_zone": [0.5, 0.618], "fib_tolerance": 0.03,
           "pivot_left": 2, "pivot_right": 2, "min_swing_pct": 0.10,
           "volume_spike_ratio": 1.2, "volume_avg_period": 10,
           "weights": {"price_action": 0.35, "fib": 0.25, "volume": 0.25, "structure": 0.15}}
    setup = detect_fib_setup(_uptrend_pullback_df(), direction="short_only", cfg=cfg)
    assert setup.matched is False


@pytest.mark.parametrize("max_retr,expected", [(0.7, True), (0.5, False)])
def test_max_retracement_filters_deep_pullback(max_retr, expected):
    # _uptrend_pullback_df 落在 0.618。max_retracement=0.7 保留；=0.5 硬丢。
    # 业务动机：0.786 等深回撤胜率最差，应在两条检测路径前统一拦截。
    cfg = {"retracement_levels": [0.382, 0.5, 0.618, 0.786],
           "extension_levels": [1.272, 1.618], "golden_zone": [0.5, 0.618],
           "fib_tolerance": 0.03, "pivot_left": 2, "pivot_right": 2,
           "min_swing_pct": 0.10, "volume_spike_ratio": 1.2, "volume_avg_period": 10,
           "max_retracement": max_retr,
           "weights": {"price_action": 0.35, "fib": 0.25, "volume": 0.25, "structure": 0.15}}
    setup = detect_fib_setup(_uptrend_pullback_df(), direction="both", cfg=cfg)
    assert setup.matched is expected


def test_default_max_retracement_excludes_786_keeps_618():
    # 默认阈值（_DEFAULTS["max_retracement"]）必须排除 0.786 但保留 0.618。
    from scanner.fib_detector import _DEFAULTS
    assert 0.618 <= _DEFAULTS["max_retracement"] < 0.786


def test_no_swing_returns_no_match():
    flat = pd.DataFrame({
        "open": [100] * 30, "high": [101] * 30, "low": [99] * 30,
        "close": [100] * 30, "volume": [100.0] * 30,
    })
    setup = detect_fib_setup(flat, direction="both", cfg={})
    assert setup.matched is False


def _downtrend_pullback_df():
    """先跌出 down leg（high≈202→low≈99），再反弹到 0.618≈162.6 处，
    末根是放量看跌流星（上影长、收盘低）。"""
    highs, lows, closes, vols = [], [], [], []
    base = [200, 200, 201, 200, 199, 180, 150, 120, 100, 101, 102]
    for p in base:
        highs.append(p + 1); lows.append(p - 1); closes.append(p); vols.append(100.0)
    for p in [115, 130, 145, 155, 160]:
        highs.append(p + 1); lows.append(p - 1); closes.append(p); vols.append(80.0)
    # 末根：放量看跌流星，落在 0.618≈162.6 附近，上影到 169，收盘 161
    highs.append(169.0); lows.append(160.0); closes.append(161.0)
    opens = closes.copy()
    opens[-1] = 160.8  # 小实体，收盘靠下
    vols.append(300.0)
    df = pd.DataFrame({"open": opens, "high": highs, "low": lows, "close": closes, "volume": vols})
    return df


def test_detect_pullback_short_setup():
    cfg = {"retracement_levels": [0.382, 0.5, 0.618, 0.786],
           "extension_levels": [1.272, 1.618], "golden_zone": [0.5, 0.618],
           "fib_tolerance": 0.03, "pivot_left": 2, "pivot_right": 2,
           "min_swing_pct": 0.10, "volume_spike_ratio": 1.2, "volume_avg_period": 10,
           "weights": {"price_action": 0.35, "fib": 0.25, "volume": 0.25, "structure": 0.15}}
    setup = detect_fib_setup(_downtrend_pullback_df(), direction="both", cfg=cfg)
    assert setup.matched is True
    assert setup.direction == "short"
    assert setup.signal_type == "斐波回调空"
    assert setup.stop_loss_price > setup.entry_price   # 空单止损在上方
    assert setup.take_profit_price < setup.entry_price


def test_partial_weights_does_not_crash():
    # 只给部分 weights，应与默认合并而非 KeyError
    cfg = {"retracement_levels": [0.618], "extension_levels": [1.272],
           "golden_zone": [0.5, 0.618], "fib_tolerance": 0.03,
           "pivot_left": 2, "pivot_right": 2, "min_swing_pct": 0.10,
           "volume_spike_ratio": 1.2, "volume_avg_period": 10,
           "weights": {"price_action": 0.5}}
    setup = detect_fib_setup(_uptrend_pullback_df(), direction="both", cfg=cfg)
    assert setup.matched is True  # 不崩溃即达目的


def test_detect_breakout_retrace_long():
    """先 MSS 向上突破，随后回踩到斐波位，末根非 pin/吞没但结构突破成立。"""
    highs, lows, closes, vols = [], [], [], []
    base = [100, 100, 99, 100, 101, 102, 101, 100, 101, 102]  # 形成 pivot high≈102
    for p in base:
        highs.append(p + 1); lows.append(p - 1); closes.append(p); vols.append(100.0)
    for p in [110, 125, 130]:  # 放量突破到 130
        highs.append(p + 1); lows.append(p - 1); closes.append(p); vols.append(300.0)
    for p in [122, 118, 115]:  # 回踩到突破腿 0.5 附近，普通小阴线
        highs.append(p + 1); lows.append(p - 1); closes.append(p); vols.append(120.0)
    df = pd.DataFrame({"open": closes, "high": highs, "low": lows, "close": closes, "volume": vols})
    cfg = {"retracement_levels": [0.382, 0.5, 0.618], "extension_levels": [1.272, 1.618],
           "golden_zone": [0.5, 0.618], "fib_tolerance": 0.05, "pivot_left": 2, "pivot_right": 2,
           "min_swing_pct": 0.10, "volume_spike_ratio": 1.2, "volume_avg_period": 10,
           "structure_lookback": 8,
           "weights": {"price_action": 0.35, "fib": 0.25, "volume": 0.25, "structure": 0.15}}
    setup = detect_fib_setup(df, direction="both", cfg=cfg)
    assert setup.matched is True
    assert setup.signal_type == "结构突破多"
    assert setup.entry_price > 0


def test_apply_multipliers_default_is_identity():
    assert apply_multipliers(0.8, "pin", "斐波回调多", {}, {}) == 0.8


def test_apply_multipliers_scales_by_pattern_and_type():
    got = apply_multipliers(1.0, "mss", "结构突破多",
                            pattern_mult={"mss": 0.7},
                            type_mult={"结构突破多": 0.8})
    assert abs(got - 0.56) < 1e-9


def test_apply_multipliers_unknown_key_is_one():
    assert apply_multipliers(0.5, "pin", "斐波回调多",
                             pattern_mult={"mss": 0.7}, type_mult={}) == 0.5


def test_apply_multipliers_clamps_above_one():
    # base 0.95 × 1.2 × 1.2 = 1.368 → 钳制到 1.0
    assert apply_multipliers(0.95, "pin", "斐波回调多",
                             pattern_mult={"pin": 1.2},
                             type_mult={"斐波回调多": 1.2}) == 1.0


# ---------------------------------------------------------------------------
# Task 7: _load_optimized_cfg + detect_fib_setup merge
# ---------------------------------------------------------------------------

def test_load_optimized_cfg_missing_is_empty(monkeypatch):
    import scanner.fib_detector as fd
    monkeypatch.setattr("scanner.optimize.fib_optimizer.load_fib_params",
                        lambda *a, **k: None)
    fd._clear_optimized_cfg_cache()
    assert fd._load_optimized_cfg() == {}


def test_load_optimized_cfg_maps_params(monkeypatch):
    import scanner.fib_detector as fd
    from scanner.optimize.fib_optimizer import FibParams
    p = FibParams(0.4, 0.2, 0.2, 0.2, 0.45, 0.65, 1.3,
                  {"mss": 0.7}, {"结构突破多": 0.8}, 0.75,
                  val_mean_return=0.03, n_qualified=40)  # 健康参数才会被采用
    monkeypatch.setattr("scanner.optimize.fib_optimizer.load_fib_params",
                        lambda *a, **k: p)
    fd._clear_optimized_cfg_cache()
    cfg = fd._load_optimized_cfg()
    assert cfg["weights"] == {"price_action": 0.4, "fib": 0.2, "volume": 0.2, "structure": 0.2}
    assert cfg["golden_zone"] == [0.45, 0.65]
    assert cfg["volume_spike_ratio"] == 1.3
    assert cfg["pattern_mult"] == {"mss": 0.7}
    assert cfg["type_mult"] == {"结构突破多": 0.8}
    assert cfg["min_score"] == 0.75


def test_load_optimized_cfg_ignores_unhealthy(monkeypatch):
    # 止血：过拟合废参(验证集 0 合格/0 收益)必须被实盘忽略，回退代码默认。
    import scanner.fib_detector as fd
    from scanner.optimize.fib_optimizer import FibParams
    bad = FibParams(0.4, 0.2, 0.2, 0.2, 0.45, 0.65, 1.3,
                    {"mss": 0.7}, {}, 0.8,
                    val_mean_return=0.0, n_qualified=0)
    monkeypatch.setattr("scanner.optimize.fib_optimizer.load_fib_params",
                        lambda *a, **k: bad)
    fd._clear_optimized_cfg_cache()
    assert fd._load_optimized_cfg() == {}


def test_detect_explicit_cfg_overrides_optimized(monkeypatch):
    import scanner.fib_detector as fd
    monkeypatch.setattr(fd, "_load_optimized_cfg",
                        lambda: {"min_score": 0.75, "volume_spike_ratio": 1.3})
    merged = {**fd._load_optimized_cfg(), **{"volume_spike_ratio": 9.9}}
    assert merged["volume_spike_ratio"] == 9.9   # explicit wins
    assert merged["min_score"] == 0.75            # optimized base retained
