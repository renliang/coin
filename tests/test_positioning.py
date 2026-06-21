"""positioning 模块测试 — 大户多空比 / 持仓结构判定（纯函数 analyze_positioning）。

数据形态对齐币安公开接口返回（字段均为字符串）：
- futures/data/topLongShortPositionRatio
- futures/data/topLongShortAccountRatio
- futures/data/globalLongShortAccountRatio
- futures/data/takerlongshortRatio
- futures/data/openInterestHist
- fapi/v1/premiumIndex + fapi/v1/ticker/24hr
"""

import pytest

from scanner.positioning import (
    analyze_positioning,
    PositioningResult,
    LONG_RATIO_THRESHOLD,
    SHORT_RATIO_THRESHOLD,
)


def _make_raw(
    *,
    top_position_ls="2.2715",
    top_account_ls="1.2391",
    global_account_ls="0.9339",
    taker="0.8404",
    price_change_pct="6.164",
    oi_old="92297033",
    oi_new="80468485",
    funding="0.00003587",
    mark="0.09920000",
):
    """构造一份币安风格 raw dict。默认是 OPN 真实场景：大户重仓多 + 空头回补反弹。"""
    return {
        "premium": {"markPrice": mark, "lastFundingRate": funding},
        "global": [{"longShortRatio": global_account_ls, "longAccount": "0.48", "shortAccount": "0.52"}],
        "top_account": [{"longShortRatio": top_account_ls}],
        "top_position": [
            {"longShortRatio": "2.2057", "longAccount": "0.6881", "shortAccount": "0.3119"},
            {"longShortRatio": top_position_ls, "longAccount": "0.6943", "shortAccount": "0.3057"},
        ],
        "taker": [{"buySellRatio": "0.93"}, {"buySellRatio": taker}],
        "oi": [
            {"sumOpenInterest": oi_old, "sumOpenInterestValue": "9782705.5"},
            {"sumOpenInterest": "84420455", "sumOpenInterestValue": "8260897.7"},
            {"sumOpenInterest": oi_new, "sumOpenInterestValue": "8207958.4"},
        ],
        "ticker": {"priceChangePercent": price_change_pct, "lastPrice": mark,
                   "highPrice": "0.12", "lowPrice": "0.0842"},
    }


class TestParsing:
    def test_returns_result_dataclass(self):
        r = analyze_positioning("OPN/USDT", _make_raw())
        assert isinstance(r, PositioningResult)

    def test_numeric_fields_parsed(self):
        r = analyze_positioning("OPN/USDT", _make_raw())
        assert r.symbol == "OPN/USDT"
        assert r.top_position_ls == pytest.approx(2.2715)
        assert r.top_account_ls == pytest.approx(1.2391)
        assert r.global_account_ls == pytest.approx(0.9339)
        assert r.funding_rate == pytest.approx(0.00003587)
        assert r.mark_price == pytest.approx(0.0992)
        assert r.price_change_pct == pytest.approx(6.164)
        assert r.taker_buy_sell == pytest.approx(0.8404)

    def test_uses_latest_top_position(self):
        # 取列表最后一条（最新），而非第一条
        r = analyze_positioning("OPN/USDT", _make_raw())
        assert r.top_position_ls == pytest.approx(2.2715)

    def test_oi_change_pct_first_to_last(self):
        r = analyze_positioning("OPN/USDT", _make_raw())
        # (80468485 - 92297033) / 92297033 * 100 ≈ -12.8%
        assert r.oi_change_pct == pytest.approx(-12.82, abs=0.1)

    def test_result_is_frozen(self):
        r = analyze_positioning("OPN/USDT", _make_raw())
        with pytest.raises((AttributeError, Exception)):
            r.bias = "x"  # frozen dataclass 禁止赋值


class TestBias:
    def test_heavy_long_is_bullish(self):
        r = analyze_positioning("OPN/USDT", _make_raw(top_position_ls="2.2715"))
        assert r.bias == "偏多"

    def test_heavy_short_is_bearish(self):
        r = analyze_positioning("X/USDT", _make_raw(top_position_ls="0.50"))
        assert r.bias == "偏空"

    def test_balanced_is_neutral(self):
        r = analyze_positioning("X/USDT", _make_raw(top_position_ls="1.00"))
        assert r.bias == "中性"

    def test_threshold_constants_sane(self):
        assert LONG_RATIO_THRESHOLD > 1.0 > SHORT_RATIO_THRESHOLD > 0.0


class TestStructure:
    def test_price_up_oi_down_is_short_covering(self):
        # 价格涨 + OI 降 = 空头回补反弹
        r = analyze_positioning("OPN/USDT", _make_raw(price_change_pct="6.0", oi_old="100000000", oi_new="80000000"))
        assert r.structure == "空头回补反弹"

    def test_price_up_oi_up_is_long_entry(self):
        # 价格涨 + OI 升 = 多头进场
        r = analyze_positioning("X/USDT", _make_raw(price_change_pct="6.0", oi_old="80000000", oi_new="100000000"))
        assert r.structure == "多头进场"

    def test_price_down_oi_up_is_short_adding(self):
        # 价格跌 + OI 升 = 空头加仓
        r = analyze_positioning("X/USDT", _make_raw(price_change_pct="-6.0", oi_old="80000000", oi_new="100000000"))
        assert r.structure == "空头加仓"

    def test_price_down_oi_down_is_long_capitulation(self):
        # 价格跌 + OI 降 = 多头止损离场
        r = analyze_positioning("X/USDT", _make_raw(price_change_pct="-6.0", oi_old="100000000", oi_new="80000000"))
        assert r.structure == "多头止损离场"

    def test_flat_price_is_neutral_structure(self):
        r = analyze_positioning("X/USDT", _make_raw(price_change_pct="0.2", oi_old="100000000", oi_new="100100000"))
        assert r.structure == "横盘整理"


class TestSummary:
    def test_summary_mentions_bias_and_structure(self):
        r = analyze_positioning("OPN/USDT", _make_raw())
        assert "偏多" in r.summary
        assert "空头回补反弹" in r.summary
        assert isinstance(r.summary, str) and len(r.summary) > 0
