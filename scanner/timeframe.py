import pandas as pd

# 周期标签 → pandas resample 规则
TF_RULE: dict[str, str] = {"15m": "15min", "30m": "30min", "1h": "1h", "4h": "4h"}


def resample_ohlcv(df: pd.DataFrame, rule: str) -> pd.DataFrame:
    """周期无关的 OHLCV 重采样。

    open=first, high=max, low=min, close=last, volume=sum。
    默认 origin='start_day' 把桶锚定到当天 00:00 UTC（适配 Binance 边界）。
    空桶（无成交）丢弃，index 重置。
    """
    s = df.set_index("timestamp").sort_index()
    agg = s.resample(rule, label="left", closed="left").agg(
        open=("open", "first"),
        high=("high", "max"),
        low=("low", "min"),
        close=("close", "last"),
        volume=("volume", "sum"),
    )
    return agg.dropna(subset=["close"]).reset_index()
