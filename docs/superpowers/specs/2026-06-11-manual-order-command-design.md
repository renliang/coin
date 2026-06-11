# 手动一键限价下单 `order` — 设计文档

**日期**: 2026-06-11
**状态**: 设计已确认,待实现

## 背景与目标

在对话中给出交易点位(入场/止损/止盈)后,用户希望用一条命令直接在币安永续挂单,
省去手动到交易所敲价格的环节。本功能把"口算点位"转成一笔**限价委托 + TPSL** 的真实订单。

## 关键决策(已与用户确认)

| 维度 | 决策 |
|---|---|
| 挂单类型 | **限价委托**(按入场价挂 limit,价格到了才成交) |
| 触发方式 | **生成命令,用户自行粘贴执行**(Claude 不直连交易所) |
| 仓位/杠杆 | **命令显式指定** `--margin`(保证金 USDT)+ `--lev`(杠杆) |
| 安全模式 | **默认实盘,下单前打印订单预览要求 `yes` 确认**(`--yes` 可跳过) |

## 用法

```bash
python main.py order OPN --side long --entry 0.222 --sl 0.206 --tp 0.293 --margin 50 --lev 3
# 做空示例
python main.py order H --side short --entry 0.162 --sl 0.172 --tp 0.131 --margin 30 --lev 3
```

- `symbol`: 位置参数,`OPN` 或 `OPN/USDT` 均可(无 `/` 自动补 `/USDT`)
- `--side`: `long` | `short`(必填)
- `--entry` / `--sl` / `--tp`: 入场 / 止损 / 止盈价(必填)
- `--margin`: 保证金 USDT(必填)
- `--lev`: 杠杆整数(必填)
- `--yes`: 跳过交互确认(可选,默认需要输入 `yes`)

## 架构与模块拆分

复用为主,新增最少。复用 `scanner/trader/executor.py::execute_trade()` 的核心安全逻辑
(设杠杆 → 限价开仓 → 挂 TPSL → TPSL 失败撤主单防裸仓)。

| 文件 | 改动 | 职责 |
|---|---|---|
| `scanner/trader/manual.py` | 新增 | 纯函数层:请求数据类 + 校验 + 构造 TradeSignal + 算张数 |
| `scanner/trader/executor.py` | 小改 | `execute_trade()` 加 `is_short: bool \| None = None` 参数 |
| `main.py` | 新增 `run_order_cli()` | 编排:解析→校验→查余额→算张数→预览→确认→下单 |
| `cli/__init__.py` | 注册 `order` 子命令 | argparse 接线 |

### scanner/trader/manual.py(纯函数,可测)

```python
@dataclass(frozen=True)
class ManualOrderRequest:
    symbol: str          # "OPN/USDT"
    side: str            # "long" | "short"
    entry: float
    stop_loss: float
    take_profit: float
    margin_usdt: float
    leverage: int

# 安全系数,与 config.trading.safety_factor 一致(默认 1.5)
SAFETY_FACTOR = 1.5

def validate(req: ManualOrderRequest, max_leverage: int,
             exchange_max_leverage: int, available_usdt: float) -> list[str]:
    """返回错误信息列表,空列表表示通过。校验项见下。"""

def compute_amount(margin_usdt: float, leverage: int, entry: float) -> float:
    """张数 = 保证金 * 杠杆 / 入场价。"""
    return margin_usdt * leverage / entry

def build_signal(req: ManualOrderRequest) -> TradeSignal:
    """转 TradeSignal:
    - entry_price=entry, stop_loss_price=stop_loss, take_profit_price=take_profit, price=entry
    - score=0.0, mode='manual', signal_type='manual'(固定值,不参与方向判断)
    - 其余字段(drop_pct/volume_ratio/window_days/hold_days 等)填 0/默认
    方向不靠 signal_type,而由 run_order_cli 显式把 is_short=(side=='short') 传给 execute_trade。"""
```

### 安全校验(validate,任一不过即拒绝)

1. **方向一致性**
   - `long`: 必须 `stop_loss < entry < take_profit`
   - `short`: 必须 `take_profit < entry < stop_loss`
2. **爆仓保护**:`stop_distance = abs(entry - stop_loss) / entry`,
   要求 `leverage <= 1 / (stop_distance * SAFETY_FACTOR)`,
   超出则报错并给出最大安全杠杆 `floor(1 / (stop_distance * SAFETY_FACTOR))`。
3. **余额**:`margin_usdt <= available_usdt`。
4. **杠杆上限**:`1 <= leverage <= min(max_leverage, exchange_max_leverage)`。
5. **正数校验**:entry/sl/tp/margin > 0,leverage >= 1。

### execute_trade 改动

```python
def execute_trade(exchange, signal, amount, leverage, is_short: bool | None = None) -> bool:
    if is_short is None:
        is_short = signal.signal_type == "顶背离"   # 旧逻辑,保持 divergence 自动下单不变
    ...
```

向后兼容:现有调用不传 `is_short`,行为不变。手动下单显式传 `is_short=(side=="short")`。

### run_order_cli 编排流程

1. 解析参数 → `ManualOrderRequest`(symbol 补全 `/USDT`)
2. 取认证实例 `get_authed_usdm`(代理已在 load_config 注入)
3. 查交易所该币最大杠杆 + 可用余额
4. `validate()` → 有错打印并退出(非零)
5. `compute_amount()` → `exchange.amount_to_precision(symbol, amount)`
6. **打印订单预览**(见下)
7. 若无 `--yes`:`input("确认下单? 输入 yes: ")`,非 `yes` 则取消
8. `execute_trade(exchange, signal, amount, leverage, is_short=...)`
9. 打印结果(成功 order_id / 失败原因)

### 订单预览

```
⚠️ 实盘下单确认 ──────────────────
  OPN/USDT   做多   限价委托
  入场 0.2220   止损 0.2060(-7.2%)   止盈 0.2930(+32%)
  保证金 50 USDT   杠杆 3x   张数 675   名义 150 USDT
  最坏亏损 ≈ -10.8 USDT   最好盈利 ≈ +47.7 USDT   盈亏比 1:4.4
─────────────────────────────────
确认下单? 输入 yes: _
```

- 最坏亏损 = `张数 * abs(entry - sl)`
- 最好盈利 = `张数 * abs(tp - entry)`
- 盈亏比 = 最好盈利 / 最坏亏损

## 测试(TDD)

`tests/test_manual.py`(纯函数,不碰真实交易所):

- `validate`:
  - long 方向 sl<entry<tp 通过;sl>entry 拒绝
  - short 方向 tp<entry<sl 通过;写反拒绝
  - 爆仓保护:止损距离 5% + 杠杆 20x(20 > 1/(0.05*1.5)=13.3)拒绝;3x 通过
  - 余额不足拒绝
  - 杠杆超交易所/config 上限拒绝
- `compute_amount`:50U * 3x / 0.222 ≈ 675.7
- `build_signal`:字段映射正确(entry_price/stop_loss_price/take_profit_price/mode="manual")

`tests/test_executor*.py`(若已有):补 `is_short` 显式参数生效的测试(可 mock exchange)。

## 明确不做(YAGNI)

- 市价单(本期只做限价)
- Claude 直连交易所下单(只生成命令)
- 自动追踪 / 改单 / 移动止损
- 分批挂单(一条命令一笔)

## 风险与缓解

| 风险 | 缓解 |
|---|---|
| 真实资金误下单 | 默认需 `yes` 确认 + 完整订单预览 |
| 裸仓(无止损) | 复用 execute_trade:TPSL 失败自动撤主单 |
| 杠杆过高爆仓 | validate 爆仓保护校验 |
| 方向写反 | validate 方向一致性校验 |
| 下单精度被拒 | `amount_to_precision` |
