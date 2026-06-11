# 手动一键限价下单 `order` 命令 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 新增 `python main.py order` 命令,把对话里口算的点位(入场/止损/止盈 + 保证金/杠杆)转成币安永续的限价委托 + TPSL,默认实盘但下单前需 `yes` 确认。

**Architecture:** 可测逻辑全部抽成 `scanner/trader/manual.py` 纯函数(请求数据类、安全校验、张数计算、TradeSignal 构造、预览文本)。真实下单复用 `scanner/trader/executor.py::execute_trade()`(限价开仓 + TPSL + 失败撤主单),仅给它加一个向后兼容的 `is_short` 参数以绕开 magic-string 方向耦合。`main.py::run_order_cli()` 只做 IO 编排(查余额、打印预览、读确认、调用下单)。

**Tech Stack:** Python 3.13, ccxt(binanceusdm), argparse, pytest, dataclasses。

---

## 文件结构

| 文件 | 改动 | 职责 |
|---|---|---|
| `scanner/trader/manual.py` | 创建 | `ManualOrderRequest` + `compute_amount` + `validate` + `build_signal` + `format_preview`(全纯函数) |
| `scanner/trader/executor.py` | 修改 | `execute_trade()` 加 `is_short: bool \| None = None` |
| `main.py` | 修改 | 新增 `run_order_cli()`,known_subcommands 加 `"order"` |
| `cli/__init__.py` | 修改 | 注册 `order` 子命令 + dispatch |
| `tests/test_manual.py` | 创建 | manual.py 全部纯函数的单元测试 |
| `tests/test_executor_is_short.py` | 创建 | execute_trade 的 is_short 参数测试(mock exchange) |

---

## Task 1: ManualOrderRequest 数据类 + compute_amount

**Files:**
- Create: `scanner/trader/manual.py`
- Test: `tests/test_manual.py`

- [ ] **Step 1: Write the failing test**

```python
# tests/test_manual.py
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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/pytest tests/test_manual.py -q`
Expected: FAIL — `ModuleNotFoundError: No module named 'scanner.trader.manual'`

- [ ] **Step 3: Write minimal implementation**

```python
# scanner/trader/manual.py
"""手动下单纯函数层：请求数据类、校验、张数、TradeSignal 构造、预览文本。

不发网络请求、不碰数据库——全部可单元测试。真实下单见 executor.execute_trade。
"""

from dataclasses import dataclass

# 与 config.trading.safety_factor 一致：止损必须在爆仓线之前留 1.5 倍缓冲。
SAFETY_FACTOR = 1.5


@dataclass(frozen=True)
class ManualOrderRequest:
    symbol: str          # "OPN/USDT"
    side: str            # "long" | "short"
    entry: float
    stop_loss: float
    take_profit: float
    margin_usdt: float
    leverage: int


def compute_amount(margin_usdt: float, leverage: int, entry: float) -> float:
    """张数 = 保证金 * 杠杆 / 入场价。"""
    return margin_usdt * leverage / entry
```

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/pytest tests/test_manual.py -q`
Expected: PASS (3 passed)

- [ ] **Step 5: Commit**

```bash
git add scanner/trader/manual.py tests/test_manual.py
git commit -m "feat(order): ManualOrderRequest 数据类 + compute_amount"
```

---

## Task 2: validate 安全校验

**Files:**
- Modify: `scanner/trader/manual.py`
- Test: `tests/test_manual.py`

- [ ] **Step 1: Write the failing test**

```python
# 追加到 tests/test_manual.py
from scanner.trader.manual import validate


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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/pytest tests/test_manual.py::TestValidate -q`
Expected: FAIL — `ImportError: cannot import name 'validate'`

- [ ] **Step 3: Write minimal implementation**

```python
# 追加到 scanner/trader/manual.py
import math


def validate(
    req: ManualOrderRequest,
    max_leverage: int,
    exchange_max_leverage: int,
    available_usdt: float,
) -> list[str]:
    """返回错误信息列表，空列表表示通过。"""
    errs: list[str] = []

    # 正数校验
    for name, val in (("入场", req.entry), ("止损", req.stop_loss),
                      ("止盈", req.take_profit), ("保证金", req.margin_usdt)):
        if val <= 0:
            errs.append(f"{name}价/值必须为正，得到 {val}")
    if req.leverage < 1:
        errs.append(f"杠杆必须 >= 1，得到 {req.leverage}")
    if errs:
        return errs  # 基础值非法时后续计算无意义

    # 方向一致性
    if req.side == "long":
        if not (req.stop_loss < req.entry < req.take_profit):
            errs.append("做多方向错误：要求 止损 < 入场 < 止盈")
    elif req.side == "short":
        if not (req.take_profit < req.entry < req.stop_loss):
            errs.append("做空方向错误：要求 止盈 < 入场 < 止损")
    else:
        errs.append(f"side 必须是 long/short，得到 {req.side}")

    # 爆仓保护：止损距离 * 杠杆 不能接近 1
    stop_dist = abs(req.entry - req.stop_loss) / req.entry
    if stop_dist > 0:
        max_safe = math.floor(1.0 / (stop_dist * SAFETY_FACTOR))
        if req.leverage > max_safe:
            errs.append(f"杠杆 {req.leverage}x 过高有爆仓风险（止损距离 {stop_dist:.1%}），"
                        f"最大安全杠杆 {max_safe}x")

    # 余额
    if req.margin_usdt > available_usdt:
        errs.append(f"保证金 {req.margin_usdt} 超过可用余额 {available_usdt:.2f} USDT")

    # 杠杆上限
    cap = min(max_leverage, exchange_max_leverage)
    if req.leverage > cap:
        errs.append(f"杠杆超上限：{req.leverage}x > {cap}x（config {max_leverage}x / 交易所 {exchange_max_leverage}x）")

    return errs
```

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/pytest tests/test_manual.py::TestValidate -q`
Expected: PASS (9 passed)

- [ ] **Step 5: Commit**

```bash
git add scanner/trader/manual.py tests/test_manual.py
git commit -m "feat(order): validate 安全校验（方向/爆仓/余额/杠杆）"
```

---

## Task 3: build_signal 构造 TradeSignal

**Files:**
- Modify: `scanner/trader/manual.py`
- Test: `tests/test_manual.py`

- [ ] **Step 1: Write the failing test**

```python
# 追加到 tests/test_manual.py
from scanner.trader.manual import build_signal
from scanner.signal import TradeSignal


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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/pytest tests/test_manual.py::TestBuildSignal -q`
Expected: FAIL — `ImportError: cannot import name 'build_signal'`

- [ ] **Step 3: Write minimal implementation**

```python
# 追加到 scanner/trader/manual.py（文件顶部 import 区加：from scanner.signal import TradeSignal）
from scanner.signal import TradeSignal


def build_signal(req: ManualOrderRequest) -> TradeSignal:
    """把手动请求转成 TradeSignal。方向不靠 signal_type，而由调用方显式传 is_short。"""
    return TradeSignal(
        symbol=req.symbol,
        price=req.entry,
        score=0.0,
        drop_pct=0.0,
        volume_ratio=0.0,
        window_days=0,
        entry_price=req.entry,
        stop_loss_price=req.stop_loss,
        take_profit_price=req.take_profit,
        hold_days=0,
        signal_type="manual",
        mode="manual",
    )
```

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/pytest tests/test_manual.py::TestBuildSignal -q`
Expected: PASS (2 passed)

- [ ] **Step 5: Commit**

```bash
git add scanner/trader/manual.py tests/test_manual.py
git commit -m "feat(order): build_signal 构造 TradeSignal"
```

---

## Task 4: format_preview 订单预览文本

**Files:**
- Modify: `scanner/trader/manual.py`
- Test: `tests/test_manual.py`

- [ ] **Step 1: Write the failing test**

```python
# 追加到 tests/test_manual.py
from scanner.trader.manual import format_preview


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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/pytest tests/test_manual.py::TestFormatPreview -q`
Expected: FAIL — `ImportError: cannot import name 'format_preview'`

- [ ] **Step 3: Write minimal implementation**

```python
# 追加到 scanner/trader/manual.py
def format_preview(req: ManualOrderRequest, amount: float) -> str:
    """生成下单前的人类可读预览文本。"""
    side_cn = "做多" if req.side == "long" else "做空"
    sl_pct = (req.stop_loss / req.entry - 1) * 100
    tp_pct = (req.take_profit / req.entry - 1) * 100
    notional = amount * req.entry
    worst = amount * abs(req.entry - req.stop_loss)
    best = amount * abs(req.take_profit - req.entry)
    rr = best / worst if worst > 0 else 0.0
    return (
        "⚠️ 实盘下单确认 ──────────────────\n"
        f"  {req.symbol}   {side_cn}   限价委托\n"
        f"  入场 {req.entry:g}   止损 {req.stop_loss:g}({sl_pct:+.1f}%)   "
        f"止盈 {req.take_profit:g}({tp_pct:+.1f}%)\n"
        f"  保证金 {req.margin_usdt:g} USDT   杠杆 {req.leverage}x   "
        f"张数 {amount:g}   名义 {notional:.1f} USDT\n"
        f"  最坏亏损 ≈ -{worst:.1f} USDT   最好盈利 ≈ +{best:.1f} USDT   盈亏比 1:{rr:.1f}\n"
        "─────────────────────────────────"
    )
```

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/pytest tests/test_manual.py::TestFormatPreview -q`
Expected: PASS (3 passed)

- [ ] **Step 5: Commit**

```bash
git add scanner/trader/manual.py tests/test_manual.py
git commit -m "feat(order): format_preview 订单预览文本"
```

---

## Task 5: execute_trade 加 is_short 参数

**Files:**
- Modify: `scanner/trader/executor.py:34-48`
- Test: `tests/test_executor_is_short.py`

- [ ] **Step 1: Write the failing test**

```python
# tests/test_executor_is_short.py
"""验证 execute_trade 的 is_short 参数决定开仓方向，且向后兼容旧的 signal_type 逻辑。"""

from unittest.mock import MagicMock
import pytest

from scanner.signal import TradeSignal
from scanner.trader import executor


def _signal(signal_type=""):
    return TradeSignal(
        symbol="OPN/USDT", price=0.222, score=0.0, drop_pct=0.0, volume_ratio=0.0,
        window_days=0, entry_price=0.222, stop_loss_price=0.206, take_profit_price=0.293,
        hold_days=0, signal_type=signal_type, mode="manual",
    )


@pytest.fixture
def patched(monkeypatch):
    """把落库函数替换为 no-op，position_side_params 返回空。"""
    monkeypatch.setattr(executor, "save_order", lambda **k: None)
    monkeypatch.setattr(executor, "save_position", lambda **k: None)
    monkeypatch.setattr(executor, "update_order_status", lambda *a, **k: None)
    monkeypatch.setattr(executor, "position_side_params", lambda is_short, ex: {})


def _mock_exchange():
    ex = MagicMock()
    ex.create_order.return_value = {"id": "OID"}
    return ex


def test_is_short_true_opens_sell(patched):
    ex = _mock_exchange()
    executor.execute_trade(ex, _signal(), amount=100.0, leverage=3, is_short=True)
    # 第一次 create_order 是开仓单
    first = ex.create_order.call_args_list[0]
    assert first.kwargs["side"] == "sell"


def test_is_short_false_opens_buy(patched):
    ex = _mock_exchange()
    executor.execute_trade(ex, _signal(), amount=100.0, leverage=3, is_short=False)
    first = ex.create_order.call_args_list[0]
    assert first.kwargs["side"] == "buy"


def test_backward_compat_uses_signal_type(patched):
    # 不传 is_short → 沿用旧逻辑：signal_type == "顶背离" 即做空
    ex = _mock_exchange()
    executor.execute_trade(ex, _signal(signal_type="顶背离"), amount=100.0, leverage=3)
    first = ex.create_order.call_args_list[0]
    assert first.kwargs["side"] == "sell"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/pytest tests/test_executor_is_short.py -q`
Expected: FAIL — `TypeError: execute_trade() got an unexpected keyword argument 'is_short'`

- [ ] **Step 3: Write minimal implementation**

修改 `scanner/trader/executor.py`,函数签名与开头方向判断:

```python
def execute_trade(
    exchange: ccxt.binanceusdm,
    signal: TradeSignal,
    amount: float,
    leverage: int,
    is_short: bool | None = None,
) -> bool:
    """执行单笔交易：设杠杆 → 限价开仓 → 挂 TPSL。

    如果 TPSL 挂失败，会撤掉主单保证不出现裸仓。
    is_short=None 时沿用旧逻辑（signal_type=="顶背离"），手动下单显式传入方向。
    Returns True 如果成功，False 如果跳过。
    """
    symbol = signal.symbol
    if is_short is None:
        is_short = signal.signal_type == "顶背离"
    side = "sell" if is_short else "buy"
    ps_params = position_side_params(is_short, exchange)
```

(其余函数体不变。)

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/pytest tests/test_executor_is_short.py -q`
Expected: PASS (3 passed)

- [ ] **Step 5: Commit**

```bash
git add scanner/trader/executor.py tests/test_executor_is_short.py
git commit -m "feat(order): execute_trade 加 is_short 参数（向后兼容）"
```

---

## Task 6: run_order_cli 编排 + CLI 注册

**Files:**
- Modify: `main.py`(新增 `run_order_cli`,known_subcommands 加 `"order"`)
- Modify: `cli/__init__.py`(注册子命令 + import + dispatch)

> 说明：本任务是 IO 编排(查余额、读 stdin 确认、调真实交易所),核心可测逻辑已在 Task 1-4 覆盖,故不写自动化测试,改为手动 dry 验证(Step 4)。

- [ ] **Step 1: 在 main.py 新增 run_order_cli**

在 `main.py` 的 `def run_levels_cli` 之前插入:

```python
def run_order_cli(
    symbol: str, side: str, entry: float, stop_loss: float, take_profit: float,
    margin: float, leverage: int, trading_config, skip_confirm: bool = False,
) -> None:
    """手动限价下单：校验 → 预览 → 确认 → 下单。代理已在 load_config 注入。"""
    from scanner.kline import get_authed_usdm, _usdm
    from scanner.trader.manual import (
        ManualOrderRequest, validate, compute_amount, build_signal, format_preview,
    )
    from scanner.trader.sizing import get_max_leverage
    from scanner.trader.executor import execute_trade

    if "/" not in symbol:
        symbol = f"{symbol.upper()}/USDT"

    req = ManualOrderRequest(
        symbol=symbol, side=side, entry=entry, stop_loss=stop_loss,
        take_profit=take_profit, margin_usdt=margin, leverage=leverage,
    )

    api_key = trading_config.get_api_key()
    api_secret = trading_config.get_api_secret()
    if not api_key or not api_secret:
        print("[交易] API Key 未配置，请设置 BINANCE_API_KEY 和 BINANCE_API_SECRET")
        return

    proxy = ""
    if _usdm and hasattr(_usdm, "httpsProxy"):
        proxy = _usdm.httpsProxy or ""
    exchange = get_authed_usdm(api_key, api_secret, proxy)

    try:
        exchange_max = get_max_leverage(exchange, symbol)
        balance_info = exchange.fetch_balance()
        available = float(balance_info.get("free", {}).get("USDT", 0))
    except Exception as e:
        print(f"[交易] 查询交易所失败: {e}")
        return

    errs = validate(req, trading_config.max_leverage, exchange_max, available)
    if errs:
        print("[下单被拒]")
        for e in errs:
            print(f"  - {e}")
        return

    amount = compute_amount(margin, leverage, entry)
    amount = float(exchange.amount_to_precision(symbol, amount))

    print(format_preview(req, amount))

    if not skip_confirm:
        ans = input("确认下单? 输入 yes: ").strip()
        if ans != "yes":
            print("已取消。")
            return

    ok = execute_trade(exchange, build_signal(req), amount, leverage,
                       is_short=(side == "short"))
    print("✅ 下单成功" if ok else "❌ 下单失败（详见日志）")
```

- [ ] **Step 2: 在 main.py known_subcommands 加 "order"**

把 `main.py` 中(`def main()` 内)的集合改为包含 `"order"`:

```python
    known_subcommands = {"scan", "backtest", "track", "history", "serve", "stats", "optimize", "retrain", "sentiment", "portfolio", "digest", "positioning", "levels", "order"}
```

- [ ] **Step 3: 在 cli/__init__.py 注册 order 子命令**

在 `cli/__init__.py` 的 `# ── levels ──` 区块之后加:

```python
    # ── order ─────────────────────────────────────────────
    p_order = sub.add_parser("order", help="手动限价下单（入场/止损/止盈 + 保证金/杠杆）")
    p_order.add_argument("symbol", help="交易对，如 OPN 或 OPN/USDT")
    p_order.add_argument("--side", required=True, choices=["long", "short"], help="方向")
    p_order.add_argument("--entry", required=True, type=float, help="入场价（限价）")
    p_order.add_argument("--sl", required=True, type=float, dest="sl", help="止损价")
    p_order.add_argument("--tp", required=True, type=float, dest="tp", help="止盈价")
    p_order.add_argument("--margin", required=True, type=float, help="保证金 USDT")
    p_order.add_argument("--lev", required=True, type=int, help="杠杆")
    p_order.add_argument("--yes", action="store_true", help="跳过 yes 确认")
```

在 import block(`from main import (...)`)中加入 `run_order_cli,`。

在 dispatch 链 `elif args.command == "levels":` 之后加:

```python
    elif args.command == "order":
        run_order_cli(
            args.symbol, args.side, args.entry, args.sl, args.tp,
            args.margin, args.lev, trading_config, skip_confirm=args.yes,
        )
```

- [ ] **Step 4: 手动 dry 验证（不真下单）**

用一个故意触发校验失败的命令,确认走到校验拦截而不会下单(无需真实 API Key 也能看到方向校验前的流程；若 API Key 未配置会在校验前提示并返回):

Run:
```bash
.venv/bin/python main.py order OPN --side long --entry 0.222 --sl 0.25 --tp 0.293 --margin 50 --lev 3
```
Expected: 打印 `[下单被拒]` 且包含 "做多方向错误"（sl 0.25 > entry）——证明校验链生效、未发出真实订单。
（注：若先报 "API Key 未配置" 属正常——说明未设环境变量，同样未下单。）

- [ ] **Step 5: 运行全量测试 + 提交**

```bash
.venv/bin/pytest tests/test_manual.py tests/test_executor_is_short.py -q
# Expected: all pass
git add main.py cli/__init__.py
git commit -m "feat(order): 注册 order 子命令 + run_order_cli 编排（预览+确认+下单）"
```

---

## Self-Review 结论

- **Spec 覆盖**:挂单类型(limit,Task 5 复用)/触发(CLI,Task 6)/仓位杠杆(compute_amount,Task 1)/安全模式(预览+确认,Task 4+6)/五项校验(Task 2)/方向解耦(Task 5)/精度(Task 6 amount_to_precision)/测试(各 Task)——全部有对应任务。
- **类型一致**:`ManualOrderRequest` 字段(symbol/side/entry/stop_loss/take_profit/margin_usdt/leverage)在 Task 1-6 全程一致;`validate` 签名 `(req, max_leverage, exchange_max_leverage, available_usdt)` 在 Task 2 定义、Task 6 调用一致;`execute_trade(..., is_short=)` Task 5 定义、Task 6 调用一致。
- **无占位符**:所有代码步骤含完整代码;Task 6 无自动化测试已说明理由(IO 编排,核心逻辑已被 Task 1-4 纯函数测试覆盖)。
