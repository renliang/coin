import pandas as pd
import scanner.kline as kline


class _FakeExchange:
    def milliseconds(self):
        return int(pd.Timestamp("2025-01-11 00:00", tz="UTC").timestamp() * 1000)

    def parse_timeframe(self, tf):
        return {"1d": 86400, "4h": 14400}[tf]

    def fetch_ohlcv(self, symbol, timeframe, since, limit):
        # 返回 10 根 4h bar，最后一根「正在形成」（open == now 2025-01-11 00:00）
        start = pd.Timestamp("2025-01-09 12:00", tz="UTC")
        bars = []
        for i in range(10):
            t = start + pd.Timedelta(hours=4 * i)
            ms = int(t.timestamp() * 1000)
            bars.append([ms, 10, 11, 9, 10, 100])
        return bars


def test_fetch_klines_4h_drops_forming_bar(monkeypatch):
    monkeypatch.setattr(kline, "_get_binance_usdm", lambda: _FakeExchange())
    df = kline.fetch_klines("AAA/USDT", timeframe="4h", limit=10)
    # 最后一根 open == now(2025-01-11 00:00) 仍在形成，应被丢弃 → 9 根
    assert df is not None
    assert len(df) == 9
    assert df["timestamp"].iloc[-1] < pd.Timestamp("2025-01-11 00:00")
