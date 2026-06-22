# Fib 评分系统重写 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把 fib 评分从固定权重改为数据重推的静态线性评分（加形态/类型乘子 + 可调黄金区），使评分恢复对 3d 收益的正向区分力。

**Architecture:** 增强回测落盘完整因子分项 → 新建 fib Optuna 调参器离线重打分搜索最优参数 → 持久化到 JSON → `detect_fib_setup` 加载参数评分（缺失则回退代码默认，保证向后兼容）。

**Tech Stack:** Python 3.13, optuna, pandas, pytest。复用 `scanner/backtest.py` 滑窗与 `scanner/optimize/param_optimizer.py` 的训练/验证切分范式。

---

## File Structure

- **Create** `scanner/optimize/fib_optimizer.py` — `FibParams` dataclass、`rescore_hit`、`optimize_fib_params`、`save_fib_params`/`load_fib_params`。
- **Modify** `scanner/fib_detector.py` — 抽出纯函数 `volume_ratio_score`；评分公式加 `pattern_mult`/`type_mult`；`_DEFAULTS` 增 2 项；`detect_fib_setup` 加载 `fib_optimized.json`。
- **Modify** `scanner/backtest.py` — `_run_fib_backtest` 的 extras 增 `pa_strength`、`structure_aligned`。
- **Modify** `cli/__init__.py` — optimize 子解析器加 `--mode`。
- **Modify** `main.py` — `run_optimize_cli`/`run_optimize_report_cli` 加 `mode="fib"` 分支。
- **Test** `tests/test_fib_optimizer.py`（新）、`tests/test_fib_detector.py`（扩充）、`tests/test_backtest_fib.py`（扩充）。

---

## Task 1: 抽出纯函数 `volume_ratio_score`

把 `_volume_score`（依赖 DataFrame）拆成「纯映射函数 + 取数包装」，供 detector 与 optimizer 共用同一套量比打分逻辑。

**Files:**
- Modify: `scanner/fib_detector.py:37-56`
- Test: `tests/test_fib_detector.py`

- [ ] **Step 1: 写失败测试**

加到 `tests/test_fib_detector.py`：

```python
from scanner.fib_detector import volume_ratio_score

def test_volume_ratio_score_spike_capped_at_one():
    assert volume_ratio_score(3.0, spike_ratio=1.2) == 1.0

def test_volume_ratio_score_dryup_partial():
    s = volume_ratio_score(0.5, spike_ratio=1.2)
    assert 0.0 <= s < 0.5

def test_volume_ratio_score_zero_ratio():
    assert volume_ratio_score(0.0, spike_ratio=1.2) == 0.0
```

- [ ] **Step 2: 运行确认失败**

Run: `.venv/bin/pytest tests/test_fib_detector.py::test_volume_ratio_score_spike_capped_at_one -v`
Expected: FAIL with `ImportError: cannot import name 'volume_ratio_score'`

- [ ] **Step 3: 实现纯函数并让 `_volume_score` 调用它**

替换 `scanner/fib_detector.py` 中的 `_volume_score`（37-56 行）为：

```python
def volume_ratio_score(ratio: float, spike_ratio: float) -> float:
    """纯量比打分：放量(ratio>=spike_ratio)从 0.5 起升，达 1.5×spike_ratio 记 1.0；
    缩量(ratio<spike_ratio)给部分分(<0.5)。"""
    if spike_ratio <= 0:
        return 0.0
    if ratio >= spike_ratio:
        return min(1.0, 0.5 + 0.5 * (ratio - spike_ratio) / (spike_ratio * 0.5))
    return max(0.0, ratio / spike_ratio) * 0.5


def _volume_score(df: pd.DataFrame, period: int, spike_ratio: float) -> tuple[float, float]:
    """返回 (ratio, score)。ratio = 末根量 / 前 period 根均量。"""
    if period <= 0:
        return 0.0, 0.0
    vols = df["volume"].astype(float)
    if len(vols) < period + 1:
        return 0.0, 0.0
    last = float(vols.iloc[-1])
    avg = float(vols.iloc[-period - 1:-1].mean())
    if avg <= 0:
        return 0.0, 0.0
    ratio = last / avg
    return ratio, volume_ratio_score(ratio, spike_ratio)
```

- [ ] **Step 4: 运行确认通过（含原有量比测试不回归）**

Run: `.venv/bin/pytest tests/test_fib_detector.py -v -k volume`
Expected: PASS（新 3 个 + 原有 `test_volume_score_*` 全绿）

- [ ] **Step 5: 提交**

```bash
git add scanner/fib_detector.py tests/test_fib_detector.py
git commit -m "refactor(fib): 抽出纯函数 volume_ratio_score 供调参复用"
```

---

## Task 2: 评分公式加 `pattern_mult` / `type_mult`（默认 1.0，向后兼容）

在线性加权后乘上形态乘子与信号类型乘子；默认全 1.0 时分数与现状完全一致。

**Files:**
- Modify: `scanner/fib_detector.py:63-75`（`_DEFAULTS`）、`144-150` 与 `221-225`（两处 score 计算）
- Test: `tests/test_fib_detector.py`

- [ ] **Step 1: 写失败测试**

加到 `tests/test_fib_detector.py`：

```python
from scanner.fib_detector import apply_multipliers

def test_apply_multipliers_default_is_identity():
    assert apply_multipliers(0.8, "pin", "斐波回调多", {}, {}) == 0.8

def test_apply_multipliers_scales_by_pattern_and_type():
    got = apply_multipliers(1.0, "mss", "结构突破多",
                            pattern_mult={"mss": 0.7},
                            type_mult={"结构突破多": 0.8})
    assert abs(got - 0.56) < 1e-9

def test_apply_multipliers_unknown_key_is_one():
    assert apply_multipliers(0.5, "pin", "斐波回调多",
                             pattern_mult={"mss": 0.7}, type_mult={}) == 0.5
```

- [ ] **Step 2: 运行确认失败**

Run: `.venv/bin/pytest tests/test_fib_detector.py::test_apply_multipliers_default_is_identity -v`
Expected: FAIL with `ImportError: cannot import name 'apply_multipliers'`

- [ ] **Step 3: 实现 `apply_multipliers`，并在两处评分调用它**

在 `scanner/fib_detector.py` 的 `_fib_score` 之后加：

```python
def apply_multipliers(
    base: float,
    pattern: str,
    signal_type: str,
    pattern_mult: dict | None = None,
    type_mult: dict | None = None,
) -> float:
    """线性加权分 × 形态乘子 × 信号类型乘子；缺省键取 1.0。"""
    pm = (pattern_mult or {}).get(pattern, 1.0)
    tm = (type_mult or {}).get(signal_type, 1.0)
    return base * pm * tm
```

在 `_DEFAULTS`（63-75 行）的 `weights` 后加两键：

```python
    "pattern_mult": {},
    "type_mult": {},
```

回调场景（144-150 行）把 `score = round(...)` 改为先算 base 再乘：

```python
    base = (
        w["price_action"] * pa_strength
        + w["fib"] * fib_sub
        + w["volume"] * vol_score
        + w["structure"] * struct_score
    )
    score = round(
        apply_multipliers(base, pattern, signal_type,
                          _cfg_get(cfg, "pattern_mult"), _cfg_get(cfg, "type_mult")),
        4,
    )
```

注意：`signal_type` 在 144 行处尚未定义（原在 160/164 行才赋值）。把 `signal_type` 的判定上移到 base 计算之前——即在 144 行前加：

```python
    signal_type = "斐波回调多" if cand_dir == "long" else "斐波回调空"
```

并删除后面 160 行与 164 行里重复的 `signal_type = ...` 赋值。

突破场景 `_detect_breakout_retrace`（221-225 行）同理：把 `signal_type` 判定上移到 score 之前：

```python
    signal_type = "结构突破多" if cand_dir == "long" else "结构突破空"
    base = (
        w["price_action"] * pa_strength + w["fib"] * fib_sub
        + w["volume"] * vol_score + w["structure"] * struct_score
    )
    score = round(
        apply_multipliers(base, "mss", signal_type,
                          _cfg_get(cfg, "pattern_mult"), _cfg_get(cfg, "type_mult")),
        4,
    )
```

并删除 232 行与 234 行里重复的 `signal_type = ...` 赋值。

- [ ] **Step 4: 运行确认通过（全 fib detector 测试不回归）**

Run: `.venv/bin/pytest tests/test_fib_detector.py tests/test_fib.py -v`
Expected: PASS（默认乘子为空，原有分数测试不变）

- [ ] **Step 5: 提交**

```bash
git add scanner/fib_detector.py tests/test_fib_detector.py
git commit -m "feat(fib): 评分公式加形态/类型乘子（默认恒等，向后兼容）"
```

---

## Task 3: 回测落盘完整因子分项

`_run_fib_backtest` 当前 extras 只有 `signal_type/pattern/fib_ratio`。补 `pa_strength`、`structure_aligned`，供离线重打分。`fib_ratio`、`volume_ratio` 已分别在 extras / 顶层 BacktestHit 字段。

**Files:**
- Modify: `scanner/backtest.py:280-291`
- Test: `tests/test_backtest_fib.py`

- [ ] **Step 1: 写失败测试**

加到 `tests/test_backtest_fib.py`（沿用该文件已有的 klines 构造 helper；若无则用 `tests/test_fib.py` 的同款构造）：

```python
def test_fib_backtest_hit_records_full_components():
    from scanner.backtest import run_backtest, MODE_FIB
    klines = _make_fib_klines()  # 复用本文件已有的、能产生 fib 命中的构造器
    hits = run_backtest(klines, {"fib": {}}, mode=MODE_FIB)
    assert hits, "应至少有一个 fib 命中"
    ex = hits[0].extras
    assert "pa_strength" in ex
    assert "structure_aligned" in ex
    assert "pattern" in ex and "signal_type" in ex and "fib_ratio" in ex
    assert isinstance(ex["structure_aligned"], bool)
```

> 若 `tests/test_backtest_fib.py` 没有现成的命中构造器，先读该文件顶部，复用其既有 fixture/helper；不要新造一套 K 线。

- [ ] **Step 2: 运行确认失败**

Run: `.venv/bin/pytest tests/test_backtest_fib.py::test_fib_backtest_hit_records_full_components -v`
Expected: FAIL with `KeyError`/`assert "pa_strength" in ex`

- [ ] **Step 3: 在 `detect()` 内补字段**

`scanner/backtest.py` 的 `_run_fib_backtest.detect`（280-291 行）返回 extras 改为从 `setup` 取分项。`FibSetup` 已有 `structure_aligned`、`volume_ratio`；`pa_strength` 在 `setup.breakdown["components"]` 第一项的 `score`。改为：

```python
    def detect(slice_df: pd.DataFrame):
        setup = detect_fib_setup(slice_df, direction=direction, cfg=fib_cfg)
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
```

（`volume_ratio` 经 `_sliding_backtest` 的 `extras.pop("volume_ratio", 0.0)` 落到 BacktestHit.volume_ratio 顶层字段；保留在 extras 里 pop 不影响。为离线重打分稳妥，下一步 optimizer 同时兼容两处取值。）

- [ ] **Step 4: 运行确认通过**

Run: `.venv/bin/pytest tests/test_backtest_fib.py -v`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add scanner/backtest.py tests/test_backtest_fib.py
git commit -m "feat(fib): 回测落盘 pa_strength/structure_aligned 供调参重打分"
```

---

## Task 4: `fib_optimizer.py` — `FibParams` + `rescore_hit`

离线重打分核心：用候选参数对一个 hit 的存储分项重新算分（不重跑检测器）。

**Files:**
- Create: `scanner/optimize/fib_optimizer.py`
- Test: `tests/test_fib_optimizer.py`

- [ ] **Step 1: 写失败测试**

创建 `tests/test_fib_optimizer.py`：

```python
from scanner.optimize.fib_optimizer import FibParams, rescore_hit


def _feat(pattern="pin", signal_type="斐波回调多", fib_ratio=0.5,
          pa_strength=1.0, volume_ratio=1.5, structure_aligned=True):
    return {"pattern": pattern, "signal_type": signal_type, "fib_ratio": fib_ratio,
            "pa_strength": pa_strength, "volume_ratio": volume_ratio,
            "structure_aligned": structure_aligned}


def test_rescore_default_matches_linear_sum():
    p = FibParams(w_pa=0.35, w_fib=0.25, w_vol=0.25, w_struct=0.15,
                  golden_zone_lo=0.5, golden_zone_hi=0.618, volume_spike_ratio=1.2,
                  pattern_mult={}, type_mult={}, min_score=0.8)
    # pin/0.5 黄金区 → fib_sub=1.0; vol 1.5×spike → vol_score=1.0; struct=1.0; pa=1.0
    s = rescore_hit(_feat(), p)
    assert abs(s - 1.0) < 1e-9


def test_rescore_applies_multipliers():
    p = FibParams(w_pa=0.35, w_fib=0.25, w_vol=0.25, w_struct=0.15,
                  golden_zone_lo=0.5, golden_zone_hi=0.618, volume_spike_ratio=1.2,
                  pattern_mult={"mss": 0.7}, type_mult={"结构突破多": 0.8},
                  min_score=0.8)
    s = rescore_hit(_feat(pattern="mss", signal_type="结构突破多"), p)
    assert abs(s - 0.56) < 1e-9  # 1.0 × 0.7 × 0.8
```

- [ ] **Step 2: 运行确认失败**

Run: `.venv/bin/pytest tests/test_fib_optimizer.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'scanner.optimize.fib_optimizer'`

- [ ] **Step 3: 实现 dataclass 与 rescore**

创建 `scanner/optimize/fib_optimizer.py`：

```python
"""fib_optimizer.py — fib 评分参数的 Optuna 数据重推优化。

导出:
    FibParams           — 评分参数 dataclass
    rescore_hit         — 用候选参数对一个 hit 的存储分项离线重打分
    optimize_fib_params — 主入口：Optuna 搜索最优参数（验证集 3d 胜率）
    save_fib_params / load_fib_params — JSON 持久化
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field, asdict

from scanner.fib_detector import _fib_score, volume_ratio_score, apply_multipliers


@dataclass
class FibParams:
    w_pa: float
    w_fib: float
    w_vol: float
    w_struct: float
    golden_zone_lo: float
    golden_zone_hi: float
    volume_spike_ratio: float
    pattern_mult: dict
    type_mult: dict
    min_score: float
    train_win_rate: float = 0.0
    val_win_rate: float = 0.0
    val_mean_return: float = 0.0
    n_qualified: int = 0


def _feat_get(hit: dict, key: str, default=0.0):
    """从 hit dict 取字段：先 extras 再顶层。"""
    ex = hit.get("extras", {}) if isinstance(hit, dict) else {}
    if key in ex:
        return ex[key]
    return hit.get(key, default)


def rescore_hit(features: dict, p: FibParams) -> float:
    """用候选参数重算单个 hit 的分数。features 为 extras 风格 dict。"""
    fib_sub = _fib_score(float(features.get("fib_ratio", 0.0)),
                         (p.golden_zone_lo, p.golden_zone_hi))
    vol_score = volume_ratio_score(float(features.get("volume_ratio", 0.0)),
                                   p.volume_spike_ratio)
    struct_score = 1.0 if features.get("structure_aligned") else 0.5
    base = (p.w_pa * float(features.get("pa_strength", 0.0))
            + p.w_fib * fib_sub + p.w_vol * vol_score + p.w_struct * struct_score)
    return apply_multipliers(base, features.get("pattern", ""),
                             features.get("signal_type", ""),
                             p.pattern_mult, p.type_mult)
```

- [ ] **Step 4: 运行确认通过**

Run: `.venv/bin/pytest tests/test_fib_optimizer.py -v`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add scanner/optimize/fib_optimizer.py tests/test_fib_optimizer.py
git commit -m "feat(fib): FibParams + rescore_hit 离线重打分"
```

---

## Task 5: `optimize_fib_params` — Optuna 搜索 + 守卫

**Files:**
- Modify: `scanner/optimize/fib_optimizer.py`
- Test: `tests/test_fib_optimizer.py`

- [ ] **Step 1: 写失败测试**

加到 `tests/test_fib_optimizer.py`：

```python
from scanner.backtest import BacktestHit, MODE_FIB
from scanner.optimize.fib_optimizer import optimize_fib_params, _win_rate_for_params, FibParams


def _hit(date, ret3, pattern="pin", stype="斐波回调多", fib_ratio=0.5,
         pa=1.0, vol=1.5, struct=True):
    return BacktestHit(
        symbol="X/USDT", detect_date=date, window_days=0, drop_pct=0.0,
        volume_ratio=vol, score=0.9, returns={"3d": ret3}, mode=MODE_FIB,
        extras={"pattern": pattern, "signal_type": stype, "fib_ratio": fib_ratio,
                "pa_strength": pa, "structure_aligned": struct, "volume_ratio": vol},
    )


def test_optimize_returns_winrate_in_unit_range():
    # 一半早、一半晚日期；多数正收益
    hits = ([_hit(f"2026-01-{d:02d}", 0.05) for d in range(1, 21)]
            + [_hit(f"2026-03-{d:02d}", 0.04) for d in range(1, 21)])
    res = optimize_fib_params(hits, n_trials=20)
    assert isinstance(res, FibParams)
    assert 0.0 <= res.val_win_rate <= 1.0
    # 乘子被限制在 [0.7,1.2]
    for v in list(res.pattern_mult.values()) + list(res.type_mult.values()):
        assert 0.7 <= v <= 1.2


def test_degenerate_few_samples_penalized():
    # 仅 5 个样本：低于 min_samples=30，_win_rate_for_params 应判 -1
    hits = [_hit(f"2026-01-{d:02d}", 0.1) for d in range(1, 6)]
    p = FibParams(0.35, 0.25, 0.25, 0.15, 0.5, 0.618, 1.2, {}, {}, min_score=0.0)
    wr = _win_rate_for_params(hits, p, min_samples=30)
    assert wr == -1.0
```

- [ ] **Step 2: 运行确认失败**

Run: `.venv/bin/pytest tests/test_fib_optimizer.py::test_degenerate_few_samples_penalized -v`
Expected: FAIL with `ImportError: cannot import name '_win_rate_for_params'`

- [ ] **Step 3: 实现优化器与守卫**

追加到 `scanner/optimize/fib_optimizer.py`：

```python
import optuna

from scanner.backtest import BacktestHit, split_hits_by_median_date

_PATTERNS = ["pin", "engulfing", "mss"]
_TYPES = ["斐波回调多", "斐波回调空", "结构突破多", "结构突破空"]


def _hit_features(h: BacktestHit) -> dict:
    ex = dict(h.extras or {})
    ex.setdefault("volume_ratio", h.volume_ratio)
    return ex


def _win_rate_for_params(hits, p: FibParams, min_samples: int = 30) -> tuple[float, float] | float:
    """通过 min_score 门槛的 3d 胜率；样本 < min_samples 返回 -1.0。
    返回 (win_rate, mean_return)；不足样本时返回标量 -1.0。"""
    quals = []
    for h in hits:
        feats = _hit_features(h)
        if rescore_hit(feats, p) >= p.min_score and h.returns.get("3d") is not None:
            quals.append(h.returns["3d"])
    if len(quals) < min_samples:
        return -1.0
    wr = sum(1 for r in quals if r > 0) / len(quals)
    mr = sum(quals) / len(quals)
    return wr, mr


def optimize_fib_params(hits, n_trials: int = 200, overfit_penalty: float = 0.15,
                        min_samples: int = 30) -> FibParams:
    """Optuna 搜索：最大化验证集 3d 胜率，含退化解/过拟合守卫。"""
    optuna.logging.set_verbosity(optuna.logging.WARNING)
    train, val = split_hits_by_median_date(hits)

    def _params(trial) -> FibParams:
        return FibParams(
            w_pa=trial.suggest_float("w_pa", 0.05, 0.6),
            w_fib=trial.suggest_float("w_fib", 0.05, 0.6),
            w_vol=trial.suggest_float("w_vol", 0.05, 0.6),
            w_struct=trial.suggest_float("w_struct", 0.05, 0.6),
            golden_zone_lo=trial.suggest_float("gz_lo", 0.35, 0.55),
            golden_zone_hi=trial.suggest_float("gz_hi", 0.55, 0.75),
            volume_spike_ratio=trial.suggest_float("vspike", 1.1, 2.0),
            pattern_mult={pp: trial.suggest_float(f"pm_{pp}", 0.7, 1.2) for pp in _PATTERNS},
            type_mult={tt: trial.suggest_float(f"tm_{i}", 0.7, 1.2) for i, tt in enumerate(_TYPES)},
            min_score=trial.suggest_float("min_score", 0.5, 0.9),
        )

    def _objective(trial) -> float:
        p = _params(trial)
        val_res = _win_rate_for_params(val or train, p, min_samples)
        if val_res == -1.0:
            return -1.0
        val_wr, _ = val_res
        tr_res = _win_rate_for_params(train, p, min_samples)
        if tr_res != -1.0:
            tr_wr, _ = tr_res
            if tr_wr - val_wr > overfit_penalty:
                val_wr *= 0.5
        return val_wr

    study = optuna.create_study(direction="maximize")
    study.optimize(_objective, n_trials=n_trials)
    best = study.best_params

    p = FibParams(
        w_pa=best["w_pa"], w_fib=best["w_fib"], w_vol=best["w_vol"], w_struct=best["w_struct"],
        golden_zone_lo=best["gz_lo"], golden_zone_hi=best["gz_hi"],
        volume_spike_ratio=best["vspike"],
        pattern_mult={pp: best[f"pm_{pp}"] for pp in _PATTERNS},
        type_mult={tt: best[f"tm_{i}"] for i, tt in enumerate(_TYPES)},
        min_score=best["min_score"],
    )
    tr = _win_rate_for_params(train, p, min_samples)
    va = _win_rate_for_params(val or train, p, min_samples)
    p.train_win_rate = tr[0] if tr != -1.0 else 0.0
    if va != -1.0:
        p.val_win_rate, p.val_mean_return = va
        p.n_qualified = sum(
            1 for h in (val or train)
            if rescore_hit(_hit_features(h), p) >= p.min_score and h.returns.get("3d") is not None
        )
    return p
```

> 次级排序（同胜率比平均收益）：Optuna 单目标无法直接表达。实现里目标返回 `val_wr`，平均收益已记录在 `FibParams.val_mean_return` 供人工核对；若两组参数胜率相同，Optuna 取先达到者，可接受（YAGNI，不引入加权混合目标以免污染纯胜率口径）。

- [ ] **Step 4: 运行确认通过**

Run: `.venv/bin/pytest tests/test_fib_optimizer.py -v`
Expected: PASS（4 个测试全绿）

- [ ] **Step 5: 提交**

```bash
git add scanner/optimize/fib_optimizer.py tests/test_fib_optimizer.py
git commit -m "feat(fib): optimize_fib_params Optuna 搜索 + 退化/过拟合守卫"
```

---

## Task 6: 参数持久化 `save_fib_params` / `load_fib_params`

**Files:**
- Modify: `scanner/optimize/fib_optimizer.py`
- Test: `tests/test_fib_optimizer.py`

- [ ] **Step 1: 写失败测试**

加到 `tests/test_fib_optimizer.py`：

```python
def test_save_load_roundtrip(tmp_path):
    from scanner.optimize.fib_optimizer import save_fib_params, load_fib_params, FibParams
    p = FibParams(0.35, 0.25, 0.25, 0.15, 0.5, 0.618, 1.2,
                  {"pin": 1.1}, {"斐波回调多": 0.9}, 0.8)
    path = tmp_path / "fib_optimized.json"
    save_fib_params(p, str(path))
    got = load_fib_params(str(path))
    assert got.pattern_mult["pin"] == 1.1
    assert got.min_score == 0.8


def test_load_missing_returns_none(tmp_path):
    from scanner.optimize.fib_optimizer import load_fib_params
    assert load_fib_params(str(tmp_path / "nope.json")) is None


def test_load_corrupt_returns_none(tmp_path):
    from scanner.optimize.fib_optimizer import load_fib_params
    bad = tmp_path / "bad.json"
    bad.write_text("{not json")
    assert load_fib_params(str(bad)) is None
```

- [ ] **Step 2: 运行确认失败**

Run: `.venv/bin/pytest tests/test_fib_optimizer.py::test_save_load_roundtrip -v`
Expected: FAIL with `ImportError: cannot import name 'save_fib_params'`

- [ ] **Step 3: 实现持久化**

追加到 `scanner/optimize/fib_optimizer.py`：

```python
_DEFAULT_FIB_PARAMS_PATH = "scanner/optimize/models/fib_optimized.json"


def save_fib_params(p: FibParams, path: str = _DEFAULT_FIB_PARAMS_PATH) -> str:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(asdict(p), f, ensure_ascii=False, indent=2)
    return path


def load_fib_params(path: str = _DEFAULT_FIB_PARAMS_PATH) -> FibParams | None:
    """读取失败/不存在/损坏一律返回 None（调用方回退默认）。"""
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return FibParams(**d)
    except (FileNotFoundError, json.JSONDecodeError, TypeError):
        return None
```

- [ ] **Step 4: 运行确认通过**

Run: `.venv/bin/pytest tests/test_fib_optimizer.py -v -k "save or load"`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add scanner/optimize/fib_optimizer.py tests/test_fib_optimizer.py
git commit -m "feat(fib): fib_optimized.json 持久化（缺失/损坏回退 None）"
```

---

## Task 7: `detect_fib_setup` 加载优化参数

启动时加载 `fib_optimized.json`，把其权重/乘子/黄金区/量比阈值作为 cfg 的底层默认；显式传入的 cfg 仍优先。缺文件 → 行为与现状一致。

**Files:**
- Modify: `scanner/fib_detector.py:82-91`（`detect_fib_setup` 开头）
- Test: `tests/test_fib_detector.py`

- [ ] **Step 1: 写失败测试**

加到 `tests/test_fib_detector.py`：

```python
def test_detect_uses_loaded_params(monkeypatch):
    import scanner.fib_detector as fd
    from scanner.optimize.fib_optimizer import FibParams
    captured = {}
    real_get = fd._cfg_get
    def spy(cfg, key):
        v = real_get(cfg, key)
        if key == "pattern_mult":
            captured["pm"] = v
        return v
    monkeypatch.setattr(fd, "_cfg_get", spy)
    monkeypatch.setattr(fd, "_load_optimized_cfg",
                        lambda: {"pattern_mult": {"mss": 0.7}})
    import pandas as pd
    df = pd.DataFrame({"open": [1]*50, "high": [1]*50,
                       "low": [1]*50, "close": [1]*50, "volume": [1]*50})
    fd.detect_fib_setup(df)  # 无命中也无所谓，只验证 cfg 合并
    assert captured.get("pm") == {"mss": 0.7}


def test_load_optimized_cfg_missing_is_empty(monkeypatch):
    import scanner.fib_detector as fd
    monkeypatch.setattr("scanner.optimize.fib_optimizer.load_fib_params",
                        lambda *a, **k: None)
    assert fd._load_optimized_cfg() == {}
```

- [ ] **Step 2: 运行确认失败**

Run: `.venv/bin/pytest tests/test_fib_detector.py::test_load_optimized_cfg_missing_is_empty -v`
Expected: FAIL with `AttributeError: module 'scanner.fib_detector' has no attribute '_load_optimized_cfg'`

- [ ] **Step 3: 实现加载与合并**

在 `scanner/fib_detector.py` 的 `_cfg_get` 之后加：

```python
def _load_optimized_cfg() -> dict:
    """读取 fib_optimized.json，转成 cfg 片段；无则空 dict。"""
    from scanner.optimize.fib_optimizer import load_fib_params
    p = load_fib_params()
    if p is None:
        return {}
    return {
        "weights": {"price_action": p.w_pa, "fib": p.w_fib,
                    "volume": p.w_vol, "structure": p.w_struct},
        "golden_zone": [p.golden_zone_lo, p.golden_zone_hi],
        "volume_spike_ratio": p.volume_spike_ratio,
        "pattern_mult": p.pattern_mult,
        "type_mult": p.type_mult,
        "min_score": p.min_score,
    }
```

`detect_fib_setup`（91 行 `cfg = cfg or {}`）改为以优化参数为底层、显式 cfg 覆盖：

```python
    cfg = {**_load_optimized_cfg(), **(cfg or {})}
```

- [ ] **Step 4: 运行确认通过（全 fib 测试不回归）**

Run: `.venv/bin/pytest tests/test_fib_detector.py tests/test_fib.py tests/test_backtest_fib.py -v`
Expected: PASS

- [ ] **Step 5: 提交**

```bash
git add scanner/fib_detector.py tests/test_fib_detector.py
git commit -m "feat(fib): detect_fib_setup 加载 fib_optimized.json（缺失回退默认）"
```

---

## Task 8: CLI 接 `optimize --mode fib`

**Files:**
- Modify: `cli/__init__.py:72`（加 `--mode`）、`cli/__init__.py:204-207`（路由）
- Modify: `main.py:1237`（`run_optimize_cli` 加 `mode`）、`main.py:1345`（report 加 `mode`）
- Test: 手动冒烟（无单测，纯接线）

- [ ] **Step 1: 加 `--mode` 参数**

`cli/__init__.py` 第 72 行后加：

```python
    p_opt.add_argument("--mode", default="accumulation",
                       choices=["accumulation", "fib"], help="优化哪个模式 (默认: accumulation)")
```

- [ ] **Step 2: 路由传 mode**

`cli/__init__.py` 204-207 行改为：

```python
        if args.action == "report":
            run_optimize_report_cli(mode=args.mode)
        else:
            run_optimize_cli(config, signal_config, days=args.days,
                             symbols_override=args.symbols, mode=args.mode)
```

- [ ] **Step 3: `run_optimize_cli` 加 fib 分支**

`main.py` 的 `run_optimize_cli`（1237 行）签名加 `mode: str = "accumulation"`。在拉取 K 线后，按 mode 分叉：

```python
    if mode == "fib":
        from scanner.backtest import run_backtest, MODE_FIB, compute_stats, format_stats
        from scanner.optimize.fib_optimizer import optimize_fib_params, save_fib_params
        hits = run_backtest(klines, config, mode=MODE_FIB)
        print(f"[optimize] fib 总命中 {len(hits)} 次形态")
        if not hits:
            print("[optimize] 无 fib 命中，退出。")
            return
        print(f"\n[optimize] fib 基准回测:\n{format_stats(compute_stats(hits))}")
        print("\n[optimize] 开始 fib Optuna 搜索（n_trials=200）...")
        p = optimize_fib_params(hits, n_trials=200)
        path = save_fib_params(p)
        print("\n[optimize] ===== fib 最优参数 =====")
        print(f"  权重 pa/fib/vol/struct = {p.w_pa:.3f}/{p.w_fib:.3f}/{p.w_vol:.3f}/{p.w_struct:.3f}")
        print(f"  黄金区 = [{p.golden_zone_lo:.3f}, {p.golden_zone_hi:.3f}]  量比阈值 = {p.volume_spike_ratio:.2f}")
        print(f"  形态乘子 = {p.pattern_mult}")
        print(f"  类型乘子 = {p.type_mult}")
        print(f"  min_score = {p.min_score:.3f}")
        print(f"  训练胜率 = {p.train_win_rate:.1%}  验证胜率 = {p.val_win_rate:.1%}"
              f"  验证平均收益 = {p.val_mean_return:+.2%}  合格样本 = {p.n_qualified}")
        print(f"\n[optimize] 已写入 {path}")
        return
    # ── 以下为原 accumulation 流程 ──
```

把原函数体（accumulation 的回测+optimize_params+写 config.yaml）保留在该 `return` 之后不变。

- [ ] **Step 4: `run_optimize_report_cli` 加 mode**

`main.py:1345` 签名改为 `def run_optimize_report_cli(mode: str = "accumulation") -> None:`，开头加：

```python
    if mode == "fib":
        from scanner.optimize.fib_optimizer import load_fib_params
        p = load_fib_params()
        if p is None:
            print("[optimize] 尚未运行过 optimize run --mode fib，无 fib_optimized.json。")
            return
        print("===== fib 最优参数 =====")
        print(f"  权重 pa/fib/vol/struct = {p.w_pa:.3f}/{p.w_fib:.3f}/{p.w_vol:.3f}/{p.w_struct:.3f}")
        print(f"  黄金区 = [{p.golden_zone_lo:.3f}, {p.golden_zone_hi:.3f}]")
        print(f"  量比阈值 = {p.volume_spike_ratio:.2f}  min_score = {p.min_score:.3f}")
        print(f"  形态乘子 = {p.pattern_mult}")
        print(f"  类型乘子 = {p.type_mult}")
        print(f"  验证胜率 = {p.val_win_rate:.1%}  验证平均收益 = {p.val_mean_return:+.2%}")
        return
    # ── 以下为原 accumulation report ──
```

- [ ] **Step 5: 冒烟 + 提交**

Run（无 API 也能跑通参数解析；命中为 0 时优雅退出）：
```bash
.venv/bin/python main.py optimize report --mode fib
```
Expected: 打印「尚未运行过 optimize run --mode fib」。

```bash
git add cli/__init__.py main.py
git commit -m "feat(fib): CLI optimize --mode fib 接线"
```

---

## Task 9: 全量优化 + 事后回测验证（关键验收，在服务器跑）

本地无 Binance 访问，须在生产服务器容器内执行（市场数据可达）。

- [ ] **Step 1: 同步分支到服务器并重建**

用 `deploy` skill 或手动：把 `feat/fib-scoring-rewrite` 推送/拉到服务器，`docker compose` 重建 `coin-worker`。

- [ ] **Step 2: 跑全量 fib 优化**

```bash
docker exec coin-worker python3 main.py optimize run --mode fib --days 180
```
Expected: 打印基准回测、最优参数、训练/验证胜率，写出 `scanner/optimize/models/fib_optimized.json`。

- [ ] **Step 3: 事后验证——带新参数重跑回测，对比基线**

```bash
docker exec coin-worker python3 main.py backtest --mode fib --days 180
```
对比验收标准：**高分桶（≥min_score）3d 胜率显著高于基线 45%，且高分桶胜率 > 中分桶**。

- [ ] **Step 4: 决策门**

- 达标 → 保留 `fib_optimized.json`，提交该文件，进入上线。
- 未达标 → **删除 `fib_optimized.json`**（detector 自动回退默认），记录结论，不上线。本次代码能力仍保留（可调更大 n_trials/换目标重试）。

```bash
# 达标时
git add scanner/optimize/models/fib_optimized.json
git commit -m "chore(fib): 上线数据重推的 fib 评分参数"
```

- [ ] **Step 5: 上线**

确认 `coin-worker` 定时扫描已加载新参数（08:03 晨报 / 03:29 扫描下次生效）。观察后续 `signal_outcomes` 与实盘对照。

---

## Self-Review

- **Spec coverage：** 增强回测(T3)、fib 调参器(T4/T5)、持久化(T6)、改评分(T2/T7)、CLI(T8)、全量验证+部署(T9)——spec 各节均有对应任务。新评分公式的形态/类型乘子(T2)、5 道守卫(T5：min_samples、过拟合惩罚、乘子边界由 suggest_float 范围保证、训练/验证切分)、降级回退(T6/T7)均覆盖。
- **次级排序守卫：** spec 写「同胜率比平均收益」，Optuna 单目标下以记录 `val_mean_return` 供人工核对替代（T5 备注已说明取舍），不构成功能缺口。
- **类型一致性：** `FibParams` 字段在 T4 定义，T5/T6/T7/T8 引用一致；`rescore_hit`、`_win_rate_for_params`、`save_fib_params`/`load_fib_params`、`_load_optimized_cfg`、`volume_ratio_score`、`apply_multipliers` 命名前后一致。
- **占位符：** 无 TBD/TODO；每个代码步骤含完整代码。
