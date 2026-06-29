# 设计文档索引

`superpowers/specs/`（设计 spec）与 `superpowers/plans/`（实现计划）成对存放，按日期命名。
本索引按**当前代码状态**分组，方便快速定位有效文档。已过时的移到 `superpowers/archive/`。

## 扫描模式（当前有效：divergence / fib / rebound）

| 模式 | spec / plan | 说明 |
|---|---|---|
| divergence | `2026-03-29-macd-divergence` | MACD 背离 |
| divergence | `2026-04-10-scoring-optimization` | 背离评分调优（强度/时间分权重） |
| divergence | `2026-04-11-divergence-auto-trading` | 背离自动交易 |
| fib | `2026-06-21-fib-mode` | 斐波价格行为模式（首版） |
| fib | `2026-06-22-fib-scoring-rewrite` | fib 评分重写 |
| fib | `2026-06-22-fib-profit-optimization` | fib 期望收益优化 + BTC regime |
| fib | `2026-06-29-fib-4h-multi-tf-ema-gate` | **最新**：4h 主周期 + 多周期 EMA 方向门 |
| rebound | `2026-06-29-rebound-4h-bottoming` | **最新**：4h 序贯筑底反弹（Wyckoff） |

> fib 的 4 份文档是同一策略的演进史，最新口径以 `fib-4h-multi-tf-ema-gate` 为准。

## 通用引擎与信号

| 主题 | spec / plan |
|---|---|
| 回测引擎 | `2026-03-29-backtest-engine` |
| 信号过滤 + 交易建议 | `2026-03-29-signal-filter` |
| 信号确认层（多指标共振） | `2026-04-09-signal-confirmation-layer` |
| 信号成功率追踪 | `2026-04-12-signal-success-tracking` |
| 杠杆与风控 | `2026-04-12-leverage-risk-control` |
| 止损上限 | `2026-04-13-stop-loss-cap` |
| 支撑/阻力位入场（levels） | `2026-04-14-support-resistance-entry` |
| 新币上市范围 | `2026-03-30-new-coin-listing-scope` |
| 手动下单命令 | `2026-06-11-manual-order-command` |

## 待定：Web / API / 舆情 / 组合（这些模块正被改动，文档状态未定）

> 这几份对应 `api/`、`web/`、`sentiment/`、`portfolio/` 模块。这些目录当前在变动中，
> 是否保留这些文档需你确认。

| 主题 | spec / plan |
|---|---|
| API 重构 | `2026-04-16-api-refactor` |
| Web UI 扩展 | `2026-04-16-web-ui-extension` |
| 舆情 + 组合管理 | `2026-04-16-sentiment-portfolio` |
| 历史记录 UI 改进 | `2026-04-13-history-ui-improvement` |
| 历史记录 UI 重设计 | `2026-04-13-history-ui-redesign`（覆盖 improvement） |

## 已归档（对应代码已删除，见 `superpowers/archive/`）

| 文档 | 移除原因 |
|---|---|
| `2026-03-29-coin-scanner` | accumulation 底部蓄力模式已下线删除 |
| `2026-04-14-self-learning-optimizer` | accumulation 的 Optuna 自学习优化器（`param_optimizer.py`）已删 |
| `2026-04-10-breakout-mode` | `--mode breakout` 从未保留为正式扫描模式 |
