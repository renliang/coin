# Loop: BASED 净流向监控

## 标的
- 代币：$BASED，BNB 链主力盘（多链同价资产，HyperEVM 仅卫星池）
- 合约：`0x1d28d989f9e3ccb8b15d0cec601734514f958e4d`（blockchain='bnb'）
- 数据源：Dune MCP，`dex.trades`（performance 只支持 free/small）

## 每次迭代要做的事
查最近 3-4 个完整小时的逐小时净流向：
- net_buy_usd = sum(buy_usd) - sum(sell_usd)
  - buy_usd = amount_usd where token_bought_address = 合约
  - sell_usd = amount_usd where token_sold_address = 合约
- 过滤 amount_usd>0；价格 = sum(amount_usd)/sum(based_amount)

## 判定规则
- **确认"净流向转正"（见底信号）** = 最近一个**已走完**的完整小时 net_buy_usd > 0
  且该小时成交额 ≥ 前一小时的 ~70%（避免缩量假信号）。
- 当前正在进行的小时（成交量明显偏低）**不算**确认，只作参考。
- 附带盯 **$0.0929**（07-02 08:28 UTC 逐笔低点）：跌破且放量 = 转弱提示。

## 基线（2026-07-02 ~09:2x UTC 首检）
- 净流向衰竭中：06:00 −$271k → 07:00 −$97k → 08:00 −$38k → 09:00(进行中) +$8k
- 价格：08:28 低点 $0.0929，最新 ~$0.0956，止跌回稳
- 状态：卖压衰竭、初现企稳，**临界翻正但未确认**（09:00 缩量）

## 注意
- 本会话 Dune MCP 内联结果多次在**返回原始地址字段**时渲染损坏（顺序假地址、重复行）。
  → 只做**类别/指标聚合**，不 SELECT 原始钱包地址；发现重复行/顺序假地址即判为损坏，重跑。
- 绝对美元数在不同查询间有波动，**以单次查询内的相对趋势为准**。
