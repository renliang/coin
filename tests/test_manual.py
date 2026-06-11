"""手动下单纯函数层测试（manual.py）。全部不碰真实交易所。"""

import pytest

from scanner.trader.manual import ManualOrderRequest, compute_amount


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
