"""固定杠杆/仓位模式测试。

用户策略：评分最高 1 单、固定 10x、20% 余额做保证金，
止损距离过大(10x 会在止损前爆仓)时跳过该单。
"""
import pytest

from scanner.trader.sizing import clamp_fixed_leverage, calculate_position


class TestClampFixedLeverage:
    """固定杠杆 + 止损安全闸：不安全返回 0(跳过)。"""

    def test_safe_stop_returns_fixed_leverage(self):
        # 止损 5%，10x，sf=1.5 → 0.05*10*1.5=0.75 < 1，安全 → 10x
        assert clamp_fixed_leverage(0.05, 10, 1.5, 125) == 10

    def test_large_stop_returns_zero(self):
        # 止损 10%，10x，sf=1.5 → 0.10*10*1.5=1.5 ≥ 1，会爆仓 → 跳过
        assert clamp_fixed_leverage(0.10, 10, 1.5, 125) == 0

    def test_clamped_by_exchange_max(self):
        # 想要 10x 但交易所只允许 5x → 取 5x，再做安全检查
        assert clamp_fixed_leverage(0.05, 10, 1.5, 5) == 5

    def test_boundary_just_safe(self):
        # 阈值 stop = 1/(10*1.5)=0.06667；略小于阈值 → 安全
        assert clamp_fixed_leverage(0.0666, 10, 1.5, 125) == 10

    def test_boundary_just_unsafe(self):
        # 达到/超过阈值 → 跳过
        assert clamp_fixed_leverage(0.0667, 10, 1.5, 125) == 0

    def test_zero_or_negative_stop_returns_zero(self):
        assert clamp_fixed_leverage(0.0, 10, 1.5, 125) == 0
        assert clamp_fixed_leverage(-0.01, 10, 1.5, 125) == 0

    def test_exchange_max_below_one_returns_zero(self):
        assert clamp_fixed_leverage(0.05, 10, 1.5, 0) == 0


class TestCalculatePositionFixedPct:
    """固定仓位百分比覆盖评分查表。"""

    def test_fixed_pct_overrides_score_table(self):
        # balance=1000, price=10, lev=10, fixed_pct=0.2
        # notional=1000*0.2*10=2000，amount=2000/10=200
        amt = calculate_position(1000, 10, 0.65, 10, {0.6: 0.02}, fixed_pct=0.2)
        assert amt == pytest.approx(200.0)

    def test_no_fixed_pct_falls_back_to_table(self):
        # 不传 fixed_pct → 查表 pct=0.02 → notional=200, amount=20
        amt = calculate_position(1000, 10, 0.65, 10, {0.6: 0.02})
        assert amt == pytest.approx(20.0)

    def test_fixed_pct_zero_falls_back_to_table(self):
        # fixed_pct=0 视为未启用 → 查表
        amt = calculate_position(1000, 10, 0.65, 10, {0.6: 0.02}, fixed_pct=0.0)
        assert amt == pytest.approx(20.0)
