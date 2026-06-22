# Fib 评分系统重写设计

**日期：** 2026-06-22
**状态：** 设计已确认，待写实施计划

## 背景与问题

180 天 / 365 币 / 2070 次形态的 fib 回测暴露两个根本问题：

1. **策略整体负 alpha：** 3d 胜率 45.5% / 平均 −0.26%，7d 38.3% / −1.22%，30d 38.7% / −1.96%。全周期负收益。
2. **评分系统反向失效（核心病根）：** 96% 的信号（1914/1988）被打到 ≥0.6，`min_score=0.80` 过滤几乎不起作用；而且高分桶（≥0.6）3d 胜率 45%、收益 −0.29%，**反而比中分桶（0.4–0.6）的 58% / +0.65% 更差**。评分与收益负相关——分数根本没在区分好坏信号。

### 诊断：真正能区分收益的维度

| 维度 | 分组（3d 胜率 / 平均收益） |
|---|---|
| 信号类型 | 斐波回调空 53%/+1.06%（唯一正）；结构突破多 43%/−0.99%（最差）；斐波回调多 43%/−0.48%；结构突破空 46%/−0.18% |
| 形态 | pin 50%/+0.06% > engulfing 43%/+0.09% > mss 44%/−0.60%（样本最多 979，主要拖累） |
| 回调位 | 0.382≈0.618≈47% > 0.5 45% > 0.786 41%/−0.93%（最差） |

关键洞察：**当前评分公式里根本没有"形态种类""信号类型"这两个最能分好坏的维度**；而被当作黄金区给满分的 0.5–0.618 并不优于 0.382，真正该打压的是深回调 0.786。

### 过滤验证（训练/验证日期切分）

| 规则 | 3d 全样本 胜率/收益 | 3d 验证集胜率 | 样本量 |
|---|---|---|---|
| 原始（全部） | 45% / −0.26% | 50% | 1988 |
| 砍 0.786 + 砍结构突破多 | 48% / +0.28% | 57% | 1203 |
| pin/吞没 + 砍0.786 + 砍突破多 | 48% / +0.57% | 61% | 764 |

过滤后相对优势在训练/验证集都成立（稳健），但代价是信号量砍约 60%，且 7d 仍接近打平——edge 集中在 3d（正好匹配信号 `hold_days=3`）。

**已知风险：** 验证集（近 90 天）整体偏强（原始都有 50% vs 训练 41%），纯胜率目标可能部分拟合该友好 regime。守卫可压制但无法消除，故最终必须做事后全量回测验证。

## 目标

把 fib 评分从"拍脑袋固定权重"改成"数据重推的静态线性评分"，使评分恢复对 3d 收益的正向区分力，把高分桶 3d 胜率显著提到 45% 以上，并保持高分桶 > 中分桶。

## 架构

复用现有 `scanner/optimize/param_optimizer.py` 的训练/验证切分 + 过拟合惩罚范式，为 fib 专门实现。

```
回测(增强) → 完整因子分项落盘 → fib_optimizer(新, Optuna)
                                         ↓
                             fib_optimized.json(新, 持久化)
                                         ↓
                  fib_detector.detect_fib_setup(改: 加载参数评分, 缺失则回退默认)
```

### 模块职责

1. **增强回测** `scanner/backtest._run_fib_backtest`
   现在每个 hit 只存 `signal_type/pattern/fib_ratio`。重推权重需要每个 hit 的完整因子分项：`pa_strength`、`vol_score`、`structure_aligned`、`volume_ratio`、`direction`，连同 3d 收益标签一并落盘。**这是前提**——没有分项就无法重推权重。

2. **新建 fib 调参器** `scanner/optimize/fib_optimizer.py`
   Optuna 搜索最优参数，目标=验证集 3d 胜率，带守卫（见下）。

3. **持久化** `scanner/optimize/models/fib_optimized.json`
   与 accumulation 的 optimize report 同款，存最优参数 + 训练/验证指标。

4. **改评分** `scanner/fib_detector.detect_fib_setup`
   启动时加载 `fib_optimized.json`，缺失/损坏则回退代码默认（保证不破坏现有行为）。

## 新评分公式（线性，可解释）

```
score = (w_pa·pa_strength + w_fib·fib_sub + w_vol·vol_score + w_struct·struct_score)
        × pattern_mult[pattern]      # 新增：形态乘子（pin/engulfing/mss）
        × type_mult[signal_type]     # 新增：信号类型乘子（4 类）
```

- 前 4 项为原有因子，权重重新推导。
- 乘子设计为围绕 1.0 的缩放（范围 [0.7, 1.2]），由数据决定是否给 pin 加成、是否打压"结构突破多"，而非手写硬规则。
- `fib_sub` 的黄金区边界也参与优化（不再假定 0.5–0.618 是最优）。

## Optuna 搜索空间

| 参数 | 范围 | 现值 |
|---|---|---|
| w_pa / w_fib / w_vol / w_struct | 各 0.05–0.6（归一化） | 0.35 / 0.25 / 0.25 / 0.15 |
| golden_zone_lo | 0.35–0.55 | 0.5 |
| golden_zone_hi | 0.55–0.75 | 0.618 |
| volume_spike_ratio | 1.1–2.0 | 1.2 |
| pattern_mult（pin/engulfing/mss 各一） | 0.7–1.2 | 1.0 |
| type_mult（4 类各一） | 0.7–1.2 | 1.0 |
| min_score | 0.5–0.9 | 0.80 |

## 守卫（防过拟合 / 退化解）

1. 按 `detect_date` 中位数切训练/验证（沿用 `split_hits_by_median_date`）。
2. 目标 = 验证集 3d 胜率；通过 `min_score` 门槛的样本 < **30** 直接判 −1（防"只留极少高胜率信号"的退化解）。
3. 同胜率时比 3d 平均收益（次级排序）。
4. 训练/验证胜率差 > 0.15 时目标打 5 折（沿用现有过拟合惩罚）。
5. 乘子范围限死 [0.7, 1.2]，不允许任何一类清零——避免学成"只做一窄类"的脆弱解。

## CLI

```bash
python main.py optimize run --mode fib --days 180   # 回测→调参→落盘
python main.py optimize report --mode fib            # 查看最优参数 + 指标
```

现有 `optimize run/report` 仅支持 accumulation，新增 `--mode fib` 分支，复用展示逻辑。

## 数据流（一次完整运行）

1. 增强版 `_run_fib_backtest` 跑 180d，产出带完整分项的 hits（含 3d 收益标签）。
2. `fib_optimizer.optimize_fib_params(hits)` → Optuna 200 trials → `OptimizedFibParams`。
3. 写 `scanner/optimize/models/fib_optimized.json`。
4. `detect_fib_setup` 下次启动自动加载；缺文件用代码默认（降级）。

## 测试（TDD）

- `tests/test_fib_optimizer.py`
  - 退化解守卫：构造仅 3 个高胜率的 hits，断言不被选（样本 <30 判 −1）。
  - 单调性：喂"分高→收益高"的合成 hits，断言优化后高分桶胜率 ≥ 低分桶（修复反向问题）。
  - 乘子边界：搜出的乘子都落在 [0.7, 1.2]，无清零。
  - 过拟合惩罚：训练/验证胜率差大时目标被打折。
- `tests/test_fib_detector.py`（扩充）
  - 加载 `fib_optimized.json` 后评分使用新权重/乘子。
  - 文件缺失/损坏时回退默认且不抛异常。
- `tests/test_backtest.py`（扩充）
  - 断言 fib hit 落盘含 `pa_strength / vol_score / structure_aligned / direction`。

## 部署

本地全部跑通 + 全量回测验证"新参数 > 默认"后，用 `deploy` skill 同步服务器（git pull + docker 重建）。**新参数未跑赢默认则不上线**，保留回退。

## 验收标准

全量 180d 回测下，新评分的高分桶（≥min_score）3d 胜率显著高于当前 45%，且高分桶胜率 > 中分桶（评分恢复正向区分力）。
