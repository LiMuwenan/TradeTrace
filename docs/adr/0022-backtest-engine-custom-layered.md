# 0022 回测引擎自研分层实现，不嵌入 Backtrader 或 vectorbt

- 状态：已接受
- 日期：2026-12-29
- 关联：`.scratch/quant-platform/`（01 Backtrader 调研、03 策略表达模型、04 引擎选型、05 防骗回测口径）；ADR 0004（分区行情存储）、ADR 0013（筛选与规则分家）

## 背景

平台要从日线股票筛选演进到「因子选股 → 组合级回测 → 界面动态调整策略」。已经定稿的上游约束：

- **L4 策略层输出目标持仓**：策略是六块声明式配置（股票池、打分因子、AND 过滤条件、Top N、调仓规则、持仓权重），编译为按调仓信号日组织的「目标持仓表」（`日期 → {代码: 权重}`）；策略本身不含费用、滑点、成交价等交易模拟参数。
- **L5 交易模拟口径非常具体（05 票）**：t 日收盘信号 → t+1 开盘成交（禁当日信号当日成交）；账户级逐笔（默认 10 万、100 股整手、先卖后买、未成交当日不跨日补单）；开盘涨停买不进/跌停卖不出、停牌不可成交、T+1、持有期变 ST 强制清仓、成交量参与率上限；万 0.8 全佣（最低 0、过户费 0）、卖出印花税 0.05%、滑点夹在当日 high/low 之间；持仓股数按 `back_factor` 比例调整。
- **运行环境**：用户本地使用 conda `lianghua` 环境（Python 3.13.18、pandas 3.1.1、numpy 2.5.5、duckdb 1.5.5），后端另有 `quant/backend/.venv`。

对 Backtrader 做了源码与本机实测调研（`.scratch/quant-platform/research/backtrader-capabilities.md`）：

- 它按单标的逐 bar 驱动，横截面排序/打分不是一等能力；多 feed 取最小日期门控，新上市标的会拖住整个策略；
- 实测一字板/零成交量 bar 照常成交，T+1、涨跌停、停牌、印花税、最低佣金、复权口径全部要自定义重写并关掉其默认假设；
- 500 feed × 500 bar 实测约 5.8s、线性外推全市场多年回测慢且内存大；
- 1.9.78.123 发布于 2023-04 后原作者停更，GPLv3+，官方只声明到 Python 3.7，在 pandas 3.x 环境存在兼容风险。

vectorbt 走矩阵计算，需引入 numba 编译链；对「部分成交、未成交留原仓、逐笔拒单原因与双时点留痕」的账户级模拟要写自定义订单数组，复杂度并不低。

## 决策

1. **自研分层引擎，新建 `quant/backend/app/backtest/`**：分四个模块——目标生成（`target.py`）、撮合与经纪（`broker.py`）、账户账本（`ledger.py`）、分析器（`analytics.py`）。不嵌入 Backtrader，不引入 vectorbt / numba；`pyproject.toml` 显式加入 `numpy` 并保证 pandas 3.1 兼容。
2. **唯一内部契约是目标持仓表**：撮合与账本只认目标持仓表、行情与费用参数，不认识因子。因此筛选、策略、乃至 `trade-plan` 的交易计划，只要能编译出目标持仓表，都复用同一套 broker / ledger / analytics，保证回测口径不会分叉。
3. **吸收 Backtrader 的抽象而非其框架**：订单状态机（Submitted/Partial/Filled/Canceled/Rejected）、`created_date` 与 `executed_date` 双时点留痕、拒单原因枚举、分析器插拔（「无成本对照」通过换参数重跑实现，不走特殊分支）；显式交易模拟口径与策略配置解耦，回测保存参数快照。
4. **存储读取收敛在 storage 层**：在 `ParquetStore` 增加按日期区间批量读取方法，DuckDB SQL 仍只在 storage 层；因子只在调仓信号日与预览日计算，配进程内有界 LRU 缓存。
5. **后台执行、结果落 `meta.db`**：回测后台线程执行、最多并发 2 个，`backtest_run` 记录状态与参数快照，逐日净值与持仓（`positions_json`）落 `backtest_daily`，订单落 `backtest_order`。

## 备选方案

| 方案 | 未采用的原因 |
|---|---|
| 嵌入 Backtrader 做回测内核 | 横截面选股需另写编排；05 硬约束全部重写并绕过其默认行为；全市场性能差；GPLv3、停更、pandas 3 / Python 3.13 兼容风险 |
| 自研扁平回测函数（打分、撮合、净值揉一起） | 交易计划或选股复用撮合口径时拆不开；无成本对照、样本内外统计容易写成分叉的特殊分支 |
| 引入 vectorbt | 引入 numba 重依赖链；逐笔部分成交/未成交留仓/拒单原因与声明式目标持仓映射复杂；对横截面矩阵速度的优势在本场景（只在调仓日打分、持仓仅 Top N）不明显 |

## 后果

- 交易成本、撮合与指标全部自己维护：好处是口径 100% 可控、与 05 硬约束和单测精确对齐；代价是必须用「除权净值不变性」「手算合成行情」等强测试防自身 bug。
- 与 `screening` 分离成两个模块：因子打分与筛选硬过滤的阈值口径若有共用，应放在共享的纯计算/配置处，避免两处各写一套。
- 需要显式处理 `lianghua`（pandas 3.1.1）与 `.venv`（pytest）的环境差异，实现时把测试依赖装齐或在统一环境跑 pytest。

## 实施记录 / 修订（2026-12-30，S1 交付后复盘）

实际落地的模块布局如下（四个职责不变，文件名与拆分按实现收敛，不改名代码）：

| ADR 原定模块 | 职责 | 实际实现 |
|---|---|---|
| `target.py` | 目标生成（策略配置 + 信号日横截面 → 目标持仓表） | `quant/backend/app/backtest/targets.py`（含策略配置校验 `strategy_config.py` 与因子/预处理内核 `factors.py`） |
| `broker.py` | 撮合经纪（可成交性、费用、滑点、订单状态机） | 与账户账本合并为 `quant/backend/app/backtest/engine.py`（单日执行循环里先卖后买、逐笔留痕，撮合与账本状态同处一个纯函数入口 `execute_day` / `run_backtest`） |
| `ledger.py` | 账户账本（双轨股数、现金、逐日收盘快照） | 同上，合并于 `engine.py`（`Holding` / `Portfolio` / `DailySnapshot`） |
| `analytics.py` | 分析统计（分段指标、FIFO 胜率、无成本对照） | `quant/backend/app/backtest/analytics.py` |

另有两个支撑纯计算模块：`quant/backend/app/backtest/adjust.py`（`preclose` 收益链与对齐 `back_factor` 重算）与 `quant/backend/app/backtest/strategy_config.py`（策略配置校验与默认值）。

「共用阈值」约束落地为纯常量模块 `quant/backend/app/services/thresholds.py`：`screening.py`、`backtest/factors.py`、`backtest/strategy_config.py` 共同引用 `MIN_BARS=60`、`MIN_AMOUNT=50_000_000`、`MIN_CLOSE=2` 与 `MIN_HISTORY_BARS`；涨跌停限幅与容差仍由 `quant/backend/app/services/limit_rules.py` 统一提供。
