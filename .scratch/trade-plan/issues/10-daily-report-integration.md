# 10: 日报整合与推送文案

**What to build:** 日报真正容纳交易计划：日报数据有独立的 `planAlerts` 与 `holdingPlans` 字段；行动条顶部新增独立「计划提醒（N 条）」段（其后保留原「触发」「接近阈值」），超限未推送的计划提醒仍进行动条；观察条首行计数变为「计划 x / 触发 x / 接近 x」，并在均线到线与自选涨跌之间新增「持有中计划」段；同标的同日规则与计划都保留、不去重。日报详情页展示新增两段，页面与推送同源。

规格依据：`quant/docs/specs/2026-12-21-quant-trade-plan.md`（日报整合、API 契约 → 既有接口扩展、Web 页面与交互；User Stories 49–53、68）与 `.scratch/trade-plan/07-plan-alert-boundary.md`。

**Blocked by:** 06（波段计划每日求值与提醒投递）、07（持仓对账：快照匹配入场、收口与计划页对照）

**Status:** done

- [x] 日报内容新增 `planAlerts`（独立于 `triggers`）：当日全部计划提醒事件（无论是否推送成功、是否超限），每项含 `planId`、代码、名称、模板、动作（入场 / 离场）、触发依据 / 条件、关键价位或档位信息、持仓数据截至日期（无则空）、是否已推送；原有 `triggers` / `nearMisses` / 等字段结构保持兼容
- [x] 日报内容新增 `holdingPlans`：当前持有中计划（含网格运行态）每项含 `planId`、代码、名称、模板、入场日、成本、最新收盘、距止损 / 止盈线百分比（如适用）、是否已触发离场（待确认）、持仓数据截至日期与陈旧 / 未同步标记；无可展示数据时为空列表且不编造成本 / 盈亏
- [x] `report_messages` 行动条：出现条件改为 `triggers`、`nearMisses`、`planAlerts` 任一非空；顶部新增「计划提醒（N 条）」独立段，逐条含动作、代码名称、触发依据、关键价位、持仓数据截至日期；其后保留原「触发（N 条）」「接近阈值（N 条）」两段；计划不设「接近阈值」段
- [x] `report_messages` 观察条：首行计数为「计划 x / 触发 x / 接近 x」；段落顺序为均线到线 → 持有中计划 → 自选涨跌；每张持有中计划一行列出代码名称、入场日、成本、最新收盘、距止损 / 止盈线百分比、是否已触发离场（待确认）；无持有中计划时该段省略；从未同步标「尚未同步持仓」、超 7 天标「持仓数据截至 YYYY-MM-DD」
- [x] 计划与规则同日同标的均保留，不合并、不去重；超限未推送的计划提醒仍出现在行动条；现有字节预算、续发「（续）」、按段落 / 行切分、不删内容与行动条被跳过时观察条计数等行为不回归；逐条计划提醒的免责提示不受日报消息影响
- [x] 日报详情接口返回新增字段；日报详情页渲染独立的「计划提醒」段与「持有中计划」段，内容与推送同源；空段处理与陈旧 / 未同步标注正确
- [x] 测试：notify 纯函数测试（行动条出现条件与段落顺序、观察条计数与段落顺序、无计划时段落省略、字节预算与续发不回归、去重规则）；日报接口测试（字段结构与来源、超限计划提醒仍在 `planAlerts`）；页面人工截图验收落 `quant/docs/reports/2026-12-21-trade-plan-report/`
- [x] 全量后端测试与前端构建保持通过

## 备注（2026-12-21）

- 实现：新增 `quant/backend/app/services/report_plans.py` 组装 `planAlerts` / `holdingPlans`；`report.py` 写入独立字段并在列表接口附带 `planAlertCount` / `holdingPlanCount`；`notify.py` 扩展行动条「计划提醒」段、观察条计数与「持有中计划」段；Web `ReportDetailPage.vue`、`ReportsPage.vue` 展示新增段落与计数。
- 成本与新鲜度复用 `holdings_service.current_holdings`，止损/止盈口径复用 `plan_eval._initial_stop_at_entry` 与共享指标的后复权口径。
- 测试：新增 `tests/test_report_plans.py` 并扩展 `test_report_messages.py` / `test_reports_api.py`；相关后端测试 `99 + 40 + 28 passed`，全量后端测试 `711 passed`；前端构建通过；验收材料与 4 张截图在 `quant/docs/reports/2026-12-21-trade-plan-report/`。
