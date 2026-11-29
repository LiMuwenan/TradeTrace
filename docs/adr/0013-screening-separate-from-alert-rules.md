# 0013 股票筛选与预警规则分属两个模块

- 状态：已接受
- 日期：2026-11-28

## 背景

P1 要加「股票筛选」：对全市场做横截面过滤，按当日收盘状态产出候选列表，不推送。现有「规则」是另一件事：在自选范围内按交易日求值，只在「不满足 → 满足」的边沿产生预警并推送。

两者共享一部分数学（突破、回撤、量比、均线），但语义与数据模型完全不同：

- 规则有 `alert_rule.scope`（`watchlist` / `single`）与 `rule_state_event`（`enter` / `exit`、`replayed`、`pushed_at`、`read_at`），是持续增长的用户数据；
- 筛选是「某交易日、某方案、全市场」的一次性结果，按 02 号票的决定不落库、不留历史；
- 规则求值按「规则 × 标的」循环，筛选需要「某交易日全市场」的横截面与窗口数据；
- 规则会推送，筛选不推送；把筛选塞进规则，会逼 `rule_state_event` 同时承担「预警」和「每日命中」两种含义。

诱惑是给 `scope` 加一个 `market`，让规则引擎直接跑全市场。但这会把边沿触发、静默回放、推送上限、已读状态全部拖进一个它们不适用的场景。

## 决策

1. **新建 `app/services/screening.py`**，负责方案定义、条件编排、排序与结果组装；`rules.py`、`rule_eval.py` 的预警编排不动，`alert_rule` / `rule_state_event` 两张表不参与筛选。
2. **提取共享的纯信号内核**：把 `Signal`、`trading_bars`、`first_index`、`signal_at` 移到 `app/services/signals.py`，`rule_eval` 与 `screening` 都从这里 import；`rule_eval` 保留同名再导出，现有调用方与测试不迁移。选股与规则的判定口径必须同源，否则会出现「规则触发了，筛选没命中」。
3. **存储层独占全市场读取**：在 `ParquetStore` 增加横截面/窗口读取方法（如 `cross_section(date)` / `window_frame(end_date, lookback)`），DuckDB SQL 仍只存在于 storage 层；`screening` 只消费结构化数据，不拼 SQL、不直接读 Parquet。
4. **v1 不新增表**：四套方案定义在代码常量里，参数随请求传入，结果不落库；如需缓存，按（交易日 + 方案 + 参数）放进程内。自定义方案、选股历史都是后续需求，等出现再建表。
5. **API 与页面独立**：新 `app/api/screenings.py`，前缀 `/api/v1/screenings`；新 `ScreeningPage.vue` 与路由 `/screen`；复用 `AppShell` 与 UI 基础组件。“加入自选”由前端直接调用现有 `/watchlist`，筛选 API 不代理写自选。

## 备选方案

| 方案 | 未采用的原因 |
|---|---|
| 给 `alert_rule.scope` 加 `market`，复用规则引擎 | 边沿触发、回放、推送、已读全部不适用；`rule_state_event` 会被迫同时表示「预警」和「每日命中」，两种数据混在一张表里 |
| 新建 `ScreeningStore`，自己写 DuckDB SQL | storage 层出现第二套读 Parquet 的代码；改分区或列名要改两处，且筛选 service 无法用假数据单测 |
| 筛选逐只调用 `ParquetStore.series()` | 全市场 5000+ 只就是 5000+ 次查询，不能作为页面请求的实现 |
| v1 就建 `screening_scheme` / `screening_result` 表 | 02 已定只做当日快照、不留历史；提前建表是为不存在的需求付迁移成本 |
| 在 `RulesPage.vue` 加「选股」Tab | 规则页的心智是「对自选设提醒」，筛选是「从全市场找标的」；混在一页会让表单、列表、空态都变复杂 |
| 复制一份选股专用判定 | 两边口径会分叉，同一只股票出现「规则触发但筛选没命中」的解释成本，比一次小重构更贵 |

## 后果

- 两套编排、一个信号内核：以后改 `signal_at` 的窗口或比较口径，规则与筛选会同时受影响，必须用共享测试锁住。
- `rule_eval` 保留再导出意味着短时间内有两个 import 路径；这是为了避免一次性改所有调用方与测试，等新入口稳定后再清理。
- 筛选没有历史，所以「连续命中 N 日」「历史表现」都不在 v1；用户要跟踪持续性，把股票加入自选，由现有规则承担。
- `ParquetStore` 增加读取方法后，storage 仍是唯一知道 Parquet 分区与列名的地方；筛选 service 可以用 DataFrame fixture 单测。
- 页面与 API 独立，导航多一个入口；规则页不需要为筛选加条件分支。
- 全市场计算的性能目标、缓存失效策略仍未定，由 07 号票的 benchmark 决定。
