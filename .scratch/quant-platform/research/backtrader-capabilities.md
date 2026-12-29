# Backtrader 能力调研与吸收清单（ticket 01）

> 调研日期：2026-12-29。对象：`backtrader` 1.9.78.123（PyPI 最新版，2023-04-19 发布）。
> 方法：读官方文档 + 读 1.9.78.123 源码 + 在本机临时虚拟环境做小实验（Python 3.13.14 / Windows，pandas 3.1.2 / numpy 2.6.0，脚本不入库）。
> 文中 `cerebro.py:1498-1647` 这类引用指 wheel 内源码行号（与 GitHub master 同版）；「实测」为本机实验观察，仅代表量级参考。

## 0. 结论先行

- **Backtrader 是按"单标的时间序列"设计的纯 Python 事件回测框架**：Cerebro 逐 bar 推进所有 Data Feed → Broker 撮合上一根 bar 挂的单 → Strategy 收数据、算指标、下新单；指标可批量（runonce）预计算，策略与撮合永远是逐 bar 的。
- **它对我们的目标是"架构参考价值 > 直接嵌入价值"**：feed / indicator / strategy / broker / analyzer 的分层、订单状态机、参数化、显式"作弊开关"（cheat-on-open/close）、可插拔的成交量 filler 与滑点、Sizer 与策略分离，这几条值得吸收。
- **它最不适配三件事**：① 横截面选股（全市场打分、排序 Top N）——没有横截面原语，且多 feed 同步靠 `min(dts)`、策略 `next()` 被所有 feed 的最小周期"一票否决"；② A 股交易约束（T+1、涨跌停、停牌、最低佣金/单边印花税/过户费）——模拟 broker 一个都没有，实测零成交量 bar、一字板 bar 照常全额成交，同一 bar 同时买卖也照常成交；③ 5000+ 标的 × 多年的全市场日线——每个标的是一个 Python 对象，实测 500 feed × 500 bar 耗时 5.8s / 内存 +25MB，线性外推 5000 × 1250 bar 约数分钟/次、数百 MB。
- **维护与许可**：原版 2023-04 后停更、GPLv3+；社区 fork `backtrader2` 最后提交 2021-11；官方只声明到 Python 3.7（实测 Python 3.13 基础链路可跑通）。
- **给 04 的倾向**：不要直接嵌入；选「自研最小日线组合级引擎 + 吸收 Backtrader 的订单状态机/分层/口径开关」。

---

## 1. 引擎模型

### 1.1 Cerebro 与事件循环

`Cerebro` 是装配器与调度器，参数见 `cerebro.py:274-294`：

| 参数 | 默认 | 含义 |
|---|---|---|
| `preload` | True | 先把每个 feed 全部读入内存（`feed.preload()`） |
| `runonce` | True | 指标走向量化批量计算（`once(start, end)`）；**策略与观察者仍逐 bar 回调**（`cerebro.py:68-71`） |
| `exactbars` | False | True/1：只留最小周期长度的缓冲（关闭 preload/runonce/plot）；-1/-2 折中省内存（`cerebro.py:121-161`） |
| `stdstats` | True | 默认挂 Broker、BuySell、Trades 三个 Observer |
| `maxcpus` / `optstrategy` | — | 参数网格优化时用 `multiprocessing.Pool` 并行（`cerebro.py:1147`） |
| `oldsync` | False | 1.9.0.99 起多 feed 同步改为允许不同长度；True 时退回 data0 主时钟 |
| `cheat_on_open` / `broker_coo` | False / True | 策略的 `next_open()` 在 broker 评估订单前被调用 |
| `tz` | None | 策略级统一时区 |

**逐 bar 调度顺序**（`cerebro.py:_runnext`，1498-1647；`_runonce` 同序，只是指标已预先算完）：

1. 每个 feed `d.next()` 推进到下一根 bar（1542-1547）。
2. 取本步时间主钟 `dt0 = min(dts)`，`dmaster = datas[dts.index(dt0)]`（1553-1567）；比 `dt0` 晚的 feed `rewind()`，到位的 feed `_tick_fill(force=True)` 用上一根 bar 的值充当当前 tick（1586-1596）。
3. `_check_timers(cheat=True)`；若 `cheat_on_open` 则 `strat._next_open()`（1620-1626）。
4. **`_brokernotify()`**：`broker.next()` 处理挂单队列（用刚推进后的新 bar 的 OHLC），产生 order / trade 通知（1628）。
5. **`strat._next()`**：回调策略 `next()`；此时策略下的单进入 broker 队列，要等到**下一根 bar** 的第 4 步才会被撮合（1634-1637）。
6. 循环直到所有 feed 耗尽。

由此得到 Backtrader 的默认时点语义：**t 日收盘后（`next()` 内）看到 bar t、下单；t+1 日开盘成交**（文档也写明 Market 单"executed with the 1st tick of the next bar (namely the open price)"，见 Broker 文档）。

`cheat_on_close` / `cheat_on_open` 是显式口径开关：`set_coc(True)` 让市价单按**发单当根 bar 的收盘价**成交，源码注释直接写 "This is actually *cheating*"；`set_coo(True)` 配合 `cheat_on_open` 允许用当日开盘价成交（`brokers/bbroker.py:179-192, 853-870`；`cerebro.py:242-260`）。

多策略：`addstrategy` 可多次调用；每个策略都会拿到**全部** datas（`sargs = self.datas + list(sargs)`，`cerebro.py:1219-1222`），并共享同一个 broker 实例的现金池——**没有子账户、没有资金分配、没有策略间协调原语**（文档原话：How Strategies communicate with each other … is not enforced/restricted by the platform）。

多时间框架：`resampledata` / `replaydata`（`cerebro.py:812-848`）在 feed 上挂重采样/重放 filter；重采样出来的 data 默认不参与主时钟取最小值（`rsonly`，`cerebro.py:1509-1513, 1561-1563`）。

### 1.2 Data Feed

- 所有 feed 继承 `feed.DataBase`，核心是 `_load()` 返回 True/False/None（`feed.py:471-540`）。内置 `GenericCSVData`、`BacktraderCSVData`、`PandasData`、`YahooFinanceData`、IB/Oanda/VChart/Quandl、`Chainer`（拼接）、`RollOver`（换月）等（`backtrader/feeds/`）。
- `PandasData` 把 DataFrame/Series 的列映射成 lines（open/high/low/close/volume/openinterest，datetime 默认用索引），是我们接 Parquet → pandas 最直接的入口。
- **多 feed 对齐的真实语义**（实测 + `feed.py:400-425`）：
  - 每个 feed 独立推进，主时钟是当前步所有 feed 时间戳的**最小值**；
  - 当天没有新 bar 的 feed 在上一步 `_tick_fill` 之后**保持上一根 bar 的 OHLCV 与旧日期**，不会产生 NaN，也不会跳过；
  - 实测 3 个 feed（A 有 5 天，B 缺 1 天，C 晚 2 天开始）：`next()` 里 `A:dt=2024-01-05 len=3 | B:dt=2024-01-05 len=2 | C:dt=2024-01-05 len=1`，而各自 `datetime[0]` 不同——做横截面必须自己比对 `d.datetime[0] == 主日期` 才能知道谁"今天有 bar"。
- **最小周期（minperiod）门控**：策略的 `_getminperstatus() = max(_minperiods[i] - len(data_i))`（`strategy.py:268-272`），`_minperiods[i]` 是挂在第 i 个 feed 上的指标的最小周期最大值。`minperstatus > 0` 时只调 `prenext()`；`== 0` 时调 `nextstart()`（默认转调 `next()`，`lineiterator.py:332-347`）；`< 0` 时才逐 bar 调 `next()`。即所有 feed 都走够各自的最小周期，策略才进入正常 `next()`。
  - 实测（单 feed + SMA(3)，3 根 bar）：第 1、2 根只进 `prenext`，第 3 根（len=3，恰等于 minperiod）进 `nextstart`→`next`。
  - 实测（3 个 feed，其中 C 晚 2 天开始）：策略的 `next()` 直到 C 有第 1 根 bar 才被调用；**面板里任何一只晚上市/晚开始，都会拖住整个策略**。

### 1.3 Indicator 与 Line

- Data 与 Indicator 都是 `LineSeries`，每条 line 是 `array.array('d')`（受 `maxlen` 约束时改用 deque，`linebuffer.py:111-114`）；`[0]` 为当前 bar，`[-1]` 前一根。
- 指标在 `__init__` 里声明式实例化（`bt.ind.SMA(self.data, period=20)`），最小周期沿输入 line 自动传播（`addminperiod` / `_minperiod`）；运算符重载支持 `line + line`、`-`、`*`、比较、`CrossOver` 等，形成惰性计算的 line 对象图。
- 指标同时支持逐 bar `next()` 与批量 `once(start, end)`；内置指标全部实现了 runonce 加速（[Operating the platform](https://www.backtrader.com/docu/operating/)）。
- README 宣称 122 个内置指标（`backtrader/indicators/` 下 49 个模块文件，一个模块多个类），并可通过 `bt.talib` 接 TA-Lib（可选依赖）。

### 1.4 Strategy

- 生命周期：`__init__`（声明指标）→ `start` →（`prenext` → `nextstart` → `next`）每 bar → `stop`；通知回调 `notify_order`、`notify_trade`、`notify_cashvalue`、`notify_fund`、`notify_data`、`notify_store`、`notify_timer`（`strategy.py:726-756`）。
- 订单状态：`Created → Submitted → Accepted → Partial → Completed`，以及 `Canceled / Expired / Margin / Rejected`（`order.py:244-255`）；`notify_order` 会收到状态变化与 `order.executed`（size / price / value / comm / dt）。
- 下单 API：`buy / sell / close / cancel`，以及 `order_target_size / order_target_value / order_target_percent / order_percent / order_value`（`strategy.py:770-1376`）。
  - 注意：`order_target_value` 用**当前 bar 的 `data.close[0]`** 估算股数（`strategy.py:1314-1326`），`order_target_percent` 再乘 `broker.getvalue()`，但成交发生在下一根 bar 开盘——隔夜跳空会让实际权重偏离目标。实测目标 50% 仓位、close=11.5、现金 10000 → 下 434 股（向下取整到整股），次日开盘 12.0 成交。
- 参数：类属性 `params = (('period', 20),)`，实例里 `self.p.period` / `self.params.period`；`cerebro.addstrategy(MyStrat, period=25)` 按关键字传参；`cerebro.optstrategy(MyStrat, period=range(10, 30))` 生成参数笛卡尔积做网格优化（`cerebro.py:859-906`）。参数系统只认 Python 类定义，没有 JSON schema、没有类型/取值校验。

### 1.5 Broker / Order / Position（模拟口径）

默认 `BackBroker`（`brokers/bbroker.py`），另有 IB / Oanda / VChart 接入实现（`brokers/`）。

- **订单类型**：`Market`、`Close`、`Limit`、`Stop`、`StopLimit`、`StopTrail`、`StopTrailLimit`，以及 OCO、Bracket（父子单联动）（`order.py:244`；`bbroker.py:520-630`）。
- **撮合规则**（`bbroker.py:853-992`）：

| 类型 | 成交价口径 |
|---|---|
| Market | 下一根 bar 开盘价 `popen`（`coc=True` 则用发单 bar 收盘价；`coo=True` 允许同 bar 开盘） |
| Close | 下一根 bar 的收盘价（日内会话语义） |
| Limit | 开盘已优于限价则按开盘（可加滑点）；否则日内触及限价按限价 |
| Stop | 开盘跳空越过触发价按开盘；日内触及按触发价 |
| StopLimit / StopTrail / StopTrailLimit | 触发后按 Limit / 追踪价处理（`bbroker.py:946-992`） |

- **成交量**：`filler=None`（默认）时**一次性全部成交**，不看 bar 的 volume（`bbroker.py:98-127`）；可选 `bt.fillers.FixedSize / FixedBarPerc / BarPointPerc`（按股数或 bar 成交量百分比限制成交），但**只是成交数量上限，不做任何价格合法性判断**。
- **滑点**：`slip_perc` / `slip_fixed`，`slip_open` 默认 **False**（市价单按开盘价成交时默认不加滑点，需显式 `set_slippage_perc(..., slip_open=True)`）；`slip_match / slip_limit / slip_out` 决定滑点超出 high/low 时封顶还是放弃（`bbroker.py:326-346, 994-1038`）。
- **现金与价值**：`getcash()/getvalue()`；`checksubmit=True` 接单时查现金，不足则 `Margin` 拒单；`Position` 为均价成本模型（`position.py`），`positions = defaultdict(Position)`（`bbroker.py:267`）。
- **费用**：`CommInfoBase` / `CommissionInfo`：`commission` + `commtype`（`COMM_PERC` / `COMM_FIXED`）+ `percabs`；百分比按 `abs(size) * commission * price`，固定按 `abs(size) * commission`（`comminfo.py:229-245`）。**没有最低佣金、没有买卖不对称费率、没有印花税/过户费概念**；要 A 股费用只能自定义 `CommInfoBase` 子类重写 `_getcommission`（官方 [Commission Schemes](https://www.backtrader.com/docu/commission-schemes/commission-schemes/) 把子类化列为正式扩展点）。费用可按 data 名字分别挂（`setcommission(..., name=...)`）。
- **实测（`probe2` / `probe5`，GenericCSVData，单 feed）**：
  1. 默认：t 日 `next()` 下市价买单 → t+1 日**开盘价**成交；佣金 0.0003 按成交额扣减。
  2. `set_coc(True)`：买单在发单当日**收盘价**成交；次日发卖单也在当日收盘成交（即两笔都用了"已知收盘价"）。
  3. **零成交量 bar**（`volume=0`、OHLC 全相等，模拟停牌）与**一字 bar**（`open=high=low=close`，模拟涨停）上，挂单照常全额成交：卖单在 13.2 的一字零量 bar 上成交 100 股。
  4. **同一 bar 同时下买 100 + 卖 100**：两单都在次日开盘 11.0 全部成交，净持仓 0，只损失佣金 0.66 元——**没有任何 T+1 / 可卖数量校验**。

### 1.6 Sizer

- `Sizer._getsizing(comminfo, cash, data, isbuy)` 返回本次下单股数（`sizer.py:29-60`）；`cerebro.addsizer()` 全局、`addsizer_byidx()` 按策略（`cerebro.py:623-634`）。
- 内置：`FixedSize`、`FixedSizeTarget`、`FixedReverser`、`PercentSizer`、`PercentSizerInt`、`AllInSizer`、`AllInSizerInt`。
- Sizer 是**单标的、按现金比例/固定股数**的"买多少"策略，不表达"组合内 Top N 等权/因子加权"；组合权重需要策略自己算好每只目标权重，再逐只 `order_target_percent` 或直接传 `size`。它的价值在概念：**"买什么"（Strategy）与"买多少"（Sizer）分离**。

### 1.7 Analyzer 与 Observer

- `Analyzer` 挂在策略上，回调 `notify_order / notify_trade / notify_cashvalue / notify_fund / next / prenext / start / stop`，结果用 `strategy.analyzers.<name>.get_analysis()` 取。内置（`backtrader/analyzers/`）：`AnnualReturn`、`Calmar`、`DrawDown`、`Leverage`、`LogReturnsRolling`、`PeriodStats`、`PositionsValue`、`PyFolio`（README 标注 deprecated）、`Returns`、`SharpeRatio`、`SQN`、`TimeReturn`、`TradeAnalyzer`、`Transactions`、`VWR`。
- `Observer` 面向逐 bar 记录与绘图：`Broker`、`BuySell`、`Trades`、`DataTrades`、`Drawdown`、`TimeReturn`、`LogReturns`、`Benchmark`；`stdstats=True` 默认挂 Broker、BuySell、Trades。`cerebro.addwriter(bt.WriterFile, csv=True)` 可把 observers/indicators 导出 CSV。
- 实测（Python 3.13 + pandas 3.1.2）：`PandasData + SMA + CrossOver + 市价单 + setcommission + SharpeRatio/DrawDown/TradeAnalyzer/TimeReturn/SQN` 全部跑通并产出结果。
- **缺口**：没有换手率、没有基准/超额收益归因、没有行业/因子收益拆解、没有"按调仓日"的统计——这些都要自定义 Analyzer，或在引擎外部从成交/持仓明细自行计算。

---

## 2. 架构与设计思路：值得吸收 vs 包袱

### 2.1 值得吸收（按价值排序）

1. **分层职责**：`Data Feed`（只提供按时间推进的 bar 序列）→ `Indicator`（带最小周期的纯计算管线，只读）→ `Strategy`（读数据、产出订单意图）→ `Broker`（订单状态机 + 撮合 + 成本 + 持仓 + 现金）→ `Analyzer`（只读统计）/ `Observer`（逐 bar 记录）。我们的自研引擎可以保留同样的边界，但把"指标"换成"因子矩阵（横截面）"。
2. **订单生命周期状态机 + 双时点信息**：每张订单同时记录"意图时点"（`order.created`：发单 bar、发单时价格）与"成交时点"（`order.executed`：成交 bar、价格、数量、费用），并有 `Submitted / Accepted / Partial / Completed / Canceled / Expired / Margin / Rejected` 状态。这正是防骗口径和可解释性（为什么没买进、部分成交、滑点多少）需要的载体（`order.py:244-255, 502-600`）。
3. **把"作弊"做成显式开关**：`cheat_on_close` / `cheat_on_open` 默认关闭、文档与源码注释直呼 cheating。我们可把它演进为"口径选项"，回测报告必须标出所用时点口径；05 可以直接定为"一律不允许 coc/coo"。
4. **参数化与外部装配**：策略/指标/分析器统一用 `params` 声明可调项，由 Cerebro 按 `addstrategy(Klass, **kwargs)` 实例化；`optstrategy` 用参数笛卡尔积做扫描。我们可以保留"引擎只认声明式参数、由外部把 JSON 配置翻译成参数"的思路（但 schema 自己做）。
5. **可插拔的成交量 filler 与滑点规则**：`filler(order, price, ago) -> 可成交数量`（`bbroker.py:98-127`）和滑点的 `match/cap/out` 语义（`bbroker.py:994-1038`），正好是 A 股"涨跌停不可成交、停牌不可成交、成交量参与率上限"要挂的位置——位置值得吸收，规则自己写。
6. **Sizer 与 Strategy 解耦**："买什么"与"买多少"分开；组合层面等价的是"目标权重 → 股数计算（按价格、100 股整手、现金约束）"独立成层。

### 2.2 属于它的包袱 / 历史设计

- **Line + MetaParams 元编程**：运算符重载、最小周期自动传播、`lines` 动态属性——对不写框架的人是黑盒，调试与报错不友好。
- **每标的一个 Python feed 对象**：5000 个标的 = 5000 个 feed、每个自带若干 LineBuffer 与状态；为"单标的多年序列"优化，不为"全市场面板"优化。
- **多 feed 同步语义**：主时钟取 `min(dts)`，缺 bar 的 feed 沿用旧 bar 值、旧日期，需调用方自己判日期；`next()` 被所有 feed 的最小周期一票否决。对事件研究/组合回测反而是"陷阱"。
- **没有横截面原语**：没有排序、分位、打分、行业中性化等任何横截面算子；这些只能先在外面（pandas/DuckDB）算好，再以附加列/外部状态喂给策略。
- **面向实盘与绘图的大而全**：IB/Oanda/VChart、122 个指标、多种订单类型、plot、writer、resample/replay、scheduler、timer——与"日线 + 组合调仓 + 只读行情"的第一期无关，却都要承担理解成本。
- **Python 2 兼容遗留**（`from __future__ import ...`、`utils.py3` 兼容层）以及 2023 后停更。

---

## 3. 适配性评估（逐项建议）

| 维度 | Backtrader 现状 | 建议 | 关键理由 |
|---|---|---|---|
| 横截面选股（全市场打分、排序 Top N） | 无横截面原语；多 feed 下 `next()` 被最晚开始的标的拖住；缺 bar 沿用旧值且日期不同 | **不采用**（其原生组织方式）；吸收"信号 → 目标持仓交给 broker 执行"的接缝 | 见 §1.2 实测；5000 feed 的对象与循环成本见 §3.3 |
| A 股 T+1 | 无任何校验；同 bar 买卖两单都能在次日开盘成交（实测） | **不采用**（必须自建） | 要把"可卖数量"挂到持仓/订单层 |
| 涨停买不进 / 跌停卖不出 | 无涨跌停概念；一字 bar 照常成交（实测） | **不采用**（必须自建） | 需按涨停价/一字判定拒单或顺延，要留痕 |
| 停牌 | 无停牌概念；volume=0 的 bar 照常成交（实测） | **不采用**（必须自建） | 我们的 `tradestatus=0` / volume 为空是显式信号 |
| 复权 | 框架不感知复权；只认你喂进去的价格 | **不采用**（照我们 P0 口径自建） | 收益用后复权序列、成交与费用用真实价，是引擎口径而非框架能力 |
| 佣金 / 印花税 / 过户费 / 滑点 | 只有 COMM_PERC / COMM_FIXED 两种；无最低佣金、无单边费率；滑点存在但 `slip_open` 默认 False | **吸收设计**（CommInfo 子类化扩展点 + 显式滑点参数），费用模型自建 | A 股费用必须自定义 `CommInfoBase._getcommission` |
| 大规模日线（5000+ × 多年） | 纯 Python 逐 bar 循环；500×500 实测 5.8s / +25MB（见 §3.3） | **不采用**直接嵌入；吸收"只在候选集+持仓+待卖集合上建 feed/事件"的折中 | 全市场每日重算因子应在 DuckDB/pandas 做，引擎只处理候选子集 |
| 声明式界面配置（JSON → 策略实例） | 能编排但别扭：配置只能落成 Python 类参数，指标/条件必须预先写死为类；无因子、无条件、无 schema | **不采用**直接映射；吸收"参数声明 + 外部装配 + 参数扫描"思路 | 第一期策略是"内置因子库 + 条件构建器"，不是指标图 |
| 与 FastAPI 集成 | 纯 Python、进程内、同步阻塞；无强制依赖（matplotlib 仅绘图） | **直接嵌入可行但无必要** | 放线程池/子进程即可；隔离靠每次新建 Cerebro |
| Python 版本兼容 | 官方 classifier 只到 3.7；实测 3.13.14 下 CSV/Pandas 数据、市价单、佣金、5 个常用 analyzer 均正常 | 可用但**无官方保证** | 绘图与实盘 store 未测 |
| 维护与许可 | 2023-04 停更；GPLv3+；社区 fork 也停在 2021 | **风险项** | 自用不分发问题不大；若要随产品分发需评估 GPL |

### 3.1 横截面选股：弱项

Backtrader 的抽象单位是"某个标的的 line 随 bar 推进"，没有 `rank()`、`quantile()`、`score()` 之类的横截面算子，也没有"某日全市场因子值矩阵"的入口。要在它里面做多因子选股，只能：

- 把 5000 只全部 `adddata`，在 `next()` 里 `for d in self.datas` 手动比较日期、读自己预先算好的因子值、排序、取 Top N、逐只下单；
- 或者在外面（DuckDB/pandas）算完，每天只把候选/持仓/待卖的几十只做成 feed。

两种都可行，但都是"绕开框架"而不是"使用框架"；而且第一种正是它最吃力的用法（§1.2 的 minperiod 门控 + §3.3 的性能）。**判断：横截面选股是 Backtrader 的弱项，不是强项。**

### 3.2 A 股约束：框架完全不提供，需要重写 broker 层

- **T+1**：持仓层没有"可卖数量/冻结"概念，订单层不做当日买入校验。实测同 bar 买 100 + 卖 100 两单都在次日开盘成交。
- **涨跌停**：不读 `pctChg`、不认涨停价；一字 bar（O=H=L=C）照常成交。
- **停牌**：不认 `tradestatus`、不认 `volume=0`；默认 filler=None 时零量 bar 全额成交。
- **复权**：无复权概念，喂什么价就是什么价。按我们 P0 口径，收益用后复权价、成交与费用用原始价，这要引擎自己同时持有两套价格。
- **费用**：只有按比例 / 按固定金额两种（`comminfo.py:229-245`），无最低 5 元、无卖出印花税、无过户费；需自定义 `CommInfoBase` 子类（这是官方扩展点，可保留）。
- **滑点**：有 `slip_perc/slip_fixed`、`slip_open/slip_match/slip_limit/slip_out`，设计可借鉴，但市价单按开盘价成交时默认 `slip_open=False` 不滑点，需显式打开。

结论：**A 股约束在 Backtrader 里是 0 覆盖**，要用它就得换掉 broker（继承 `BackBroker` 重写 `_try_exec_*` / `_execute` / filler），改造量不低于自研撮合层，且要顺着它的 Order/Cerebro 内部约定走。

### 3.3 大规模日线：性能与内存（本机实测，量级参考）

环境：Windows / Python 3.13.14 / backtrader 1.9.78.123；GenericCSVData；`preload=True, runonce=True`（默认）；策略 `next()` 每 bar 遍历全部 datas 求和（模拟横截面扫描的最小开销，不含因子计算、排序、下单）。

| 规模 | 总 bar 数 | run 耗时 | 进程 RSS 增量 |
|---|---|---|---|
| 100 feed × 500 bar | 50,000 | 1.2 s | — |
| 500 feed × 500 bar | 250,000 | 5.8–5.9 s | +25 MB |

线性外推：5000 只 × 1250 个交易日（约 5 年）≈ 6.25M bar ≈ 25 倍工作量 → 单次回测约 2.5 分钟、常驻内存约 0.6 GB（未计因子与指标对象）。再叠加指标计算与逐只下单会更慢；参数扫描（`optstrategy` 多进程）成本成倍增加。对比：同样规模的横截面因子计算用 DuckDB/NumPy 通常是秒级。**判断：全市场面板直接嵌入 Backtrader 不现实；若用它，只应在"当日候选 + 持仓 + 待卖"子集上建模。**

### 3.4 声明式界面配置：可编排但难以自然映射

- 能做的：`addstrategy(Klass, **kwargs)` 接受任意关键字参数，由外部装配器把 JSON 翻译成参数；能写一个通用的 `ConfiguredStrategy` 类，把因子权重、阈值、持仓数、调仓频率、权重方案都做成 `params`，内部用字典逻辑解释。
- 难做的：① 每个因子、每个条件都必须预先写死为 Python 类或有分支的 if/else，无法在 JSON 里声明新算子；② 参数系统没有 schema、没有校验、没有"可选值"元数据；③ 它的自然编程模型是"每 bar 每标的的下单逻辑"，而第一期策略是"每日因子打分 → 排序 → 目标持仓 → 按调仓日换仓"，是批处理而非逐 bar 逐标的。
- 结论：**可编排但成本高、收益低**。策略表达模型（03）应独立设计，引擎只认"目标持仓/调仓指令"；Backtrader 的参数化思路可借鉴。

### 3.5 集成、兼容、维护、许可

- **FastAPI 集成**：纯 Python、进程内调用；同步阻塞，可放线程池/进程池；每次回测新建 Cerebro 即可隔离（无全局单例）。不引入强制依赖（`requires_dist` 只有 `matplotlib` extra）。这部分不是障碍。
- **Python 版本**：PyPI 元数据 `requires_python` 为空、classifier 只到 3.7；实测 Python 3.13.14 + pandas 3.1.2 + numpy 2.6.0 下基础链路（CSV/Pandas 数据、SMA/CrossOver、市价单、佣金、SharpeRatio/DrawDown/TradeAnalyzer/TimeReturn/SQN）全部通过；matplotlib 绘图、IB/Oanda 未测。
- **维护**：原仓库最后提交 2023-04-19（`Version 1.9.78.123`）；2023 年的 1.9.77 / 1.9.78 两个版本只含少量模拟订单 bug 修复与 matplotlib 3.7 兼容等改动。2023-04 之后无提交。
- **许可**：GPLv3+。个人自用、不对外分发无实际影响；若将来把含 Backtrader 的代码随产品分发或提供修改版，需要按 GPL 处理（是否构成"分发"按部署形态判断，非法律意见）。

---

## 4. 维护与生态现状

| 项目 | 最新版本 / 最近活动 | 许可 | Python | 备注 |
|---|---|---|---|---|
| **backtrader**（mementum，原版） | 1.9.78.123，2023-04-19；最后提交 2023-04-19 | GPLv3+ | README 称 ≥3.2；classifier 到 3.7 | 纯 Python；停更约 3 年半 |
| **backtrader2**（GitHub fork） | 最后提交 2021-11-02 | GPLv3（继承） | 同原版 | 声明"先修 bug"，但已落后于原版 2023-04 的提交，基本休眠；PyPI 上的 `backtrader2` 包（1.9.76.123，2020-07-30）只是旧代码重传，不与 fork 同步 |
| vectorbt（开源版） | 1.2.3，2026-12-24 | Apache 2.0 + Commons Clause（fair-code，不可售卖以其为主的产品） | ≥3.11, <3.15 | NumPy/Numba 向量化，`Portfolio.from_signals` 组合层；并行、限价单、杠杆等在商业版 PRO |
| bt（pmorissette/bt） | 1.4.1 | MIT | ≥3.9 | 树形组合模型，按权重配置 + 再平衡，抽象最接近"定期调仓目标权重" |
| Backtesting.py | 0.6.6 | AGPL-3.0 | ≥3.9 | 单标的、轻量事件回测 |

（版本与许可为 2026-12-29 查询的 PyPI/GitHub 数据；来源见 §6。）

---

## 5. 对后续决策票的直接输入

### 5.1 给 04（回测引擎选型）

- **倾向：方案 C——自研最小日线组合级事件引擎，吸收 Backtrader 的分层与订单模型，不直接嵌入。**
- 理由（按权重）：① 防骗口径（05）里的 T+1、涨跌停、停牌、最低佣金/单边印花税/过户费、后复权收益 + 真实价成交，Backtrader 全部要自己重写；② 横截面选股是它的弱项（§1.2、§3.1），而这是我们的主场景；③ 全市场 5000 标的的性能/内存量级（§3.3）；④ GPLv3+ 与停更；⑤ 它的声明式配置能力对我们没有增量。
- 若仍考虑直接嵌入，最低改造清单：自定义 `CommInfoBase`（A 股费用）、自定义 Broker/filler（涨跌停/停牌/T+1/整手）、每只标的事件前对齐日历并补齐行（或仅对候选子集建 feed）、禁用 `coc/coo`、自写 Analyzer（换手/超额/基准/行业归因）。
- 引擎最小责任边界建议（可直接引用到 04 的输入/输出定义）：输入 = 策略版本快照 + 区间 + universe + 行情/因子；输出 = 净值、持仓明细、成交明细（含拒单/部分成交原因）、换手、交易统计、归因；事件粒度 = 交易日；每日一次"信号 → 目标持仓 → 与当前持仓差分 → 次日撮合"。

### 5.2 给 03（策略与组合的表达模型）

- **不要把策略表达建模成 Backtrader 的 Indicator/Line 对象树**。Backtrader 的指标是"逐 bar 的单序列计算"，我们的因子是"按日的横截面面板"；两者数据结构不同。
- 建议的契约：策略配置（选股域 + 前置过滤 + 因子及权重 + 条件 + 排序 + 持仓数量 + 调仓频率 + 权重方案）→ 编译为**每日目标持仓表（日期 → {代码: 目标权重}）**→ 交给引擎执行。策略表达与引擎解耦，底层是事件还是向量都可替换。
- 可吸收的元数据思路：每个因子/条件声明自己的 `lookback`（对应 Backtrader 的 minperiod）与可调参数及取值范围（Backtrader 缺 schema，我们补上）；"参数化 + 外部装配"的做法保留，但 schema 自己定并校验。

### 5.3 给 05（防骗回测硬约束）

- **时点**：Backtrader 默认"t 日收盘出信号 → t+1 日开盘成交"可作为行业默认行为佐证；`coc/coo` 在源码与文档里被明确定性为 cheating——建议 05 直接定为禁止（或至少回测报告必须标注）。
- **必须自建的硬约束**（Backtrader 均不提供，实测确认）：T+1 可卖数量；涨停买不进 / 跌停卖不出（判定字段与是否允许容差由 05 定）；停牌不可成交（`tradestatus=0`、volume 为空）；成交量约束（可参考 `FixedBarPerc` 的参与率上限思路，默认不能无条件全额成交）；费用（佣金含最低 5 元、卖出印花税、过户费、滑点）。
- **复权口径**：Backtrader 不认识复权——收益用后复权序列、成交与费用用真实价，是我们必须在引擎里显式实现的（与 P0 spec 一致）。
- **留痕**：借鉴 Backtrader 的订单状态（Partial / Canceled / Margin / Rejected / Expired）与 `created` / `executed` 双时点，要求"没成交"也进成交明细并给出原因（涨跌停、停牌、T+1、资金不足、部分成交）。
- **缺失**：Backtrader 没有换手率、基准超额、归因统计；05 若定这些指标，引擎需自带或从明细计算。

---

## 6. 来源

**官方 / 第一方**

- PyPI `backtrader` 项目页与 JSON 元数据：<https://pypi.org/project/backtrader/>、<https://pypi.org/pypi/backtrader/json>（版本 1.9.78.123，上传时间 2023-04-19，GPLv3+，classifiers 到 Python 3.7）
- GitHub 仓库与提交记录：<https://github.com/mementum/backtrader>、<https://api.github.com/repos/mementum/backtrader/commits>（最后提交 2023-04-19，`Version 1.9.78.123`）
- 官方文档：[Introduction](https://www.backtrader.com/docu/)、[Operating the platform](https://www.backtrader.com/docu/operating/)、[Broker](https://www.backtrader.com/docu/broker/)、[Commission Schemes](https://www.backtrader.com/docu/commission-schemes/commission-schemes/)、[Sizers](https://www.backtrader.com/docu/sizers/sizers/)、[Analyzers](https://www.backtrader.com/docu/analyzers/analyzers/)、[Observers and Statistics](https://www.backtrader.com/docu/observers-and-statistics/observers-and-statistics/)
- 1.9.78.123 源码（PyPI wheel；同 GitHub master）：
  - `backtrader/cerebro.py`（Cerebro 参数 274-294；`_runnext` 1498-1647；`_runonce` 1649-1704；`adddata/optstrategy/addstrategy` 752-921）
  - `backtrader/brokers/bbroker.py`（参数 81-242；Market/Close/Limit/Stop 撮合 853-992；滑点 994-1038；`next()` 1176-1220）
  - `backtrader/strategy.py`（`_getminperstatus` 268-272；`_oncepost` 292-318；`next_open` 280；`order_target_*` 1247-1376）
  - `backtrader/feed.py`（`_tick_fill` 358-367；`next` 400-435；`load` 471-540）
  - `backtrader/lineiterator.py`（`prenext`/`nextstart` 332-347）
  - `backtrader/linebuffer.py`（`array('d')` 111-114）
  - `backtrader/order.py`（ExecTypes/Status 244-255）
  - `backtrader/comminfo.py`（`CommInfoBase` 及 `_getcommission` 229-245）
  - `backtrader/fillers.py`（`FixedSize`/`FixedBarPerc`/`BarPointPerc`）
  - `backtrader/sizer.py`、`backtrader/sizers/`
- 本机实验（临时目录，不入库）：`probe1.py`（3 feed 对齐与 minperiod 门控）、`probe2.py`（默认/coc/order_target_percent 成交时点）、`probe5.py`（零量 bar、一字 bar、同 bar 买卖）、`probe6.py`（Python 3.13 + pandas 3.1.2 下 PandasData 与 5 个 analyzer）、`bench.py` / `mem.py`（500 feed 性能与内存）

**生态对比**

- backtrader2 fork：<https://github.com/backtrader2/backtrader>、<https://api.github.com/repos/backtrader2/backtrader/commits>（最后提交 2021-11-02）；PyPI `backtrader2`：<https://pypi.org/pypi/backtrader2/json>（1.9.76.123，2020-07-30）
- vectorbt：<https://pypi.org/project/vectorbt/>（1.2.3，2026-12-24）、<https://github.com/polakowo/vectorbt>（Apache 2.0 + Commons Clause）
- bt：<https://pypi.org/pypi/bt/json>（1.4.1，MIT，requires_python ≥3.9）
- Backtesting.py：<https://pypi.org/pypi/backtesting/json>（0.6.6，AGPL-3.0，requires_python ≥3.9）

**说明**

- 性能与内存数字为单机单次观察，不是基准测试结论；版本与许可信息以 2026-12-29 查询为准。
- 未覆盖：matplotlib 绘图、TA-Lib、IB/Oanda 实盘 store、与 FastAPI 的真实集成压测。
