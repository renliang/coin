"""手动下单纯函数层测试（manual.py）。全部不碰真实交易所。"""

import pytest

from scanner.trader.manual import (
    ManualOrderRequest, compute_amount, validate, build_signal, format_preview,
)
from scanner.signal import TradeSignal


def _req(**kw):
    base = dict(symbol="OPN/USDT", side="long", entry=0.222,
               stop_loss=0.206, take_profit=0.293, margin_usdt=50.0, leverage=3)
    base.update(kw)
    return ManualOrderRequest(**base)


class TestComputeAmount:
    def test_basic(self):
        # 50 USDT * 3x / 0.222 ≈ 675.68 张
        assert compute_amount(50.0, 3, 0.222) == pytest.approx(675.6757, abs=0.01)

    def test_scales_with_leverage(self):
        assert compute_amount(50.0, 6, 0.222) == pytest.approx(2 * compute_amount(50.0, 3, 0.222))


class TestRequestFrozen:
    def test_is_frozen(self):
        r = _req()
        with pytest.raises(Exception):
            r.entry = 0.1


class TestValidate:
    def _ok_args(self):
        return dict(max_leverage=20, exchange_max_leverage=50, available_usdt=1000.0)

    def test_valid_long_passes(self):
        # long: sl 0.206 < entry 0.222 < tp 0.293；止损距离 7.2%，3x 安全
        assert validate(_req(), **self._ok_args()) == []

    def test_valid_short_passes(self):
        # short: tp < entry < sl
        r = _req(side="short", entry=0.162, stop_loss=0.172, take_profit=0.131)
        assert validate(r, **self._ok_args()) == []

    def test_long_wrong_direction_rejected(self):
        # long 但 sl 在 entry 上方
        r = _req(stop_loss=0.25)
        errs = validate(r, **self._ok_args())
        assert any("方向" in e for e in errs)

    def test_short_wrong_direction_rejected(self):
        r = _req(side="short", entry=0.162, stop_loss=0.15, take_profit=0.18)
        errs = validate(r, **self._ok_args())
        assert any("方向" in e for e in errs)

    def test_liquidation_protection_rejects_high_leverage(self):
        # 止损距离 5%，max_safe = 1/(0.05*1.5) = 13.3，20x 超限
        r = _req(entry=1.0, stop_loss=0.95, take_profit=1.2, leverage=20)
        errs = validate(r, **self._ok_args())
        assert any("杠杆" in e and "爆仓" in e for e in errs)

    def test_liquidation_protection_allows_safe_leverage(self):
        r = _req(entry=1.0, stop_loss=0.95, take_profit=1.2, leverage=3)
        assert validate(r, **self._ok_args()) == []

    def test_margin_exceeds_balance_rejected(self):
        r = _req(margin_usdt=2000.0)
        errs = validate(r, **self._ok_args())
        assert any("余额" in e for e in errs)

    def test_leverage_above_cap_rejected(self):
        r = _req(leverage=30)
        errs = validate(r, max_leverage=20, exchange_max_leverage=50, available_usdt=1000.0)
        assert any("杠杆上限" in e for e in errs)

    def test_negative_values_rejected(self):
        r = _req(entry=-1.0)
        errs = validate(r, **self._ok_args())
        assert len(errs) > 0


class TestBuildSignal:
    def test_maps_prices(self):
        sig = build_signal(_req())
        assert isinstance(sig, TradeSignal)
        assert sig.symbol == "OPN/USDT"
        assert sig.entry_price == 0.222
        assert sig.stop_loss_price == 0.206
        assert sig.take_profit_price == 0.293
        assert sig.price == 0.222

    def test_manual_markers(self):
        sig = build_signal(_req())
        assert sig.mode == "manual"
        assert sig.signal_type == "manual"   # 固定值，不参与方向判断
        assert sig.score == 0.0


class TestFormatPreview:
    def test_contains_key_fields(self):
        text = format_preview(_req(), amount=675.0)
        assert "OPN/USDT" in text
        assert "做多" in text
        assert "0.222" in text   # 入场
        assert "0.206" in text   # 止损
        assert "0.293" in text   # 止盈
        assert "3x" in text      # 杠杆

    def test_short_label(self):
        r = _req(side="short", entry=0.162, stop_loss=0.172, take_profit=0.131)
        text = format_preview(r, amount=100.0)
        assert "做空" in text

    def test_risk_reward_numbers(self):
        # 最坏亏损 = 675 * |0.222-0.206| = 10.8；最好盈利 = 675 * |0.293-0.222| = 47.925
        text = format_preview(_req(), amount=675.0)
        assert "10.8" in text
        assert "47.9" in text
