# Fib 利润优化设计（期望收益目标 + BTC regime 过滤）

**日期：** 2026-06-22
**状态：** 设计待确认
**前序：** [2026-06-22-fib-scoring-rewrite-design.md](./2026-06-22-fib-scoring-rewrite-design.md)（已实现，分支 feat/fib-scoring-rewrite）

## 背景与目标转向

"评分重写"完成后，把 fib top 信号 3d 胜率从 ~45% 提到 ~53-55%（样本外成立）。但用户的真实诉求是**更赚钱**，胜率只是代名词。关键发现：

| top100（全量, 3d） | 胜率 | 平均收益（期望） |
|---|---|---|
| 默认参数 | 45% | **+2.43%** |
| 胜率优化参数 | 55% | **+1.70%** |

**胜率优化反而降低了期望收益**——它为提胜率牺牲了少数暴利单。因此面向"赚钱"目标，胜率优化的参数不应上线，应改用**期望收益**重新优化。

另一独立验证（180d / 365 币 fib 回测）：BTC 大盘 regime 显著影响多单。

| 类别 | 样本 | 3d 胜率 | 平均收益 |
|---|---|---|---|
| 全部多单 | 1156 | 43.2% | −0.70% |
| 多单 @ BTC>EMA50（顺势） | 562 | 50.0% | −0.13% |
| 多单 @ BTC<EMA50（逆势） | 594 | 36.7% | −1.24% |
| 全部空单 | 832 | 48.7% | +0.36% |
| 空单 @ BTC<EMA50 | 489 | 49.9% | +0.31% |

逆势多单是纯拖累；顺势过滤显著改善多单期望。空单几乎不受 regime 影响。

## 目标

面向"赚钱"重新优化 fib：（1）评分优化目标从胜率改为期望收益（抗离群）；（2）加 BTC 顺势门硬丢逆势多单。验收以 top-N 队列的样本外期望收益为准。

## 改动 1：优化器目标改为期望收益（抗离群）

`scanner/optimize/fib_optimizer.py`：

- `_objective` 从"最大化训练集 3d 胜率"改为"**最大化训练集 winsorized 3d 平均收益**"。
- **Winsorize**：单笔 3d 收益截断到 [−0.5, +0.5]（±50%）再求均值，避免优化器追逐少数幸运暴利单、参数样本外崩。
- `_WinRateResult` 增加/复用 `mean_return`；新增 `winsor_mean` 字段（或在 `_win_rate_for_params` 内计算 winsorized 均值并返回）。目标取 `winsor_mean`。
- 保留全部既有守卫：训练/验证按中位日期切分、验证集仅作无偏检验、训练期望−验证期望 > 阈值时过拟合惩罚（阈值改为按期望收益度量，如绝对差 > 0.01 即 1%）、合格样本 < min_samples(30) 判退化。
- 持久化 `FibParams` 增记 `train_mean_return` / `val_mean_return`（胜率字段保留供参考）。
- 常量 `_WINSOR_CAP = 0.5`。

## 改动 2：BTC regime 过滤（硬丢逆势多单）

复用现有 `btc_filter` 基建（`scanner/backtest._build_btc_bullish_map` + accumulation/divergence 扫描路径的 BTC EMA 模式）。

- **配置**（`config.yaml` 的 `fib:` 段）：`btc_filter: true`（默认开）、`btc_ema: 50`。
- **规则**：信号当日 BTC close ≤ EMA(btc_ema) 时，**硬丢所有 fib 多单信号**（signal_type 以"多"结尾 / direction == long）。空单不受影响。
- **回测** `_run_fib_backtest`：读 `fib.btc_filter`/`fib.btc_ema`；若开启，用 `_build_btc_bullish_map(klines, ema)` 得 `{date: bullish}`，在 hits 生成后**事后过滤**掉逆势日的多单 hit。BTC 数据缺失/不足 EMA 周期 → 退化为不过滤并打印提示。
- **实时扫描** `main.py run_fib`：镜像 accumulation——拉 `BTC/USDT` 日线、算 EMA、判断今日 `btc_bullish`；扫描循环中若 `not btc_bullish` 且候选为多单则跳过。打印 regime 状态与被拦截多单数。降级同上。
- **`detect_fib_setup` 不改**：保持检测器纯净、regime 无关、可独立测试。顺势门只加在有 BTC 数据 + 日期的扫描/回测层。

## 数据流

```
config.yaml fib.btc_filter/btc_ema + 期望收益目标
        │
        ├─ optimize run --mode fib：回测(含regime过滤)生成hits → optimize_fib_params(目标=winsor期望) → fib_optimized.json
        ├─ 实时扫描 run_fib：BTC EMA 顺势判定 → 逆势丢多单 → detect_fib_setup(加载优化参数) → 下单
        └─ 回测 _run_fib_backtest：regime 事后过滤多单 → 用于优化与验证
```

## 测试（TDD）

- `tests/test_fib_optimizer.py`
  - winsorize：构造含 +300% 离群单的 hits，断言目标使用截断后均值（离群被截到 +50%）。
  - 期望收益目标：喂"高收益组 vs 低收益组"合成 hits，断言优化后高期望组被选中（min_score 把低期望挡在外）。
  - 过拟合惩罚：训练期望≫验证期望时目标被打折。
- `tests/test_backtest_fib.py`
  - regime 过滤：构造 BTC 逆势日的多单 hit + 顺势日多单 + 空单；开启 btc_filter 后断言逆势多单被丢、顺势多单与空单保留。
  - BTC 数据缺失 → 不过滤（退化），不抛异常。
- `tests/test_fib_detector.py`：确认 detect_fib_setup 未引入 regime 依赖（回归）。

## CLI / 部署

- `optimize run --mode fib` 自动用新目标（无需新参数）。
- 全量回测验证：新方案 top-N（100/200）期望收益样本外显著高于默认（基准：默认 top100 +2.43%、top200 +1.09%）。
- 达标 → 提交 `fib_optimized.json` + config 改动，部署（git pull + docker 重建）。未达标 → 删除 json 回退默认、不上线。

## 验收标准

全量 180d 回测，新方案（期望目标参数 + regime 过滤）的 top-100 与 top-200 队列 3d 期望收益，在验证集（样本外）上高于默认参数同口径队列；且无单一离群单主导（winsorized 后仍成立）。

## 已知局限

回测"收益"是**固定 3d 价格收益，非真实 TP/SL 成交 P&L**。本设计用此作期望的合理代理。要拿真实成交盈亏需"TP/SL 感知回测"——更大工程，列为后续，不在本次范围。
