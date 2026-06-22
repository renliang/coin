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
from dataclasses import dataclass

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
