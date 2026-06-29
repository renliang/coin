# Fib 4h 主周期 + 多周期 EMA 方向门 实现计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把 fib 模式主周期从日线换到 4h，并新增逐币多周期（4h/8h/12h/日线）EMA25 趋势方向门——价格站上所有周期均线只做多、跌破只做空、否则不交易。

**Architecture:** 新增纯函数模块 `scanner/trend_gate.py`（只拉一份 4h K 线，本地重采样出 8h/12h/日线，各算 EMA25 比对得出放行方向）。fib 入场引擎 `detect_fib_setup` 算法不变，方向门通过其已有的 `direction=long_only/short_only` 参数注入。回测与实时扫描共用同一门函数；删除 fib 专属的全局 BTC 门（accumulation/divergence 的 BTC 门保留不动）。

**Tech Stack:** Python 3.13, pandas（resample/ewm）, pytest, ccxt（仅取数）, APScheduler（调度）。

**关键设计决策（实现时遵守）：**
- 趋势门比较「最后一根已收盘 4h bar 的 close」vs 各周期 EMA25（沿用现有丢弃未收盘 bar 的确定性约定）。
- `min_align` 默认 = 周期数（严格全对齐）；调小则容忍少数周期未对齐（含反向或数据不足），但要求放行方向票数严格多于反向票数。
- 某周期历史不足 `ema_period` 根 → 该周期记为「不满足」(`above=None`)，严格模式下自然导致 `allow="none"`。
- `trend_gate.enabled=false` 时退化为旧行为（方向沿用 `fib.direction`），用于回归对比与既有测试。

---

## 文件结构

- **Create** `scanner/trend_gate.py` — 重采样 + 多周期 EMA 对齐门（纯函数，无 IO）。
- **Create** `tests/test_trend_gate.py` — 门的单测。
- **Modify** `scanner/kline.py` — `fetch_klines` / `fetch_klines_batch` 增加 `timeframe` 与 `limit` 参数。
- **Modify** `main.py` — `run_fib` 接入门、删 BTC 门、改 4h 取数；`ScheduleConfig` 增字段；cron 改 4h。
- **Modify** `scanner/backtest.py` — `_run_fib_backtest` 接入门、删 fib 的 BTC 门（保留 `_build_btc_bullish_map`）。
- **Modify** `tests/test_kline.py`、`tests/test_backtest_fib.py` — 适配新签名、替换 btc_filter 测试、加门测试。
- **Modify** `config.yaml` — `fib.trend_gate` 块，删 `btc_filter`/`btc_ema`。

---

## Task 1: trend_gate 重采样 `resample_4h`

**Files:**
- Create: `scanner/trend_gate.py`
- Test: `tests/test_trend_gate.py`

- [ ] **Step 1: 写失败测试**

```python
# tests/test_trend_gate.py
import pandas as pd

from scanner.trend_gate import resample_4h


def _make_4h_day() -> pd.DataFrame:
    """一天 6 根 4h bar（UTC 00/04/08/12/16/20）。"""
    ts = pd.to_datetime([
        "2025-01-01 00:00", "2025-01-01 04:00", "2025-01-01 08:00",
        "2025-01-01 12:00", "2025-01-01 16:00", "2025-01-01 20:00",
    ])
    return pd.DataFrame({
        "timestamp": ts,
        "open":   [10, 11, 12, 13, 14, 15],
        "high":   [12, 13, 14, 15, 16, 17],
        "low":    [9, 10, 11, 12, 13, 14],
        "close":  [11, 12, 13, 14, 15, 16],
        "volume": [100, 100, 100, 100, 100, 100],
    })


def test_resample_4h_to_8h_buckets_and_ohlc():
    out = resample_4h(_make_4h_day(), "8h")
    # 6 根 4h → 3 根 8h（00/08/16）
    assert len(out) == 3
    first = out.iloc[0]
    assert first["open"] == 10 and first["close"] == 12
    assert first["high"] == 13 and first["low"] == 9
    assert first["volume"] == 200


def test_resample_4h_to_1d_single_bar():
    out = resample_4h(_make_4h_day(), "1d")
    assert len(out) == 1
    bar = out.iloc[0]
    assert bar["open"] == 10 and bar["close"] == 16
    assert bar["high"] == 17 and bar["low"] == 9
    assert bar["volume"] == 600
```

- [ ] **Step 2: 跑测试确认失败**

Run: `.venv/bin/pytest tests/test_trend_gate.py -v`
Expected: FAIL（`ModuleNotFoundError: scanner.trend_gate`）

- [ ] **Step 3: 实现 `resample_4h`**

```python
# scanner/trend_gate.py
import pandas as pd

# 周期标签 → pandas resample 规则；"4h" 为主周期（恒等，不重采样）
TF_RULES: dict[str, str | None] = {"4h": None, "8h": "8h", "12h": "12h", "1d": "1d"}


def resample_4h(df_4h: pd.DataFrame, rule: str) -> pd.DataFrame:
    """4h OHLCV → 更高周期（8h/12h/1d）。

    OHLCV 聚合：open=first, high=max, low=min, close=last, volume=sum。
    origin="epoch" 对齐 Binance UTC K 线边界（8h:00/08/16, 12h:00/12, 1d:00）。
    全空的桶（无成交）被丢弃。
    """
    s = df_4h.set_index("timestamp").sort_index()
    agg = s.resample(rule, label="left", closed="left", origin="epoch").agg(
        open=("open", "first"),
        high=("high", "max"),
        low=("low", "min"),
        close=("close", "last"),
        volume=("volume", "sum"),
    )
    return agg.dropna(subset=["close"]).reset_index()
```

- [ ] **Step 4: 跑测试确认通过**

Run: `.venv/bin/pytest tests/test_trend_gate.py -v`
Expected: PASS（2 passed）

- [ ] **Step 5: 提交**

```bash
git add scanner/trend_gate.py tests/test_trend_gate.py
git commit -m "feat(trend_gate): 4h K 线重采样到 8h/12h/日线"
```

---

## Task 2: trend_gate 对齐决策 `_alignment_decision`

**Files:**
- Modify: `scanner/trend_gate.py`
- Test: `tests/test_trend_gate.py`

- [ ] **Step 1: 写失败测试**

```python
# tests/test_trend_gate.py  追加
from scanner.trend_gate import _alignment_decision


def test_decision_all_above_is_long():
    allow, count = _alignment_decision([True, True, True, True], min_align=4)
    assert allow == "long" and count == 4


def test_decision_all_below_is_short():
    allow, count = _alignment_decision([False, False, False, False], min_align=4)
    assert allow == "short" and count == 4


def test_decision_strict_blocks_one_off():
    # 4 周期 3 上 1 下，严格 min_align=4 → none
    allow, _ = _alignment_decision([True, True, True, False], min_align=4)
    assert allow == "none"


def test_decision_tolerant_allows_majority():
    # min_align=3：3 上 1 下，上方票数严格多 → long
    allow, count = _alignment_decision([True, True, True, False], min_align=3)
    assert allow == "long" and count == 3


def test_decision_insufficient_counts_as_not_aligned():
    # None 既不计上也不计下；严格 4 下只有 3 上 → none
    allow, _ = _alignment_decision([True, True, True, None], min_align=4)
    assert allow == "none"


def test_decision_tie_is_none():
    allow, _ = _alignment_decision([True, True, False, False], min_align=2)
    assert allow == "none"
```

- [ ] **Step 2: 跑测试确认失败**

Run: `.venv/bin/pytest tests/test_trend_gate.py::test_decision_all_above_is_long -v`
Expected: FAIL（`cannot import name '_alignment_decision'`）

- [ ] **Step 3: 实现 `_alignment_decision`**

```python
# scanner/trend_gate.py  追加
def _alignment_decision(aboves: list[bool | None], min_align: int) -> tuple[str, int]:
    """根据各周期「收盘在 EMA 上/下/数据不足(None)」投票得出放行方向。

    - 上方票数 n_above >= min_align 且严格多于下方 → "long"
    - 下方票数 n_below >= min_align 且严格多于上方 → "short"
    - 否则 "none"。None 既不计上也不计下（数据不足视为未对齐）。
    """
    n_above = sum(1 for a in aboves if a is True)
    n_below = sum(1 for a in aboves if a is False)
    if n_above >= min_align and n_above > n_below:
        return "long", n_above
    if n_below >= min_align and n_below > n_above:
        return "short", n_below
    return "none", max(n_above, n_below)
```

- [ ] **Step 4: 跑测试确认通过**

Run: `.venv/bin/pytest tests/test_trend_gate.py -v`
Expected: PASS（含 Task 1 共 8 passed）

- [ ] **Step 5: 提交**

```bash
git add scanner/trend_gate.py tests/test_trend_gate.py
git commit -m "feat(trend_gate): 多周期对齐投票决策"
```

---

## Task 3: trend_gate 门主函数 `ema_alignment` + `GateResult`

**Files:**
- Modify: `scanner/trend_gate.py`
- Test: `tests/test_trend_gate.py`

- [ ] **Step 1: 写失败测试**

```python
# tests/test_trend_gate.py  追加
import numpy as np
from scanner.trend_gate import ema_alignment, GateResult


def _make_4h_series(closes: list[float]) -> pd.DataFrame:
    n = len(closes)
    ts = pd.date_range("2025-01-01", periods=n, freq="4h")
    c = np.array(closes, dtype=float)
    return pd.DataFrame({
        "timestamp": ts, "open": c, "high": c + 1, "low": c - 1,
        "close": c, "volume": np.full(n, 100.0),
    })


def test_ema_alignment_uptrend_is_long():
    # 单调上行足够长：各周期收盘均 > 各自 EMA25 → long
    df = _make_4h_series([100 + i for i in range(400)])
    res = ema_alignment(df, {"timeframes": ["4h", "8h", "12h", "1d"],
                             "ema_period": 25, "min_align": 4})
    assert isinstance(res, GateResult)
    assert res.allow == "long"
    assert res.detail["4h"]["above"] is True


def test_ema_alignment_downtrend_is_short():
    df = _make_4h_series([500 - i for i in range(400)])
    res = ema_alignment(df, {"timeframes": ["4h", "8h", "12h", "1d"],
                             "ema_period": 25, "min_align": 4})
    assert res.allow == "short"


def test_ema_alignment_insufficient_history_is_none():
    # 只有 10 根 4h，日线重采样后 < 25 根 → 严格门 none
    df = _make_4h_series([100 + i for i in range(10)])
    res = ema_alignment(df, {"timeframes": ["4h", "8h", "12h", "1d"],
                             "ema_period": 25, "min_align": 4})
    assert res.allow == "none"
    assert res.detail["1d"]["above"] is None


def test_ema_alignment_default_min_align_is_strict():
    # 不传 min_align → 默认 = len(timeframes)
    df = _make_4h_series([100 + i for i in range(400)])
    res = ema_alignment(df, {"timeframes": ["4h", "8h", "12h", "1d"], "ema_period": 25})
    assert res.allow == "long"
```

- [ ] **Step 2: 跑测试确认失败**

Run: `.venv/bin/pytest tests/test_trend_gate.py::test_ema_alignment_uptrend_is_long -v`
Expected: FAIL（`cannot import name 'ema_alignment'`）

- [ ] **Step 3: 实现 `GateResult` 与 `ema_alignment`**

```python
# scanner/trend_gate.py  顶部 import 处增加
from dataclasses import dataclass


@dataclass(frozen=True)
class GateResult:
    allow: str          # "long" | "short" | "none"
    aligned_count: int  # 放行方向（或较多方向）的周期票数
    detail: dict        # {tf: {"close": x, "ema": y, "above": bool|None}}


# scanner/trend_gate.py  追加
def _tf_frame(df_4h: pd.DataFrame, tf: str) -> pd.DataFrame:
    """取某周期的 OHLCV：主周期 4h 恒等返回，其余重采样。"""
    rule = TF_RULES.get(tf, tf)
    if rule is None:
        return df_4h
    return resample_4h(df_4h, rule)


def _ema_last(closes: pd.Series, period: int) -> float:
    return float(closes.ewm(span=period, adjust=False).mean().iloc[-1])


def ema_alignment(df_4h: pd.DataFrame, cfg: dict) -> GateResult:
    """逐币多周期 EMA 方向门。

    对 timeframes（默认 4h/8h/12h/1d）各算 EMA(ema_period，默认 25)，
    比较该周期最后一根已收盘 close vs 其 EMA：
      全部在上且票数 >= min_align → "long"；全部在下 → "short"；否则 "none"。
    某周期重采样后根数 < ema_period 视为数据不足（above=None）。
    """
    timeframes = list(cfg.get("timeframes", ["4h", "8h", "12h", "1d"]))
    period = int(cfg.get("ema_period", 25))
    min_align = int(cfg.get("min_align", len(timeframes)))

    aboves: list[bool | None] = []
    detail: dict = {}
    for tf in timeframes:
        frame = _tf_frame(df_4h, tf)
        if frame is None or len(frame) < period:
            aboves.append(None)
            detail[tf] = {"above": None, "reason": "insufficient"}
            continue
        close = float(frame["close"].iloc[-1])
        ema = _ema_last(frame["close"], period)
        above = close > ema
        aboves.append(above)
        detail[tf] = {"close": round(close, 6), "ema": round(ema, 6), "above": above}

    allow, count = _alignment_decision(aboves, min_align)
    return GateResult(allow=allow, aligned_count=count, detail=detail)
```

- [ ] **Step 4: 跑测试确认通过**

Run: `.venv/bin/pytest tests/test_trend_gate.py -v`
Expected: PASS（共 12 passed）

- [ ] **Step 5: 提交**

```bash
git add scanner/trend_gate.py tests/test_trend_gate.py
git commit -m "feat(trend_gate): 多周期 EMA25 方向门主函数"
```

---

## Task 4: `fetch_klines` / `fetch_klines_batch` 支持多周期

**Files:**
- Modify: `scanner/kline.py:85-107`（`fetch_klines`）、`scanner/kline.py:110-156`（`fetch_klines_batch`）
- Test: `tests/test_kline.py`（若不存在则 Create）

- [ ] **Step 1: 写失败测试**

```python
# tests/test_kline.py  追加（若文件不存在则新建并加 import pandas as pd）
import pandas as pd
import scanner.kline as kline


class _FakeExchange:
    def milliseconds(self):
        # 固定 now = 2025-01-11 00:00 UTC
        return int(pd.Timestamp("2025-01-11 00:00", tz="UTC").timestamp() * 1000)

    def parse_timeframe(self, tf):
        return {"1d": 86400, "4h": 14400}[tf]

    def fetch_ohlcv(self, symbol, timeframe, since, limit):
        # 返回 10 根 4h bar，最后一根「正在形成」（open == now）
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
```

- [ ] **Step 2: 跑测试确认失败**

Run: `.venv/bin/pytest tests/test_kline.py::test_fetch_klines_4h_drops_forming_bar -v`
Expected: FAIL（`fetch_klines() got an unexpected keyword argument 'timeframe'`）

- [ ] **Step 3: 改 `fetch_klines` 支持 `timeframe`/`limit` 并通用化丢弃未收盘 bar**

把 `scanner/kline.py:85-107` 整个 `fetch_klines` 替换为：

```python
def fetch_klines(
    symbol: str,
    days: int = 30,
    use_futures: bool = True,
    timeframe: str = "1d",
    limit: int | None = None,
) -> pd.DataFrame | None:
    """从 Binance 拉取 K 线。默认日线、合约 K 线。

    timeframe: 任意 ccxt 周期（"4h"/"8h"/"1d"…）。
    limit: 取多少根；None 时按 days 估算。
    丢弃最后一根未收盘 bar（open 距 now 不足一个完整周期），保证检测确定性。
    """
    exchange = _get_binance_usdm() if use_futures else _get_exchange()
    fetch_symbol = symbol
    if use_futures and not symbol.endswith(":USDT"):
        fetch_symbol = f"{symbol}:USDT"
    tf_sec = exchange.parse_timeframe(timeframe)
    if limit is None:
        limit = max(1, days * 86400 // tf_sec)
    try:
        since = exchange.milliseconds() - limit * tf_sec * 1000
        ohlcv = exchange.fetch_ohlcv(fetch_symbol, timeframe=timeframe, since=since, limit=limit)
    except (ccxt.BadSymbol, ccxt.ExchangeError):
        return None
    except (ccxt.NetworkError, ccxt.RequestTimeout):
        return None

    if not ohlcv:
        return None

    df = pd.DataFrame(ohlcv, columns=["timestamp", "open", "high", "low", "close", "volume"])
    df["timestamp"] = pd.to_datetime(df["timestamp"], unit="ms")
    # 丢弃未收盘 bar：bar open 距 now 不足一个完整周期者尚未收盘
    now = pd.Timestamp.utcnow().tz_localize(None)
    cutoff = now - pd.Timedelta(seconds=tf_sec)
    df = df[df["timestamp"] <= cutoff].reset_index(drop=True)
    return df if len(df) > 0 else None
```

- [ ] **Step 4: 跑测试确认通过**

Run: `.venv/bin/pytest tests/test_kline.py::test_fetch_klines_4h_drops_forming_bar -v`
Expected: PASS

- [ ] **Step 5: 给 `fetch_klines_batch` 透传 `timeframe`/`limit`**

把 `scanner/kline.py:110-115` 的签名与两处 `fetch_klines(...)` 调用改为透传。签名改为：

```python
def fetch_klines_batch(
    symbols: list[str],
    days: int = 30,
    delay: float = 0.0,
    workers: int = 10,
    timeframe: str = "1d",
    limit: int | None = None,
) -> dict[str, pd.DataFrame]:
```

串行分支（约 134 行）：`df = fetch_klines(symbol, days, timeframe=timeframe, limit=limit)`
并发分支（约 143 行）：`futures = {pool.submit(fetch_klines, s, days, True, timeframe, limit): s for s in symbols}`

- [ ] **Step 6: 跑既有 kline 测试确认无回归**

Run: `.venv/bin/pytest tests/test_kline.py -v`
Expected: PASS（日线默认路径不受影响）

- [ ] **Step 7: 提交**

```bash
git add scanner/kline.py tests/test_kline.py
git commit -m "feat(kline): fetch_klines/batch 支持多周期与 limit"
```

---

## Task 5: `run_fib` 接入方向门、改 4h 取数、删 BTC 门

**Files:**
- Modify: `main.py:660-734`（`run_fib`：取数、BTC 门、检测循环）
- Test: `tests/test_run_fib_gate.py`（Create）

- [ ] **Step 1: 写失败测试**

```python
# tests/test_run_fib_gate.py
import numpy as np
import pandas as pd

import main as m
from scanner.signal import SignalConfig


def _uptrend_4h(n=400) -> pd.DataFrame:
    ts = pd.date_range("2025-01-01", periods=n, freq="4h")
    c = np.array([100 + i for i in range(n)], dtype=float)
    return pd.DataFrame({"timestamp": ts, "open": c, "high": c + 1,
                         "low": c - 1, "close": c, "volume": np.full(n, 100.0)})


def test_run_fib_gate_blocks_short_in_uptrend(monkeypatch):
    """上行趋势：门只放行 long，故传给 detect 的 direction 必为 long_only。"""
    seen = {}

    def fake_detect(df, direction="both", cfg=None):
        seen["direction"] = direction
        from scanner.fib_detector import _no_match
        return _no_match()

    monkeypatch.setattr(m, "fetch_klines_batch",
                        lambda *a, **k: {"AAA/USDT": _uptrend_4h()})
    monkeypatch.setattr("scanner.fib_detector.detect_fib_setup", fake_detect)
    monkeypatch.setattr(m, "detect_fib_setup", fake_detect, raising=False)

    cfg = {"fib": {"trend_gate": {"enabled": True}}}
    m.run_fib(cfg, SignalConfig(), symbols_override=["AAA/USDT"])
    assert seen.get("direction") == "long_only"
```

> 注：`run_fib` 内部用 `from scanner.fib_detector import detect_fib_setup` 局部导入，测试同时 patch 源模块属性。实现 Step 3 时把该 import 提到便于 patch 的位置（见下）。

- [ ] **Step 2: 跑测试确认失败**

Run: `.venv/bin/pytest tests/test_run_fib_gate.py -v`
Expected: FAIL（当前 `run_fib` 不按逐币门约束方向，`direction` 为 `"both"`）

- [ ] **Step 3: 改 `run_fib`**

3a. 取数（`main.py:689-691`）改为 4h，约 720 根（≈120 天）：

```python
    print(f"[2/3] 从Binance拉取4h K线（{len(symbols)}个交易对，约120天）...")
    klines = fetch_klines_batch(symbols, timeframe="4h", limit=720, delay=0.5)
    print(f"       成功获取 {len(klines)} 个交易对的K线")
```

3b. 删除 BTC 门整段（`main.py:693-708`，即 `btc_filter`/`btc_bullish`/`btc_ema` 计算与打印）。

3c. 在 `from scanner.fib_detector import detect_fib_setup`（667 行）下方增加：

```python
    from scanner.trend_gate import ema_alignment
    gate_cfg = fib_cfg.get("trend_gate", {}) if isinstance(fib_cfg.get("trend_gate"), dict) else {}
    gate_enabled = gate_cfg.get("enabled", True)
```

3d. 检测循环（`main.py:711-717`）替换为逐币门约束方向 + 删 BTC skip：

```python
    print("[3/3] 斐波价格行为检测中...")
    matches = []
    for symbol, df in klines.items():
        if gate_enabled:
            gate = ema_alignment(df, gate_cfg)
            if gate.allow == "none":
                continue
            sym_direction = "long_only" if gate.allow == "long" else "short_only"
        else:
            sym_direction = direction
        setup = detect_fib_setup(df, direction=sym_direction, cfg=fib_cfg)
        if not setup.matched:
            continue
        matches.append({
```

3e. 在 `matches.append({...})` 的 `"score_breakdown": setup.breakdown,` 之后追加门明细（约 732 行）：

```python
            "trend_gate": (gate.detail if gate_enabled else None),
```

- [ ] **Step 4: 跑测试确认通过**

Run: `.venv/bin/pytest tests/test_run_fib_gate.py -v`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add main.py tests/test_run_fib_gate.py
git commit -m "feat(fib): run_fib 接入多周期 EMA 方向门，改 4h 取数，删 BTC 门"
```

---

## Task 6: `_run_fib_backtest` 接入方向门、删 fib 的 BTC 门

**Files:**
- Modify: `scanner/backtest.py:275-318`（仅 `_run_fib_backtest`；**保留 `_build_btc_bullish_map`**，它仍服务 accumulation/divergence）
- Modify: `tests/test_backtest_fib.py`（替换 btc_filter 测试、smoke 测试关门）
- Test: `tests/test_backtest_fib.py`（新增门测试）

- [ ] **Step 1: 写失败测试 + 改既有测试**

新增门测试（追加到 `tests/test_backtest_fib.py`）：

```python
def test_fib_backtest_gate_blocks_when_misaligned(monkeypatch):
    """门返回 none 时该窗口不产出命中。"""
    import scanner.backtest as bt
    from scanner.trend_gate import GateResult
    monkeypatch.setattr(bt, "ema_alignment",
                        lambda df, cfg: GateResult("none", 0, {}))
    hits = run_backtest(
        {"AAA/USDT": _make_fib_klines()},
        config={"fib": {"pivot_left": 3, "pivot_right": 3,
                        "trend_gate": {"enabled": True}}},
        mode="fib",
    )
    assert hits == []
```

把既有 `test_run_fib_backtest_smoke`（及其它纯 fib 机制测试）的 config 加上关门，保持只测 fib 机制：
`config={"fib": {"pivot_left": 3, "pivot_right": 3, "trend_gate": {"enabled": False}}}`

删除针对 fib `btc_filter` 的测试（`tests/test_backtest_fib.py` 中 monkeypatch `_build_btc_bullish_map` 的两处用例，约 90-122 行）——该门已从 fib 移除。

- [ ] **Step 2: 跑测试确认失败**

Run: `.venv/bin/pytest tests/test_backtest_fib.py::test_fib_backtest_gate_blocks_when_misaligned -v`
Expected: FAIL（`module 'scanner.backtest' has no attribute 'ema_alignment'`）

- [ ] **Step 3: 改 `_run_fib_backtest`**

3a. 文件顶部 import 区加：`from scanner.trend_gate import ema_alignment`（与现有 import 同段）。

3b. 把 `_run_fib_backtest`（275-318 行）整体替换为：

```python
def _run_fib_backtest(klines: dict[str, pd.DataFrame], config: dict) -> list[BacktestHit]:
    """斐波模式滑动窗口回测（多周期 EMA 方向门逐窗套用，多空皆可）。"""
    from scanner.fib_detector import detect_fib_setup

    fib_cfg = config.get("fib", {}) if isinstance(config.get("fib"), dict) else {}
    direction = fib_cfg.get("direction", "both")
    gate_cfg = fib_cfg.get("trend_gate", {}) if isinstance(fib_cfg.get("trend_gate"), dict) else {}
    gate_enabled = gate_cfg.get("enabled", True)

    def detect(slice_df: pd.DataFrame):
        if gate_enabled:
            gate = ema_alignment(slice_df, gate_cfg)
            if gate.allow == "none":
                return None
            det_dir = "long_only" if gate.allow == "long" else "short_only"
        else:
            det_dir = direction
        setup = detect_fib_setup(slice_df, direction=det_dir, cfg=fib_cfg)
        if not setup.matched:
            return None
        comps = {c["name"]: c["score"] for c in setup.breakdown.get("components", [])}
        return True, setup.score, 0, {
            "signal_type": setup.signal_type,
            "pattern": setup.pattern,
            "fib_ratio": setup.fib_ratio,
            "pa_strength": float(comps.get("价格行为", 0.0)),
            "structure_aligned": bool(setup.structure_aligned),
            "volume_ratio": float(setup.volume_ratio),
        }

    return _sliding_backtest(
        klines,
        detect_fn=detect,
        dedup_gap=10,
        min_history=40,
        mode_label=MODE_FIB,
    )
```

> 删去原 306-318 行的 BTC 门后处理；`_build_btc_bullish_map` 函数本身**不动**（accumulation/divergence 仍用）。

- [ ] **Step 4: 跑测试确认通过**

Run: `.venv/bin/pytest tests/test_backtest_fib.py -v`
Expected: PASS（门测试通过，smoke/机制测试在关门下通过，btc_filter 用例已删）

- [ ] **Step 5: 跑全回测测试套件确认无回归**

Run: `.venv/bin/pytest tests/test_backtest.py tests/test_backtest_fib.py -v`
Expected: PASS（accumulation/divergence 的 BTC 门测试不受影响）

- [ ] **Step 6: 提交**

```bash
git add scanner/backtest.py tests/test_backtest_fib.py
git commit -m "feat(fib): 回测接入多周期 EMA 方向门，移除 fib 的 BTC 门"
```

---

## Task 7: 调度改 4h + 配置文件

**Files:**
- Modify: `main.py:62-64`（`ScheduleConfig`）、`main.py:118-123`（加载）、`main.py:1096`+`1170`（cron 注册）
- Modify: `config.yaml`（`fib.trend_gate` 块，删 `btc_filter`/`btc_ema`）
- Test: `tests/test_schedule_config.py`（Create）

- [ ] **Step 1: 写失败测试**

```python
# tests/test_schedule_config.py
from main import ScheduleConfig


def test_schedule_config_default_4h_cron_hours():
    cfg = ScheduleConfig()
    assert cfg.scan_cron_hours == "0,4,8,12,16,20"
```

- [ ] **Step 2: 跑测试确认失败**

Run: `.venv/bin/pytest tests/test_schedule_config.py -v`
Expected: FAIL（`ScheduleConfig` 无 `scan_cron_hours` 字段）

- [ ] **Step 3: 加字段 + 加载 + cron 注册改 4h**

3a. `ScheduleConfig`（62-64 行）增字段：

```python
class ScheduleConfig:
    scan_time: str = "08:00"          # 仍提供 minute（分钟对齐 4h 收盘后）
    monitor_interval: int = 60
    scan_cron_hours: str = "0,4,8,12,16,20"  # 每 4h 触发扫描
```

3b. 加载（120-123 行）增：

```python
    schedule_config = ScheduleConfig(
        scan_time=s.get("scan_time", "08:00"),
        monitor_interval=s.get("monitor_interval", 60),
        scan_cron_hours=s.get("scan_cron_hours", "0,4,8,12,16,20"),
    )
```

3c. cron 注册（1170 行）把 `hour=hour` 改为多时段：

```python
    scheduler.add_job(daily_scan, "cron",
                      hour=schedule_config.scan_cron_hours, minute=minute,
                      id="daily_scan")
    logger.info("定时扫描已注册: 启动后10秒执行一次（仅扫描），之后每 4h (%s) 第 %d 分扫描+下单",
                schedule_config.scan_cron_hours, minute)
```

（`hour, minute = map(int, schedule_config.scan_time.split(":"))` 保留，仍取 minute。）

- [ ] **Step 4: 跑测试确认通过**

Run: `.venv/bin/pytest tests/test_schedule_config.py -v`
Expected: PASS

- [ ] **Step 5: 改 `config.yaml`**

在 `fib:` 块下，删除 `btc_filter` / `btc_ema`（若存在），加入：

```yaml
fib:
  trend_gate:
    enabled: true
    source_timeframe: "4h"
    timeframes: ["4h", "8h", "12h", "1d"]
    ema_period: 25
    min_align: 4        # = 周期数，严格全对齐；调小（如 3）容忍大级别滞后一拍
```

- [ ] **Step 6: 跑全套测试确认整体无回归**

Run: `.venv/bin/pytest tests/ -q`
Expected: PASS（全绿）

- [ ] **Step 7: 提交**

```bash
git add main.py config.yaml tests/test_schedule_config.py
git commit -m "feat(fib): 调度改每 4h，新增 trend_gate 配置块"
```

---

## Task 8（手动，非代码）：4h 参数重标定

> 这是 spec「风险 1」的收口，不写代码，但**上线前必做**，否则 4h 上信号量/胜率不可知。

- [ ] **Step 1: 用 4h 数据重跑回测看命中量**

Run: `.venv/bin/python main.py backtest --mode fib --days 120`
Expected: 输出 4h fib 命中数与 3/7/14/30 收益统计；确认命中量不为 0、胜率可接受。

- [ ] **Step 2: 重跑 Optuna 标定 4h 参数**

Run: `.venv/bin/python main.py optimize run`（mode fib）
说明：`min_swing_pct=0.10`、`pivot_left/right=5` 是日线口径，4h 多半需要更小的 `min_swing_pct`。检查 `optimize report` 产出的 `fib_optimized.json` 是否通过 `is_healthy` 样本外验收。

- [ ] **Step 3: 记录结论**

把 4h 标定后的命中量/胜率/参数写入 `claude-handoff.md` 或 commit message，供上线决策。

---

## Self-Review 记录

- **Spec 覆盖**：①4h 主周期→Task 4+5；②多周期 EMA 门→Task 1-3；③门接入实时→Task 5；④门接入回测→Task 6；⑤删 BTC 门→Task 5/6；⑥调度 4h→Task 7；⑦配置块→Task 7；⑧参数重标定风险→Task 8。无遗漏。
- **类型一致**：`GateResult(allow/aligned_count/detail)`、`ema_alignment(df_4h, cfg)`、`resample_4h(df_4h, rule)`、`_alignment_decision(aboves, min_align)` 在 Task 1-3 定义，Task 5/6 调用签名一致。
- **保留项**：`_build_btc_bullish_map` 仅从 fib 路径解绑，函数与其 accumulation/divergence 用例不动（Task 6 Step 5 验证）。
