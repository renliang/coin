"""跟踪止盈出场模拟测试。"""

from scanner.exit import simulate_trailing_exit


class TestTrailingExitLong:
    def test_uptrend_then_pullback_triggers_trailing(self):
        # 入场100，连续冲高到150，随后回撤跌破 peak*(1-0.15)=127.5
        highs = [110, 130, 150, 140, 128, 120]
        lows = [105, 120, 140, 130, 126, 110]  # 第5天 low=126 < 127.5 触发
        closes = [108, 128, 148, 138, 127, 115]
        r = simulate_trailing_exit(
            highs, lows, closes, entry_price=100,
            trailing_pct=0.15, stop_loss_pct=0.10, max_hold_days=30,
        )
        assert r.exit_reason == "trailing"
        assert r.peak_price == 150
        # 出场价 = peak * (1 - trailing) = 127.5
        assert abs(r.exit_price - 127.5) < 1e-6
        assert r.exit_day == 4  # 0-based
        assert abs(r.return_pct - 0.275) < 1e-6

    def test_immediate_drop_triggers_stop_loss(self):
        # 入场100，未创新高即跌破止损 entry*(1-0.10)=90
        highs = [101, 99, 95]
        lows = [98, 92, 88]  # 第3天 low=88 < 90
        closes = [99, 94, 89]
        r = simulate_trailing_exit(
            highs, lows, closes, entry_price=100,
            trailing_pct=0.15, stop_loss_pct=0.10, max_hold_days=30,
        )
        assert r.exit_reason == "stop_loss"
        assert abs(r.exit_price - 90) < 1e-6
        assert r.exit_day == 2
        assert abs(r.return_pct - (-0.10)) < 1e-6

    def test_no_trigger_exits_at_time_limit(self):
        # 一路缓涨从不回撤超过15%，到 max_hold 到期按收盘出场
        highs = [105, 110, 115, 120]
        lows = [102, 107, 112, 117]
        closes = [104, 109, 114, 119]
        r = simulate_trailing_exit(
            highs, lows, closes, entry_price=100,
            trailing_pct=0.15, stop_loss_pct=0.10, max_hold_days=4,
        )
        assert r.exit_reason == "time"
        assert r.exit_day == 3
        assert abs(r.exit_price - 119) < 1e-6

    def test_max_hold_truncates(self):
        # 数据有10天，但 max_hold=3，第3天收盘出场
        highs = [105] * 10
        lows = [102] * 10
        closes = [103, 104, 105, 106, 107, 108, 109, 110, 111, 112]
        r = simulate_trailing_exit(
            highs, lows, closes, entry_price=100,
            trailing_pct=0.15, stop_loss_pct=0.10, max_hold_days=3,
        )
        assert r.exit_reason == "time"
        assert r.exit_day == 2
        assert abs(r.exit_price - 105) < 1e-6

    def test_empty_returns_zero(self):
        r = simulate_trailing_exit(
            [], [], [], entry_price=100,
            trailing_pct=0.15, stop_loss_pct=0.10, max_hold_days=30,
        )
        assert r.exit_reason == "no_data"
        assert r.return_pct == 0.0
        assert r.exit_price == 100

    def test_trailing_locks_profit_above_entry(self):
        # 冲到200后回撤，跟踪止盈应锁定 200*0.85=170 的利润，远高于止损
        highs = [200, 180]
        lows = [150, 160]  # 第2天 low=160 < 170 触发跟踪
        closes = [190, 175]
        r = simulate_trailing_exit(
            highs, lows, closes, entry_price=100,
            trailing_pct=0.15, stop_loss_pct=0.10, max_hold_days=30,
        )
        assert r.exit_reason == "trailing"
        assert abs(r.exit_price - 170) < 1e-6
        assert r.return_pct > 0.6


class TestTrailingExitShort:
    def test_short_pullback_triggers_trailing(self):
        # 做空入场100，价格平滑下探到50(对空头是峰值利润)，随后反弹突破 trough*(1+0.15)=57.5
        # 下跌途中 high 不得超过当日跟踪线，否则提前触发
        highs = [78, 68, 56, 58, 65]
        lows = [70, 60, 50, 52, 60]
        closes = [74, 64, 52, 56, 63]
        r = simulate_trailing_exit(
            highs, lows, closes, entry_price=100,
            trailing_pct=0.15, stop_loss_pct=0.10, max_hold_days=30,
            is_short=True,
        )
        assert r.exit_reason == "trailing"
        # trough=50, 出场 = 50*1.15 = 57.5
        assert abs(r.exit_price - 57.5) < 1e-6
        # 做空收益 = (entry - exit)/entry = (100-57.5)/100 = 0.425
        assert abs(r.return_pct - 0.425) < 1e-6

    def test_short_stop_loss(self):
        # 做空入场100，价格上涨突破止损 entry*(1+0.10)=110
        highs = [105, 112]
        lows = [100, 108]
        closes = [104, 111]
        r = simulate_trailing_exit(
            highs, lows, closes, entry_price=100,
            trailing_pct=0.15, stop_loss_pct=0.10, max_hold_days=30,
            is_short=True,
        )
        assert r.exit_reason == "stop_loss"
        assert abs(r.exit_price - 110) < 1e-6
        assert abs(r.return_pct - (-0.10)) < 1e-6
