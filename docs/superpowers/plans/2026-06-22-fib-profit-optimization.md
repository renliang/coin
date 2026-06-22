# Fib 利润优化 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 面向"赚钱"优化 fib——优化器目标从胜率改为 winsorized 期望收益，并加 BTC 顺势门硬丢逆势多单。

**Architecture:** 复用已实现的 fib 优化器与现有 btc_filter 基建。优化器换目标函数；regime 过滤加在扫描/回测层（检测器不动）。

**Tech Stack:** Python 3.13, optuna, pandas, pytest。基于分支 feat/fib-scoring-rewrite（fib_optimizer/detector/backtest 已就绪）。

---

## File Structure

- **Modify** `scanner/optimize/fib_optimizer.py` — `_WinRateResult` 增 `winsor_mean`；`_win_rate_for_params` 计算 winsorized 均值；`_objective` 与 metadata 改用期望收益；`FibParams` 增 `train_mean_return`/`val_mean_return`。
- **Modify** `scanner/backtest.py` — `_run_fib_backtest` 事后按 BTC regime 过滤多单。
- **Modify** `main.py` — `run_fib` 实时扫描加 BTC 顺势门跳过逆势多单。
- **Modify** `config.yaml` — `fib.btc_filter: true` / `fib.btc_ema: 50`。
- **Test** `tests/test_fib_optimizer.py`、`tests/test_backtest_fib.py`（扩充）。

---

## Task 1: 优化器目标改为 winsorized 期望收益

**Files:**
- Modify: `scanner/optimize/fib_optimizer.py`
- Test: `tests/test_fib_optimizer.py`

- [ ] **Step 1: 写失败测试**

加到 `tests/test_fib_optimizer.py`：

```python
def test_winsor_mean_caps_outliers():
    from scanner.optimize.fib_optimizer import _winsor_mean
    # +300% 离群被截到 +50%；普通值不变
    vals = [0.05, 0.05, 0.05, 3.0]
    assert abs(_winsor_mean(vals, cap=0.5) - (0.05 + 0.05 + 0.05 + 0.5) / 4) < 1e-9


def test_winrate_result_has_winsor_mean():
    from scanner.optimize.fib_optimizer import _win_rate_for_params, FibParams
    hits = [_hit(f"2026-01-{d:02d}", 0.05) for d in range(1, 12)]
    p = FibParams(0.35, 0.25, 0.25, 0.15, 0.5, 0.618, 1.2, {}, {}, min_score=0.0)
    res = _win_rate_for_params(hits, p, min_samples=5)
    assert res is not None
    assert hasattr(res, "winsor_mean")
    assert res.winsor_mean > 0  # 全为 +5% → winsor 均值 = 0.05


def test_optimize_maximizes_expectancy():
    # 高期望组（+8%）vs 低期望组（-5%），优化后应优先选中高期望
    hi = [_hit(f"2026-01-{d:02d}", 0.08, pattern="pin", stype="斐波回调空") for d in range(1, 21)]
    lo = [_hit(f"2026-03-{d:02d}", -0.05, pattern="mss", stype="结构突破多") for d in range(1, 21)]
    res = optimize_fib_params(hi + lo, n_trials=30, min_samples=5)
    assert res.val_mean_return >= 0  # 选中的合格集期望非负
```

（`_hit` helper 已在该测试文件中定义，沿用。）

- [ ] **Step 2: 运行确认失败**

Run: `.venv/bin/pytest tests/test_fib_optimizer.py::test_winsor_mean_caps_outliers -v`
Expected: FAIL with `ImportError: cannot import name '_winsor_mean'`

- [ ] **Step 3: 实现**

在 `scanner/optimize/fib_optimizer.py`：

(a) 顶部常量区加：
```python
_WINSOR_CAP = 0.5
```

(b) 加纯函数（放在 `_win_rate_for_params` 之前）：
```python
def _winsor_mean(returns: list[float], cap: float = _WINSOR_CAP) -> float:
    """收益截断到 [-cap, +cap] 后求均值（抗离群的期望收益）。"""
    if not returns:
        return 0.0
    clipped = [max(-cap, min(cap, r)) for r in returns]
    return sum(clipped) / len(clipped)
```

(c) `_WinRateResult` NamedTuple 增字段 `winsor_mean`（放在 `mean_return` 之后、`n_qualified` 之前）：
```python
class _WinRateResult(NamedTuple):
    win_rate: float
    mean_return: float
    winsor_mean: float
    n_qualified: int
```

(d) `_win_rate_for_params` 计算并返回 winsor_mean：
```python
    if len(quals) < min_samples:
        return None
    wr = sum(1 for r in quals if r > 0) / len(quals)
    mr = sum(quals) / len(quals)
    wm = _winsor_mean(quals)
    return _WinRateResult(wr, mr, wm, len(quals))
```

(e) `_objective` 改为最大化训练集 winsor 期望，过拟合惩罚按期望差（绝对差 > 0.01）：
```python
    def _objective(trial: optuna.Trial) -> float:
        # 面向赚钱：最大化训练集 winsorized 期望收益；验证集仅作无偏检验。
        p = _params(trial)
        tr_res = _win_rate_for_params(train, p, min_samples)
        if tr_res is None:
            return -1.0
        objective = tr_res.winsor_mean
        if val:
            val_res = _win_rate_for_params(val, p, min_samples)
            if val_res is not None and tr_res.winsor_mean - val_res.winsor_mean > 0.01:
                objective *= 0.5
        return objective
```
注意：目标可能为负（期望收益可负）。Optuna `direction="maximize"` 仍正确。退化（None）返回 -1.0 作为强惩罚——若真实期望可能低于 -1.0（即 -100%，winsor 后下限 -0.5，不可能），故 -1.0 安全低于任何 winsor 期望下限 -0.5。

(f) `FibParams` 增字段（默认 0.0）：`train_mean_return`、`val_mean_return`（保留既有 train_win_rate/val_win_rate/val_mean_return —— 若 val_mean_return 已存在则复用，新增 train_mean_return）。检查现有字段，避免重复定义。

(g) 优化结束后的 metadata 回填：用 `tr.winsor_mean`/`va` 填 `train_mean_return`/`val_mean_return`，同时保留 win_rate 字段填充（供参考）：
```python
    p.train_win_rate = tr.win_rate if tr is not None else 0.0
    p.train_mean_return = tr.winsor_mean if tr is not None else 0.0
    if va is not None:
        p.val_win_rate = va.win_rate
        p.val_mean_return = va.winsor_mean
        p.n_qualified = va.n_qualified
```

- [ ] **Step 4: 运行测试**

Run: `.venv/bin/pytest tests/test_fib_optimizer.py -v`
Expected: 所有通过（含既有 + 3 新）。既有 `test_optimize_finds_positive_winrate` 仍应通过（全正收益 → winsor 期望为正、被选中）。

- [ ] **Step 5: 提交**

```bash
git add scanner/optimize/fib_optimizer.py tests/test_fib_optimizer.py
git commit -m "feat(fib): 优化器目标改为 winsorized 期望收益"
```

---

## Task 2: 回测按 BTC regime 过滤多单

**Files:**
- Modify: `scanner/backtest.py`（`_run_fib_backtest`）
- Test: `tests/test_backtest_fib.py`

- [ ] **Step 1: 写失败测试**

加到 `tests/test_backtest_fib.py`。用合成 hits 直接测过滤逻辑（不跑全 detect）——构造一个辅助断言：

```python
def test_fib_backtest_btc_filter_drops_downtrend_longs(monkeypatch):
    import scanner.backtest as bt
    from scanner.backtest import BacktestHit, MODE_FIB

    # 三个 hit：逆势日多单、顺势日多单、逆势日空单
    hits = [
        BacktestHit("A/USDT", "2026-01-10", 0, 0.0, 1.0, 0.9,
                    {"3d": 0.0}, mode=MODE_FIB,
                    extras={"signal_type": "斐波回调多", "pattern": "pin", "fib_ratio": 0.5,
                            "pa_strength": 1.0, "structure_aligned": True, "volume_ratio": 1.0}),
        BacktestHit("B/USDT", "2026-01-20", 0, 0.0, 1.0, 0.9,
                    {"3d": 0.0}, mode=MODE_FIB,
                    extras={"signal_type": "斐波回调多", "pattern": "pin", "fib_ratio": 0.5,
                            "pa_strength": 1.0, "structure_aligned": True, "volume_ratio": 1.0}),
        BacktestHit("C/USDT", "2026-01-10", 0, 0.0, 1.0, 0.9,
                    {"3d": 0.0}, mode=MODE_FIB,
                    extras={"signal_type": "斐波回调空", "pattern": "pin", "fib_ratio": 0.5,
                            "pa_strength": 1.0, "structure_aligned": True, "volume_ratio": 1.0}),
    ]
    # 让 _run_fib_backtest 内部的 sliding 直接返回上述 hits
    monkeypatch.setattr(bt, "_sliding_backtest", lambda *a, **k: list(hits))
    # BTC regime：01-10 逆势(False)、01-20 顺势(True)
    monkeypatch.setattr(bt, "_build_btc_bullish_map",
                        lambda klines, ema: {"2026-01-10": False, "2026-01-20": True})

    out = bt._run_fib_backtest({}, {"fib": {"btc_filter": True, "btc_ema": 50}})
    syms = {h.symbol for h in out}
    assert "A/USDT" not in syms   # 逆势多单被丢
    assert "B/USDT" in syms       # 顺势多单保留
    assert "C/USDT" in syms       # 逆势空单保留


def test_fib_backtest_btc_filter_off_keeps_all(monkeypatch):
    import scanner.backtest as bt
    from scanner.backtest import BacktestHit, MODE_FIB
    hits = [BacktestHit("A/USDT", "2026-01-10", 0, 0.0, 1.0, 0.9, {"3d": 0.0}, mode=MODE_FIB,
                        extras={"signal_type": "斐波回调多", "pattern": "pin", "fib_ratio": 0.5,
                                "pa_strength": 1.0, "structure_aligned": True, "volume_ratio": 1.0})]
    monkeypatch.setattr(bt, "_sliding_backtest", lambda *a, **k: list(hits))
    out = bt._run_fib_backtest({}, {"fib": {"btc_filter": False}})
    assert len(out) == 1  # 关闭过滤，保留
```

- [ ] **Step 2: 运行确认失败**

Run: `.venv/bin/pytest tests/test_backtest_fib.py::test_fib_backtest_btc_filter_drops_downtrend_longs -v`
Expected: FAIL（当前 _run_fib_backtest 不过滤，A/USDT 仍在）

- [ ] **Step 3: 实现**

在 `scanner/backtest.py` 的 `_run_fib_backtest` 末尾（`return _sliding_backtest(...)` 处）改为：先取 hits，再按 regime 过滤。替换函数尾部：

```python
    hits = _sliding_backtest(
        klines,
        detect_fn=detect,
        dedup_gap=10,
        min_history=40,
        mode_label=MODE_FIB,
    )

    # BTC 顺势门：逆势日(BTC<EMA)硬丢多单，空单不受影响。
    btc_filter = bool(fib_cfg.get("btc_filter", False))
    if not btc_filter:
        return hits
    btc_ema = int(fib_cfg.get("btc_ema", 50))
    bullish_map = _build_btc_bullish_map(klines, btc_ema)
    if not bullish_map:
        return hits  # 无 BTC 数据/不足，退化为不过滤
    kept = []
    for h in hits:
        is_long = h.extras.get("signal_type", "").endswith("多")
        if is_long and bullish_map.get(h.detect_date, True) is False:
            continue
        kept.append(h)
    return hits if not kept and hits else kept
```
注：`bullish_map.get(h.detect_date, True)` —— 日期不在 map（EMA 预热期）时默认放行，安全。最后一行守卫：极端情况下若过滤后为空但原本有 hit，保留原 hits 以免空回测（防御；正常不会触发，因为空单与顺势多单通常存在）。**简化**：若觉得该守卫多余可改为直接 `return kept`——由实现者判断，二选一并在测试中体现。推荐直接 `return kept`（语义更清晰，测试已覆盖空单/顺势多单保留）。

最终采用：
```python
    return kept
```

- [ ] **Step 4: 运行测试**

Run: `.venv/bin/pytest tests/test_backtest_fib.py -v`
Expected: 全通过（含既有 + 2 新）。

- [ ] **Step 5: 提交**

```bash
git add scanner/backtest.py tests/test_backtest_fib.py
git commit -m "feat(fib): 回测按 BTC 顺势门过滤逆势多单"
```

---

## Task 3: 实时扫描 run_fib 加 BTC 顺势门

**Files:**
- Modify: `main.py`（`run_fib`，约 660-700 行）
- Test: 手动冒烟（依赖网络，无单测；逻辑与回测共用 `_build_btc_bullish_map` 语义）

- [ ] **Step 1: 实现 BTC 顺势判定**

在 `run_fib` 的 `klines = fetch_klines_batch(...)` 之后、检测循环 `for symbol, df in klines.items():` 之前，插入：

```python
    # BTC 顺势门：逆势(BTC<EMA)时跳过多单候选。复用 klines 中的 BTC，无则退化不过滤。
    btc_filter = bool(fib_cfg.get("btc_filter", False))
    btc_bullish = True
    if btc_filter:
        btc_df = klines.get("BTC/USDT") or klines.get("BTCUSDT")
        btc_ema = int(fib_cfg.get("btc_ema", 50))
        if btc_df is None or len(btc_df) < btc_ema:
            print(f"[fib] btc_filter 开启但无 BTC 数据(或不足 {btc_ema} 天)，退化为不过滤")
        else:
            bc = btc_df["close"].astype(float)
            ema_val = float(bc.ewm(span=btc_ema, adjust=False).mean().iloc[-1])
            btc_bullish = float(bc.iloc[-1]) > ema_val
            regime = "顺势(BTC>EMA)" if btc_bullish else "逆势(BTC<EMA)"
            print(f"[fib] BTC EMA({btc_ema}) 状态: {regime}")
```

- [ ] **Step 2: 在检测循环里跳过逆势多单**

在 `for symbol, df in klines.items():` 循环内，`if not setup.matched: continue` 之后加：

```python
        if btc_filter and not btc_bullish and setup.direction == "long":
            continue
```

- [ ] **Step 3: 冒烟（无 API 时验证不崩）**

由于需要 Binance 数据，本地无法完整跑。改为静态校验：
Run: `.venv/bin/python -c "import ast; ast.parse(open('main.py').read()); print('syntax OK')"`
Expected: `syntax OK`
并 Run: `.venv/bin/pytest tests/ -q -k "fib"` 确保无导入破坏。

- [ ] **Step 4: 提交**

```bash
git add main.py
git commit -m "feat(fib): 实时扫描加 BTC 顺势门跳过逆势多单"
```

---

## Task 4: config 默认开启 btc_filter

**Files:**
- Modify: `config.yaml`（`fib:` 段）

- [ ] **Step 1: 加配置项**

在 `config.yaml` 的 `fib:` 段（`min_score`/`top_n` 附近）加：
```yaml
  btc_filter: true               # BTC<EMA 时硬丢 fib 多单（空单不受影响）
  btc_ema: 50                    # BTC 顺势判定的 EMA 周期
```

- [ ] **Step 2: 校验 YAML**

Run: `.venv/bin/python -c "import yaml; c=yaml.safe_load(open('config.yaml')); print(c['fib']['btc_filter'], c['fib']['btc_ema'])"`
Expected: `True 50`

- [ ] **Step 3: 提交**

```bash
git add config.yaml
git commit -m "chore(fib): 默认开启 BTC 顺势门 (btc_filter)"
```

---

## Task 5: 全量优化 + 期望收益验证（服务器）

本地无 Binance 访问，须在生产服务器容器内执行。

- [ ] **Step 1: 同步新代码到 coin-worker**

把改动文件（fib_optimizer.py / backtest.py / main.py / config.yaml）`docker cp` 进 coin-worker（非破坏性，正在运行的 worker 进程不受影响），或经 deploy skill 同步。

- [ ] **Step 2: 跑期望收益优化（含 regime 过滤）**

```bash
docker exec coin-worker python3 main.py optimize run --mode fib --days 180
```
Expected: 打印训练/验证期望收益、最优参数，写 `fib_optimized.json`。回测此时已含 regime 过滤（btc_filter 默认开）。

- [ ] **Step 3: 期望收益 apples-to-apples 验证**

用与本次会话相同的对比脚本（top-N 期望收益，默认 vs 新参数，训练/验证/全量切分），确认：
- 新方案 top100/top200 的 3d 期望收益在验证集上 ≥ 默认（基准：默认 top100 +2.43%、top200 +1.09%）。
- winsorized 后仍成立（无单一离群单主导）。

- [ ] **Step 4: 决策门**

- 达标 → 保留 `fib_optimized.json`，提交该文件 + 部署。
- 未达标 → 删除 json 回退默认、记录结论、不上线。

```bash
# 达标时
git add scanner/optimize/models/fib_optimized.json
git commit -m "chore(fib): 上线期望收益优化的 fib 参数"
```

- [ ] **Step 5: 部署（达标且用户确认后）**

deploy skill 同步分支 + docker 重建 coin-worker，使定时扫描用上新评分 + regime 过滤。

---

## Self-Review

- **Spec coverage：** 期望收益目标(T1) + winsorize(T1) + regime 回测过滤(T2) + regime 实时过滤(T3) + config 默认(T4) + 验证部署(T5)，spec 各节均覆盖。
- **抗离群：** `_winsor_mean` cap=0.5（T1）。
- **降级：** regime 无 BTC 数据 → 回测/扫描均退化不过滤（T2/T3）。
- **检测器不变：** T2/T3 只动扫描/回测层，detect_fib_setup 未触碰。
- **类型一致：** `_WinRateResult` 增 `winsor_mean` 后所有解包点需同步——T1 Step3(d)(g) 已覆盖；实现者须检查既有调用（test 与 optimize 内）匹配新 4 元组。
- **占位符：** 无 TBD；每个代码步骤含完整代码。

**实现者注意**：T1 给 `_WinRateResult` 增字段会改变其元组结构，既有解包 `va.win_rate` 等用属性访问不受影响，但任何按位置解包处需检查（当前代码用属性访问，安全）。
