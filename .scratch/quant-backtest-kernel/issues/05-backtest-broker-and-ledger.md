# 05: 回测撮合与账户账本核心（执行与留痕）

**Spec:** `quant/docs/specs/2026-12-30-quant-backtest-kernel.md`（Implementation Decisions §7 回测引擎四模块与交易模拟口径第 1–7、9 项；Testing Decisions 接缝 2 执行层）

**What to build:** 在独立的回测包内实现「目标持仓表 + 合成/真实区间行情 + 交易模拟参数 → 逐日账户快照与完整订单明细」的纯函数执行核心（撮合经纪与账户账本）。本模块只认目标持仓表、价格、股数与现金，不读策略表、不认识因子，也不连数据库。

**Blocked by:** None（can start immediately）

**Status:** ready-for-agent

- [ ] 输入接口接收：按日期升序的区间交易日列表（含每标的每日 `open, high, low, close, preclose, volume, tradestatus, isST` 与已对齐的复权因子 `back_factor` 或等效复权比例）、目标持仓表 `{信号日: {code: 目标权重}}` 或调用方预生成的执行日目标、交易模拟参数对象（`initialCapital, executionPrice, commissionBp, minCommission, transferFeeBp, stampDutySellBp, slippageBp, volumeParticipationCap`）。全程用 Decimal 或明确的精确舍入规则避免浮点金额尾差。
- [ ] 信号与执行时点：信号日 `t` 收盘算出的目标只在 `t` 之后第一个库内交易日 `t+1` 执行（`created_date=t`、`executed_date=t+1`）；执行基准价取参数 `executionPrice`（默认 `"open"`，可选 `"close"`）；**绝不出现 `created_date == executed_date` 的当日收盘成交**；最后一个信号日若无下一执行日则不生成订单，调用结果中统计 `unexecutedSignalsCount`。
- [ ] 双轨股数记账（除权净值不变性）：每个持仓同时维护真实名义股数 `shares` 与复权等效股数 `shares_adj`——每日开盘估值前 `shares_adj` 按当日对齐 `back_factor_t / 昨日 back_factor_{t−1}` 比例缩放（重算后因子）；当日收盘市值 `MV = shares_adj × close`（严格等于按 `preclose` 收益链增长的含分红再投市值）；买入成交 `q` 股时 `shares` 与 `shares_adj` 同时加 `q`，卖出时同时减 `q`；现金只按真实价成交额与费用增减，账户现金不产生利息。
- [ ] 调仓顺序与资金约束（每个执行日先卖后买）：
  - 卖出集合：不在新目标池或目标权重为 0 的全部可卖股数、保留但当前权重超目标的减配差额；ST 强制卖单优先级最高；
  - 买入集合：目标市值减当前市值的缺口按目标权重计算计划买入金额；若计划买入总额加估算费用超过可用现金，按可用现金/(计划金额+估算费用) 比例缩放所有计划买入金额（一次定死）；再按 **100 股整手向下取整**；
  - 容量截断或其他原因导致买单少买/没买成时，**剩余现金不二次挪用追加给其他标的**（当日留现金，下一调仓日重新对齐）；普通未成交目标**不跨日自动补单**；只有 ST 强平单按专门规则续挂。
- [ ] 可成交性硬约束（不满足记入 `status` 与 `reason`，不静默跳过也不假成交）：
  - 停牌：`tradestatus != 1` 或成交量为空/0 → 买卖都拒单，`reason="suspended"`，原持仓保留；
  - 涨跌停：按成交价基准相对当日 `preclose` 涨跌幅 `chg` 判断，`chg ≥ limitPct − 0.0005` 买拒单 `limit_up`，`chg ≤ −(limitPct − 0.0005)` 卖拒单 `limit_down`；`limitPct` 按代码前缀 `sh.68`/`sz.30` 为 20%、北交所 30%、其余 10%（容差 0.05 个百分点与现有筛选常量一致）；盘中触板不挡开盘价成交；`preclose` 无效时保守拒单；
  - T+1：维护 `sellable_shares`（当日开盘前已持有可卖股数），卖出股数受 `sellable_shares` 上限约束，被限至 0 时拒单 `reason="t_plus_one"`，部分削减时成交可卖部分并标 `partial`；
  - 成交容量：单笔成交股数 ≤ 当日总成交量 × `volumeParticipationCap`（默认 0.10，0.01~0.30），超出部分向下取整到 100 股成交，记 `partial` 与 `reason="capacity_limit"`（若截断后为 0 则 `rejected`）；
  - 整手/资金不足：买单目标金额或取整后不足 100 股且未成交时记 `rejected`（`reason` 区分 `lot_rounding`（目标金额不足一手）或 `insufficient_cash`（有现金但不够计划/一手））。
- [ ] 持有变 ST 强制清仓状态机：每日（含非调仓日）收盘后扫描持仓，当日 `isST == 1` 的标的加入组合的强平集合 `forcedExitCodes`；自下一交易日起每日对该集合中仍在持仓的标的生成强制卖单（`force_sell=1`），直至卖光移除集合；卖单仍受停牌/开盘跌停/T+1 约束，未成交部分下一交易日继续挂卖；在 `forcedExitCodes` 中的标的**任何正常调仓买单目标强制视为 0、绝不买入**（全部清仓且不在 ST 后在下一正常调仓信号日才允许重新入选）；`forcedExitCodes` 随逐日行情由执行核心内部推导维护，测试覆盖「次日跌停顺延 + 期间调仓不买入」全过程。
- [ ] 滑点与费用：买价 `min(max(execBase×(1+slippageRate), dayLow), dayHigh)`、卖价 `min(max(execBase×(1−slippageRate), dayLow), dayHigh)`；按**目标订单级最终成交股数一次**计算费用（不按碎笔重复收最低佣金）：成交额 `turnover = 成交价 × 成交股数`，佣金 `max(turnover×commissionBp/10000, minCommission)`、印花税（仅卖出）`turnover×stampDutySellBp/10000`、过户费 `turnover×transferFeeBp/10000`，各项分别四舍五入到 0.01 元再相加；默认参数严格为 `commissionBp=0.8, minCommission=0, transferFeeBp=0, stampDutySellBp=5, slippageBp=10`。
- [ ] 输出逐日收盘快照序列（日期、总权益、现金、总市值、持仓数、当日持仓明细数组 `{code, shares, price, marketValue, weight}`）与订单明细列表（`created_date, executed_date, code, side, requested_shares, filled_shares, price`（未成交 None）、`gross_amount`、`commission, stamp_duty, transfer_fee, status`（`filled`/`partial`/`rejected`）、`reason, target_weight, force_sell`）；仅 `requested_shares > 0` 的主动买卖委托入订单列表。
- [ ] 接缝 2 执行层手算测试全过：时点与禁当日成交、整手取整与零股清仓、先卖后买与现金缩放后不因截断二次挪用、开盘涨停 9.96%/9.95% 边界与创业板 20% 限幅、开盘跌停拒卖、停牌拒单持仓保留、T+1 限制、容量截断部分成交、默认费率与最低佣金改为 5 元时按订单只收一次、滑点夹在 high/low、10 送 10/分红日账户总权益日收益严格等于 `close/preclose−1`（误差 <1e−9）无假跳空、ST 强平在跌停顺延与期间禁买回、期末未执行信号计数。测试全部用合成内存行情，不触网不读库。
