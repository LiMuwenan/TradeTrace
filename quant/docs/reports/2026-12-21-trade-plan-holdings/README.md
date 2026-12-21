# 持仓对账与计划页对照：页面与企业口径取证（07 号票）

2026-12-21。生产构建（`npm run build` + FastAPI 托管 `web/dist`），1440×900 视口点交互、截图并读取 DOM/API 读数。
隔离临时 `meta.db` 与临时数据目录验收，未改动真实用户数据；`fresh` 与 `stale` 两种快照时点分两次运行（中间重置 meta.db 并重启后端）。

数据：`sh.600519` / `sh.600036` / `sz.000001` / `sz.000002` 构造持仓快照；`sh.600519` 用两个账户合并（100 股 @10 + 300 股 @4，
`avgCost = |ΣcycleCost| ÷ Σshares = |−1000+200| ÷ 400 = 2.0`，`cycleStartDate` 取最早）。
复现：`shoot.mjs fresh` / `shoot.mjs stale`（Chrome 调试端口 9334，后端 8138，均连隔离临时目录）。

## 验收结论

| 验收项 | 实测（`measurements-fresh.json` / `measurements-stale.json`） |
|---|---|
| 从未同步持仓 | 计划详情 `holdings.synced=false`、`shares/avgCost/cycleCost/cycleStartDate` 全为 `null`；提示「请确认是否已入场」「尚未同步持仓」；持仓对照卡片标「尚未同步」并说明不按 0 持仓推断 |
| 正常快照 + 跨账户合并 | 合并后 `shares=400`、`avgCost=2.0`、`cycleCost=-800.00`、`cycleStartDate=2026-12-20`、分账户两条明细；计划页「持仓对照」卡片正常显示并标「正常」 |
| 建计划时已持有/未同步的待入场 | `wasHeld` 为 `true` 或 `null` 时新快照不自动匹配入场；详情保留「请确认是否已入场」，手动确认入场仍可用 |
| 快照自动匹配入场 | 建计划时未持有（`wasHeld=false`）→ 新快照出现该代码且 `cycleStartDate >= 建档日` → 自动转「持有中」，`entryDate=2026-12-21`、`entrySource=snapshot`、`statusReason=snapshot`，事件「入场确认」载荷 `{entryDate, source: "snapshot"}`，`pushedAt=null` |
| 快照消失自动收口 | 仅 `entrySource=snapshot` 的持有中波段计划：新快照移除代码 → 转「已离场（snapshot）」，事件「自动离场 · 持仓快照中未找到该持仓」，无推送；网格模板分支不因消失结束（由单测覆盖） |
| 新周期收口 | 持有中计划手动入场日 2026-12-20，新快照 `cycleStartDate=2026-12-21` 更晚 → 旧计划转「已离场（newCycle）」，事件「自动离场 · 新周期开始 · 新周期起始 2026-12-21」，不自动建新计划 |
| 手动来源不因缺失收口 | 手动确认入场的 `sz.000001` 不在快照中，保持「持有中」，详情提示「快照中未找到该持仓，请手动确认离场」，`holdings.inSnapshot=false`、`shares=0` |
| 手动离场优先于快照 | 手动确认离场后快照仍显示持有，状态保持「已离场（manual）」不回退，详情提示「已手动确认离场，但持仓快照仍显示持有该标的，请核对」 |
| 快照陈旧（8 天） | 首次同步旧快照：`stale=true`、`asOf=2026-12-13`；详情提示「请确认是否已入场」「持仓数据截至 2026-12-13」，持仓对照卡片标「陈旧」并提示超过 7 天仍照常使用 |
| 无推送、不占额度 | 自动匹配入场与自动收口只写 `plan_event`，事件 `pushedAt` / `pushChannel` 为空，`notification_log` 0 行（HTTP 测试断言） |
| 控制台错误 | 两种模式 `Runtime.exceptionThrown` 均为空 |

## 截图

| 文件 | 内容 |
|---|---|
| `01-holdings-unsynced.png` | 从未同步持仓：提示「请确认是否已入场 / 尚未同步持仓」，持仓对照「尚未同步」 |
| `02-holdings-normal-pending.png` | 正常快照跨账户合并对照（400 股 / 均价 2.0000 / 净投入 -800.00 / 分账户明细） |
| `03-auto-entry-holding.png` | 快照自动匹配入场：持有中、来源「持仓快照自动匹配」、事件「入场确认」 |
| `04-auto-exit-snapshot.png` | 快照里代码消失：已离场（snapshot）、事件「自动离场 · 持仓快照中未找到该持仓」 |
| `05-auto-exit-new-cycle.png` | 新周期收口：已离场（newCycle）、事件「自动离场 · 新周期开始」与手动入场历史 |
| `06-manual-holding-missing.png` | 手动来源计划缺失于快照：仍持有中，提示「快照中未找到该持仓，请手动确认离场」 |
| `07-manual-exit-discrepancy.png` | 手动离场优先：已离场（manual），快照仍持有，提示差异 |
| `08-holdings-stale.png` | 陈旧快照：`asOf=2026-12-13`，提示「持仓数据截至 2026-12-13」与「陈旧」标注 |

## 实现口径备注

- 后端对账入口：`app.services.plans.reconcile_with_snapshot(settings, trade_date=None)`，在 `app.services.holdings.receive_snapshot` 仅 `outcome == accepted` 时立即调用；`duplicate` / `stale` 不改计划。
- 建计划时 `was_held`：按当前快照按代码合并后的 `shares > 0` 记 `1/0`；从未同步记 `NULL`。只有 `was_held=0` 的待入场计划可被快照自动匹配；`NULL` 或 `1` 只能手动确认入场。
- 详情新增字段：`holdings`（`synced`、`generatedAt`、`storedAt`、`asOf`、`stale`、`inSnapshot`、`shares`、`avgCost`、`cycleCost`、`cycleStartDate`、`accounts`）与 `hints`（字符串数组）。
- `hints` 覆盖：`请确认是否已入场`、`尚未同步持仓`、`持仓数据截至 YYYY-MM-DD`、`快照中未找到该持仓，请手动确认离场`、`已手动确认离场，但持仓快照仍显示持有该标的，请核对`。
- 自动收口只记 `plan_event`（`auto_exit`，`pushedAt` 为空），不调用通知出口、不写 `notification_log`、不占每日推送额度，也不写 `alert_rule` / `rule_state_event`。
- 网格计划不因快照消失自动收口：对账按模板类别分支，只有波段模板走消失收口（单测用临时 grid 模板验证）。
- 日报「持有中计划」段与计划提醒属 10 号票；本票保证事件与详情数据就绪。
