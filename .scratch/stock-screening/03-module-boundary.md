---
id: 03
title: 选股是新模块还是扩展规则模块
status: done
type: grilling
blocked_by: [01, 02]
---

## Question

选股应该是一个新的 `screening` 模块，还是扩展现有 `rules` 模块？哪些内核复用，哪些必须分开？

## 前置（02 已关闭）

- 对外叫「股票筛选」，命中是当日状态；它不是规则、不是策略、不是预警。
- 加入自选（A）：只手动单只加入；加入后现有启用中的 `scope=watchlist` 规则自动覆盖，页面提示；`scope=single` 不变。

## Resolution（2026-11-28，用户确认）

- **后端**：新建 `app/services/screening.py`；`rules.py` / `rule_eval.py` 的预警编排不动，`alert_rule` / `rule_state_event` 不参与筛选。
- **共享内核**：把 `Signal`、`trading_bars`、`first_index`、`signal_at` 提取到 `app/services/signals.py`；`rule_eval` 保留同名再导出，现有调用方与测试不迁移。
- **数据读取**：在 `ParquetStore` 增加横截面/窗口读取方法；DuckDB SQL 只留在 storage 层，screening 不拼 SQL、不直接读 Parquet。
- **持久化**：v1 不新增表；四套方案定义在代码常量，参数随请求传入，结果不落库，最多按（交易日 + 方案 + 参数）做进程内缓存。
- **API/前端**：新 `app/api/screenings.py` + `/api/v1/screenings`；新 `ScreeningPage.vue` + `/screen`；加入自选由前端直接调用现有 `/watchlist`。
- **决策记录**：ADR [`0013-screening-separate-from-alert-rules.md`](../../docs/adr/0013-screening-separate-from-alert-rules.md)。

## 已知事实

- 现有规则：`alert_rule`（scope 为 `watchlist` 或 `single`）+ `rule_state_event`（`enter`/`exit` 边沿事件）；求值入口 `rule_eval.evaluate_day` 按规则遍历自选，逐只读 `ParquetStore.series`。
- `rule_eval.signal_at(rule, bars, index)` 是纯函数，输入规则与单只 bar 序列；`indicators.py` 里的均线/EMA/MACD 也是纯函数。
- `ParquetStore` 目前只有逐只 `series()`、`latest_bars()`，没有“某交易日全市场横截面”查询辅助。
- 规则页 `RulesPage.vue` 的心智是“对自选设提醒”，不是“从全市场找股票”。

## 需要决定

- 新 `app/services/screening.py` + `app/storage/screening_store.py`，还是把 `scope` 扩成 `market`？
- 复用哪些：`signal_at`、`indicators`、`trading_bars`、`ParquetStore`？是否把 `signal_at` 提升为共享内核，还是复制一份选股专用判定？
- 是否允许改 `alert_rule` / `rule_state_event`？如果选股不产生预警，是否完全不碰这两张表？
- 前端是否复用 `RulesPage` 的组件与表单，还是新页面独立组件？
- 选股结果要不要落库？如果要，落在 `meta.db` 还是按交易日另存？

## 交付

- 一个明确的模块边界图（service / storage / API / web 四层）。
- 推荐方案与代价；如果“新模块 vs 扩规则”属于难以逆转的取舍，补 ADR。
