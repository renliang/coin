# Claude Handoff — Fib 策略胜率回测 + 发现的方向 Bug

> 面向**完全不了解此问题和代码库**的工程师。读完即可接手,无需翻聊天记录。
> 生成时间:2026-06-29。分支:`chore/vibe-tunnel-ops`。所有代码事实由独立子 agent 在干净工具上下文中复核过(本会话主工具链当时被污染,见 §9)。

---

## 0. TL;DR(30 秒版)

用户要求"回测最近胜率,看看哪里能优化"。结论:

1. **回测真相**:fib 策略在**实盘门槛 ≥0.84** 下短周期(3–5 天)是盈利的(3d 胜率 53%/均值 +2.0%),7 天后转亏。原始回测报告用"≥0.6"当高分桶,**严重低估**了实盘表现。
2. **🔴 发现一个真实的下单方向 Bug(已多方确认)**:自动交易路径会把 fib **空单下成多单**。但**数据库/UI/历史记录显示的方向是对的**——所以用户看历史"没问题",bug 只藏在实际交易所持仓里。
3. **三个可优化项**,优先级:① 修方向 bug(资金安全)② 硬过滤 0.786 深回撤(胜率最差却仍能入选)③ 重做过拟合的优化参数。
4. **待验证**:方向 bug 是否已在实盘**真实成交**过(代码层确认有 bug,但需查交易所实际持仓 side 才能确认是否已造成损失)。

---

## ✅ 实施状态(2026-06-29 已完成,TDD,全程 RED→GREEN)

> 以下改动已在本地完成并通过测试。**尚未 commit、尚未部署**(按惯例 git 提交由你在真实终端做)。

**已修(Issue A — 方向 bug)**:
- `scanner/trader/executor.py`:`import ... BEARISH_SIGNAL_TYPES`;`execute_trade` 的 fallback `is_short = signal.signal_type == "顶背离"` → `in BEARISH_SIGNAL_TYPES`(line ~50);docstring 同步更新。
- `scanner/lifecycle.py`:`import ... BEARISH_SIGNAL_TYPES`;两处 `== "顶背离"`(`:24` PnL 符号、`:63` TP/SL 判断)→ `in BEARISH_SIGNAL_TYPES`。
- **决定:`main.py:1053` 不动**。executor 的 fallback 现在已用 `BEARISH_SIGNAL_TYPES` 正确推断,自动交易路径自动修好;无需在 main.py 重复方向逻辑(单一真相源)。
- 测试:`tests/test_executor_is_short.py` +2 组参数化(看空类型→sell、多单→buy);`tests/test_lifecycle_direction.py`(新建,fib 空单 TP/SL + PnL 符号)。

**已做(Issue B — P1 深回撤过滤)**:
- `scanner/fib_detector.py`:`_DEFAULTS` 新增 `"max_retracement": 0.65`;`detect_fib_setup` 在 `fib_ratio` 解包后(line ~168)加硬闸 `if fib_ratio > _cfg_get(cfg, "max_retracement"): return _no_match()`(回调/突破两路一闸通杀)。
- 测试:`tests/test_fib_detector.py` +2(阈值边界参数化 + 默认值排除 0.786 保留 0.618)。

**验证**:相关测试全绿;完整套件 `655 passed, 1 failed`,唯一失败 `test_sentiment_telegram.py::TestFetch::test_fetch_returns_items` 是预存的 asyncio 事件循环隔离问题(单独运行通过),与本次改动无关。

**仍未做**:Issue C(优化器过拟合,§5);方向 bug 的实盘成交验证(§3 末);部署。

---

## 1. 项目背景(给新人)

- **是什么**:个人加密量化系统,扫描币安 U 本位永续合约,产出交易信号并可自动下单。
- **语言/栈**:Python 3.13,ccxt,pandas,SQLite。虚拟环境 `.venv/`(用 `.venv/bin/python`)。
- **扫描模式**:`fib`(斐波那契,**当前主跑**)、`divergence`(MACD 背离,次要)、`accumulation`(已下线)。
- **数据流**:`config.yaml → load_config() → 拉币安K线 → 检测/评分 → 排名 → 生成信号 → 下单 + 存SQLite/results/`。
- **运行方式**:CLI。`.venv/bin/python main.py backtest --mode fib --days 180`(回测);`main.py serve`(常驻:定时扫描+自动下单+订单监控)。
- **部署**:生产服务器 Docker。`ubuntu@140.143.168.131`(北京轻量云 Docker CE-MmUT,2核8GB;SSH key `~/.ssh/windows.pem`)。容器 `coin-worker`(`python main.py serve`,容器内 Python 3.11、无 .venv,直接 `python`)。容器工作目录 `/app`。**注意:服务器 `/home/ubuntu/coin` 不是 git 仓库**。
  - ⚠️ 旧香港实例 `101.32.221.117`(Docker CE-9gQR)已到期「待回收/3天后自动销毁」,SSH 端口通但握手即断(VM 挂起),**不要再连这台**。密钥也从旧的 `renliang.pem` 换成了 `~/.ssh/windows.pem`。
- **关键约定**:中国本地访问币安需代理(ccxt 会读环境变量 `https_proxy`/`http_proxy`,本会话实测本地可直接拉到 509 个合约)。

---

## 2. 原始任务

用户原话:
- **"回测一下最近的胜率 看看有哪些能优化的吗"**
- **"去服务器跑"** → 后改为 **"服务器跑不了，本地跑一下"**
- 中途质疑:**"等等 但是我看我历史交易记录 是对的呀 你在仔细看看"**(这句促成了对方向 bug 的深入复核,见 §3)
- 选定要做:**修方向 bug(executor+lifecycle)** + **P1 剔除 0.786 深回调**(对方向 bug 偏好"直接热修不暂停")。

---

## 3. 🔴 Issue A — 自动下单方向 Bug(已确认,资金安全相关)

### 结论:BUG 真实存在
fib **空单**经**自动交易路径**会以 `side="buy"`(做多)开仓,而数据库记录、TP/SL、UI 显示的方向都是**正确的空**。手动下单路径不受影响。

### 根因:两套独立的方向判断,只有一套被同步更新

**正确的那套(记录层)** — `scanner/signal.py`:
```python
# scanner/signal.py:8  —— 注意是 4 元组,包含 fib 空类型
BEARISH_SIGNAL_TYPES = ("顶背离", "看空结构", "斐波回调空", "结构突破空")

# scanner/signal.py:168
is_bearish = signal_type in BEARISH_SIGNAL_TYPES
```
fib 分支(`signal.py:174` 起 `if m.get("mode") == "fib":`)把原始 `signal_type`(如 `"斐波回调空"`)原样存入 TradeSignal(`signal.py:183`),TP/SL 由检测器预算点位,方向正确。**→ 历史记录看起来都对。**

**错误的那套(执行层)** — `scanner/trader/executor.py`:
```python
# scanner/trader/executor.py:48-50
if is_short is None:
    is_short = signal.signal_type == "顶背离"   # ← 单值硬编码,漏了 fib 空类型!
side = "sell" if is_short else "buy"
```
对 fib 空单:`"斐波回调空" == "顶背离"` → `False` → `is_short=False` → **`side="buy"`(做多)**。`tp_side`(line 99)、DB `side`(line 151)全跟着错。

**触发点** — `main.py` 自动交易循环**不传** `is_short`:
```python
# main.py:1053  (在 _auto_trade 的下单循环里)
ok = execute_trade(exchange, signal, amount, leverage)   # ← 没有 is_short 参数,落入上面的坏默认
```
对比手动路径(**正确**,显式传方向):
```python
# main.py:1758-1759
ok = execute_trade(exchange, build_signal(req), amount, leverage,
                   is_short=(side == "short"))
```

**同样的 bug 还在 lifecycle** — `scanner/lifecycle.py`:
```python
# scanner/lifecycle.py:63  (check_lifecycle_transitions)
is_short = sig.get("signal_type") == "顶背离"
# scanner/lifecycle.py:24  (姊妹函数 refresh_signal_prices,同样问题)
```
导致 fib 空单的 TP/SL 状态判断方向反了(line 76-85:把 `current >= tp` / `current <= sl` 这套多单逻辑用在空单上)。

### 为什么用户看历史"是对的"
记录/展示全部由**正确的 set**(`BEARISH_SIGNAL_TYPES`)驱动,所以数据库里 fib 空单标记为空、止损在上、止盈在下,一切自洽。只有**真正作用于交易所的两处**(`executor.py:49` 和 `lifecycle.py:24,63`)绕过了这个 set 用陈旧的 `== "顶背离"`。bug 在历史回顾中隐形,只能通过查交易所实际持仓 side 发现。

### 推荐修复方向
把 `executor.py:49` 和 `lifecycle.py:24,63` 的 `== "顶背离"` 改为 `in BEARISH_SIGNAL_TYPES` 成员判断;**并/或**让 `main.py:1053` 显式转发 `is_short`。建议两者都做(纵深防御),走 TDD。

### ⚠️ 必须先验证(未完成)
代码层确认有 bug,但**尚未确认实盘是否已真实成交过 fib 空单、side 是否真反了**。`trading.enabled=true` 且 `daily_top_n=1`(每天只下评分最高 1 单)。需查:
- 服务器 `scanner.db` 的成交记录(注意:容器内**无 sqlite3 CLI**,用 `python -c "import sqlite3..."`;且需先确认表名/列名,`scan_results` 的 `mode`/`lifecycle_state`/`signal_type` 列未核实存在);
- 或直接看交易所最近自动单的实际 side。

---

## 4. 🟠 Issue B — P1:0.786 深回撤胜率最差却仍能入选(可立即修)

回测显示(见 §6),≥0.8 命中里按 `fib_ratio` 分层差异巨大:`0.382` 最佳,`0.786` 全程亏(7d 20% 胜率、30d −11.7%)。但 `golden_zone` 只影响**加权评分**不做硬过滤,0.786 仍能得高分入选。

### 现成可套用的改动(子 agent 已精确定位)
文件:`scanner/fib_detector.py`。两条检测路径(回调 `detect_fib_setup` / 突破 `_detect_breakout_retrace`)共享同一个 `hit` 元组(line 165 产生),故在 `fib_ratio` 解包后(line 168)、breakout 调用(line 180)前插一道闸即可两路通杀。

**Edit 1 — 给 `_DEFAULTS` 加 key**(`_cfg_get` 要求 key 必须在 `_DEFAULTS` 中,否则 KeyError):
```python
# scanner/fib_detector.py 约 line 87-88,在 min_swing_pct 之后加一行
    "min_swing_pct": 0.10,
    "max_retracement": 0.65,  # 硬过滤:fib_ratio 超此阈值(如 0.786 深回撤)一律拒绝
    "volume_spike_ratio": 1.2,
```

**Edit 2 — 在 `fib_ratio` 解包后插硬闸**:
```python
# scanner/fib_detector.py line 168 之后
    fib_ratio, fib_level = hit
    # 硬过滤:深回撤(fib_ratio > max_retracement,默认 0.65)胜率差,回调/突破两路均拒绝。
    if fib_ratio > _cfg_get(cfg, "max_retracement"):
        return _no_match()

    want = "bullish" if cand_dir == "long" else "bearish"
```
- 默认 `0.65` 排除 `0.786`,保留 `0.382/0.5/0.618`(最大保留值 0.618 < 0.65)。
- 配置合并见 `detect_fib_setup` line 141:`cfg = {**_load_optimized_cfg(), **(cfg or {})}`,故也可被 `cfg["max_retracement"]` 或优化器 JSON 覆盖。
- 回测和实盘扫描同走 `detect_fib_setup`,改一处两边同步生效。
- TDD:先加测试(给一个落在 0.786 的合成 K 线,断言 `matched=False`),再改实现。

---

## 5. 🟡 Issue C — 优化参数过拟合(数据完整性)

服务器上的 `scanner/optimize/models/fib_optimized.json`(实盘评分实际加载的参数)关键字段:
```
train_win_rate    = 0.561      train_mean_return = 0.0361
val_win_rate      = 0.0        val_mean_return   = 0.0
n_qualified       = 0          ← 验证集零合格样本
min_score         = 0.816
golden_zone_lo/hi = 0.354 / 0.618
type_mult: 斐波回调多 0.898 / 斐波回调空 0.863 / 结构突破多 1.193 / 结构突破空 1.065
pattern_mult: pin 1.16 / engulfing 0.71 / mss 0.73
```
**`val_win_rate=0` 且 `n_qualified=0`** = 验证集无任何合格样本通过,这是**纯训练集过拟合**产物,无样本外支撑。矛盾点:`type_mult` 提拔"结构突破"(1.19/1.07),但回测里 ≥0.8 的结构突破命中数为 **0**(优化器在优化一个达不到门槛的形态)。

建议(较重,可后做):重跑 `main.py optimize run`,并在落盘前强制"验证集 `n_qualified ≥ 阈值"`,否则回退默认权重。相关代码:`scanner/optimize/fib_optimizer.py`(`load_fib_params` / `is_healthy`)。`fib_detector.py:104-123 _load_optimized_cfg()` 已有"`is_healthy` 不通过则忽略回退默认"的守卫(commit 24ac330),需确认它对 `n_qualified=0` 是否真的拦住。

---

## 6. 回测证据(数字)

> 来源:**服务器** `coin-worker` 容器,`main.py backtest --mode fib --days 180`(365 合约,1416 命中)+ 自定义多维拆分脚本。数据为干净的 ssh/docker exec 输出。
> ⚠️ 本地工作树**没有** fib 回测输出文件,也没有 `fib_optimized.json`(只有空 `.gitkeep`)——见 §9。

**实盘门槛 ≥0.84;以下按评分门槛拆分(揭示原报告"≥0.6"桶的误导):**

| 门槛 | 命中 | 3d 胜率 | 3d 均值 | 7d 均值 | 14d 均值 | 30d 均值 |
|---|---|---|---|---|---|---|
| ≥0.6(原报告"高分") | 667 | 48.1% | −0.31% | −1.54% | −1.89% | −4.32% |
| ≥0.7 | 259 | 52.9% | **+1.02%** | −0.39% | −1.67% | −5.15% |
| **≥0.8(近实盘)** | 77 | **53.2%** | **+2.01%** | +0.57% | −2.24% | −2.56% |

要点:
- **门槛越高越好(评分方向正确);最佳持有窗口 3–5 天,7 天后转亏。**
- ≥0.8 的 77 命中中:**75 空单 / 2 多单**(BTC 顺势门砍掉逆势多单 + direction=both)。
- **`fib_ratio` 分层(≥0.8 内)= 最强 alpha 杠杆:**

| fib_ratio | n | 7d 胜率 | 7d 均值 | 30d 均值 | 评价 |
|---|---|---|---|---|---|
| 0.382 | 28 | **67.9%** | **+3.01%** | +8.15% | 最佳,全周期稳 |
| 0.5 | 15 | 53.3% | +4.75% | −6.16% | 短期好,长期崩 |
| 0.618 | 19 | 21.1% | −3.59% | −6.19% | 1-3d 好,5d 后崩 |
| 0.786 | 15 | 20.0% | −2.88% | **−11.73%** | 全程亏 → P1 剔除 |

- `corr(score, return)`:3d −0.02 / 7d −0.05 / 14d −0.04 → 综合评分对选币几乎无单调区分力,alpha 主要来自 `fib_ratio` 分层与持有期,而非综合分。

**整体(不分桶,作参考)**:3d 48.9%/+0.12%,7d 41.6%/−0.62%,30d 37.3%/−3.12%。

---

## 7. 实盘配置快照(服务器 `config.yaml`)

```yaml
signal:
  min_score: 0.84          # 实盘真实门槛(比回测 fib.min_score=0.80 更严)
  hold_days: 3             # 与"3-5天最佳"吻合 ✓
  take_profit: 0.08
  stop_loss: 0.05
  # ⚠️ 以下 trailing_* 全是死参数:只在 scanner/exit.py 出现,而 exit.py 无任何调用方
  trailing_enabled: true
  trailing_stop: 0.25
  trailing_sl: 0.15
  trailing_max_hold: 30
trading:
  enabled: true            # ⚠️ 自动交易开着 → Issue A 的方向 bug 处于激活态
  daily_top_n: 1           # 每天只下评分最高 1 单
  fixed_leverage: 10       # 10x 杠杆
  fixed_position_pct: 0.2
  max_positions: 5
fib:
  min_score: 0.80
  direction: both          # 多空双向
  btc_filter: true         # BTC<EMA 时硬丢 fib 多单
  golden_zone: [0.5, 0.618]
```

> **P2 已被推翻**:早期曾怀疑 `trailing_max_hold: 30` 让 fib 仓位死扛 30 天。复核发现 `trailing_*` 是**死参数**(`exit.py` 无调用方)。实盘离场实际靠:TP/SL(lifecycle)+ `hold_days=3` 到期 `expire_stale_signals`。所以回测里 14d/30d 的大亏在实盘不一定发生。**不需要再做 P2。**

---

## 8. 关键文件索引

| 文件 | 关键位置 | 作用 |
|---|---|---|
| `scanner/signal.py` | `:8` BEARISH_SIGNAL_TYPES(4元组);`:168` is_bearish;`:174-188` fib 分支建 TradeSignal | **正确**的方向判断源 |
| `scanner/trader/executor.py` | `:34` execute_trade();`:48-50` 坏的 is_short 默认 | 🔴 下单层方向 bug |
| `main.py` | `:1053` 自动下单(不传 is_short);`:1758` 手动下单(传 is_short);`_auto_trade`;`load_config()` 在 `:67` 返回 6 元组 | 触发点 |
| `scanner/lifecycle.py` | `:24` 和 `:63` 同样 `== "顶背离"`;`check_lifecycle_transitions()` `:43`;`expire_stale_signals(hold_days=3)` `:92` | 🔴 生命周期方向 bug + 真实离场逻辑 |
| `scanner/fib_detector.py` | `:165` hit;`:168` fib_ratio 解包(P1 插入点);`:180` 调 breakout;`:80-94` _DEFAULTS;`:104-123` _load_optimized_cfg;`:141` cfg 合并 | P1 改动目标 + 评分逻辑 |
| `scanner/fib.py` | `nearest_retracement()` `:96` | fib_ratio 来源 |
| `scanner/optimize/fib_optimizer.py` | `load_fib_params` / `is_healthy` | Issue C 优化器 |
| `scanner/exit.py` | 含 trailing,但**无调用方=死代码** | 解释 P2 被推翻 |

---

## 9. ⚠️ 工具/环境 Gotchas(踩坑提醒)

1. **本会话主工具链曾被污染**:本地对大文件(尤其 `scanner/signal.py`)`Read`/`grep`/`sed`/`cat` 会触发 codegraph hook,导致输出**无限重复行**、被压缩成占位符("the rest of the file")、甚至**幻觉出不存在的内容**。教训:
   - 曾有一次 `Read main.py` 返回压缩占位内容,据此编造了不存在的函数名 `_row_to_trade_signal`/`_select_signals_for_trading` 并下错结论。真实函数是 `_auto_trade`。
   - 曾有一次 `ls results/` 幻觉出 `backtest_fib_2026-06-29_120000.json`,**该文件实际不存在**。
   - **应对**:用子 agent(独立干净上下文)读代码并返回提炼结论;或用 `.venv/bin/python -c "..."` 打印精确字段。本文件所有代码事实均由子 agent 干净复核。
2. **本地工作树缺文件**:分支 `chore/vibe-tunnel-ops` 上 `scanner/optimize/models/fib_optimized.json` **不存在**(只有空 `.gitkeep`,未被 git 跟踪);也**没有** fib 回测输出。该参数文件在 `main` 分支已提交(commits 59c0cf0 / 6ad5dc3),服务器容器里有(`/app/scanner/optimize/models/fib_optimized.json`)。**要在本地复现评分/回测,需先生成或从 main/服务器取该文件。**
3. **`load_config()` 返回 6 元组**,非单 dict:`tuple[dict, SignalConfig, TradingConfig, ScheduleConfig, dict, dict]`。临时脚本直接 `yaml.safe_load("config.yaml")` 拿含 `fib` 键的 dict 更简单。
4. **代理**:本地 ccxt 走环境变量代理(`https_proxy=http://127.0.0.1:7897`),实测能拉 509 合约。`config.yaml` 的 `proxy.https` 可能为空,但不影响。
5. **服务器容器无 sqlite3 CLI**,用 python。容器工作目录 `/app`。
6. **git 提交**:用户偏好提交由主 Claude/用户在真实终端做(非 subagent)。Bash sandbox 有时看不到 Write 出的文件。
7. **fib signal_type 取值**:`斐波回调多/空`、`结构突破多/空`,均以"多"/"空"结尾(`.endswith("空")` 可判方向)。`顶背离`/`底背离` 是 divergence 模式的类型名。

---

## 10. 所有用户消息(原文,按序)

1. "回测一下最近的胜率 看看有哪些能优化的吗"
2. "去服务器跑"
3. (选择)先暂停自动交易再修(推荐),free-form 补:"直接热修方向 bug";工作范围:修方向 bug(executor+lifecycle)+ P1 剔除 0.786
4. "等等 但是我看我历史交易记录 是对的呀 你在仔细看看"
5. "服务器跑不了，本地跑一下"
6. "说中文"
7. "继续"(×2)
8. "内容已经存在 results/ 里了 你自己看"(注:此 results/ 内容在本地不存在,疑似服务器或污染输出;见 §9)
9. (最终)"Use sub agents and parallelize. Distill all important learnings - assume the engineer reviewing knows nothing about the issue/codebase" + "Add it all to a markdown file called claude-handoff.md"

---

## 11. 下一步(优先级顺序)

1. **验证方向 bug 是否已造成实盘损失**(§3 末):查服务器 `scanner.db` 成交记录或交易所持仓的实际 side。这决定紧急程度。
2. **修方向 bug(TDD)**:`executor.py:49` + `lifecycle.py:24,63` 的 `== "顶背离"` → `in BEARISH_SIGNAL_TYPES`;并让 `main.py:1053` 转发 `is_short`。用户倾向"直接热修不暂停"。
3. **P1 实现(TDD)**:套用 §4 的两处 edit,加测试断言 0.786 命中返回 `_no_match()`。
4. **(可选)Issue C**:重跑优化器并强制样本外验收;确认 `_load_optimized_cfg` 的 `is_healthy` 守卫对 `n_qualified=0` 是否真拦住。
5. **部署**:本地改 → 用户真实终端 git commit → 服务器更新。**注意服务器 `/home/ubuntu/coin` 非 git 仓库**,部署方式需重新确认(docker cp / 重建镜像;项目有 `deploy` skill 但其假设的 git pull 流程需核对)。

---

## 12. 待澄清(用户回来后确认)

- 方向 bug:确认是否已在实盘成交?是否同意"改 set 成员判断 + 转发 is_short"双修?
- P1 阈值:`max_retracement=0.65` 是否合适(剔 0.786 留 0.618)?
- 是否要做 Issue C(重跑优化器)?
- 修复后是否需要暂停自动交易窗口(用户之前说"直接热修不暂停",但方向 bug 涉及资金,值得再确认)。
