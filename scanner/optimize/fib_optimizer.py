"""fib_optimizer.py — fib 评分参数的 Optuna 数据重推优化。

导出:
    FibParams           — 评分参数 dataclass
    rescore_hit         — 用候选参数对一个 hit 的存储分项离线重打分
    optimize_fib_params — 主入口：Optuna 搜索最优参数（训练集 winsorized 期望收益）
    save_fib_params / load_fib_params — JSON 持久化
"""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from typing import NamedTuple

import optuna

from scanner.backtest import BacktestHit, split_hits_by_median_date
from scanner.fib_detector import _fib_score, volume_ratio_score, apply_multipliers


class _WinRateResult(NamedTuple):
    win_rate: float
    mean_return: float
    winsor_mean: float
    n_qualified: int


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
    train_mean_return: float = 0.0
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
    # 注意：_feat_get 处理原始 hit dict（extras + 顶层两层）；
    # rescore_hit 接收的是已展平的 feature dict，故直接用 .get。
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


# ─── Optuna optimizer ────────────────────────────────────────────────────────

_PATTERNS = ["pin", "engulfing", "mss"]
_TYPES = ["斐波回调多", "斐波回调空", "结构突破多", "结构突破空"]
_WINSOR_CAP = 0.5


def _winsor_mean(returns: list[float], cap: float = _WINSOR_CAP) -> float:
    """收益截断到 [-cap, +cap] 后求均值（抗离群的期望收益）。"""
    if not returns:
        return 0.0
    clipped = [max(-cap, min(cap, r)) for r in returns]
    return sum(clipped) / len(clipped)


def _hit_features(h: BacktestHit) -> dict:
    """将 BacktestHit 的 extras 展平为 feature dict，并用顶层字段补全 volume_ratio。"""
    ex = dict(h.extras or {})
    ex.setdefault("volume_ratio", h.volume_ratio)
    return ex


def _win_rate_for_params(
    hits: list[BacktestHit],
    p: FibParams,
    min_samples: int = 30,
) -> _WinRateResult | None:
    """通过 min_score 门槛的 3d 胜率结果；合格样本 < min_samples 返回 None。"""
    quals: list[float] = []
    for h in hits:
        feats = _hit_features(h)
        if rescore_hit(feats, p) >= p.min_score and h.returns.get("3d") is not None:
            quals.append(h.returns["3d"])
    if len(quals) < min_samples:
        return None
    wr = sum(1 for r in quals if r > 0) / len(quals)
    mr = sum(quals) / len(quals)
    wm = _winsor_mean(quals)
    return _WinRateResult(wr, mr, wm, len(quals))


def optimize_fib_params(
    hits: list[BacktestHit],
    n_trials: int = 200,
    overfit_penalty: float = 0.01,
    min_samples: int = 30,
) -> FibParams:
    """Optuna 贝叶斯搜索最优 FibParams，最大化训练集 winsorized 3d 期望收益。

    将 hits 按中位日期分前后两半；前半段用于优化，后半段作无偏验证。
    退化解（通过门槛样本 < min_samples）目标判 -1.0；
    训练集期望 − 验证集期望 > overfit_penalty 时将目标减半（过拟合惩罚）。
    """
    optuna.logging.set_verbosity(optuna.logging.WARNING)
    train, val = split_hits_by_median_date(hits)

    def _params(trial: optuna.Trial) -> FibParams:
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

    def _objective(trial: optuna.Trial) -> float:
        # 面向赚钱：最大化训练集 winsorized 期望收益；验证集仅作无偏检验。
        p = _params(trial)
        tr_res = _win_rate_for_params(train, p, min_samples)
        if tr_res is None:
            return -1.0
        objective = tr_res.winsor_mean
        if val:
            val_res = _win_rate_for_params(val, p, min_samples)
            if val_res is not None and tr_res.winsor_mean - val_res.winsor_mean > overfit_penalty:
                objective *= 0.5
        return objective

    study = optuna.create_study(direction="maximize")
    study.optimize(_objective, n_trials=n_trials)
    best = study.best_params

    p = FibParams(
        w_pa=best["w_pa"],
        w_fib=best["w_fib"],
        w_vol=best["w_vol"],
        w_struct=best["w_struct"],
        golden_zone_lo=best["gz_lo"],
        golden_zone_hi=best["gz_hi"],
        volume_spike_ratio=best["vspike"],
        pattern_mult={pp: best[f"pm_{pp}"] for pp in _PATTERNS},
        type_mult={tt: best[f"tm_{i}"] for i, tt in enumerate(_TYPES)},
        min_score=best["min_score"],
    )

    # 回填 metadata 字段（FibParams 为 mutable dataclass，允许事后赋值）
    tr = _win_rate_for_params(train, p, min_samples)
    va = _win_rate_for_params(val or train, p, min_samples)
    p.train_win_rate = tr.win_rate if tr is not None else 0.0
    p.train_mean_return = tr.winsor_mean if tr is not None else 0.0
    if va is not None:
        p.val_win_rate = va.win_rate
        p.val_mean_return = va.winsor_mean
        p.n_qualified = va.n_qualified
    return p


# ─── JSON persistence ─────────────────────────────────────────────────────────

_DEFAULT_FIB_PARAMS_PATH = "scanner/optimize/models/fib_optimized.json"


def save_fib_params(p: FibParams, path: str = _DEFAULT_FIB_PARAMS_PATH) -> str:
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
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
