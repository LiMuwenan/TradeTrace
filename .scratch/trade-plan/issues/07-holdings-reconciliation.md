# 07: 持仓对账：快照匹配入场、收口与计划页对照

**What to build:** 持仓快照与交易计划真正对上：建计划时记录当时是否持有该代码；收到新快照并生效后，自动完成待入场计划的快照匹配入场、持有中计划的快照消失/新周期收口，并按规则区分手动来源与快照来源；自动收口只记计划事件、不推送、不占每日额度。计划详情页展示计划成本与 `everything` 真实持仓/成本的对照、快照新鲜度与各种提示，让使用者能核对计划与实盘。

规格依据：`quant/docs/specs/2026-12-21-quant-trade-plan.md`（计划生命周期与状态机、持仓快照接收（quant 侧）、API 契约 → 交易计划；User Stories 15–20、27、43–47）与 `.scratch/trade-plan/05-plan-lifecycle.md`、`07-plan-alert-boundary.md`。

**Blocked by:** 02（quant 接收持仓快照与读取）、05（交易计划 Web 页面与「加入计划」入口）

**Status:** done

- [x] 建计划时记录「建计划时是否已持有」：按当前持仓快照按代码合并后的 `shares > 0` 判定；从未同步过快照时记为未知
- [x] 快照匹配入场：建计划时未持有 → 之后首次收到的快照里出现该代码且 `cycleStartDate` 不早于建计划日 → 自动转持有中，入场日 = `cycleStartDate`，来源 `snapshot`；转状态记入 `plan_event`（不推送）
- [x] 手动兜底：建计划时已持有或从未同步过持仓 → 不自动匹配入场，计划详情返回「请确认是否已入场」提示，等待手动确认；手动确认入场/离场随时可用、不依赖快照
- [x] 快照消失自动收口：仅入场来源为 `snapshot` 的持有中**波段**计划，在快照里该代码消失时自动转已离场（`snapshot`）；`manual` 来源计划即使快照里从未出现该代码也不自动收口，只在详情返回「快照中未找到该持仓，请手动确认离场」提示；网格模板不适用消失收口（按模板类别留分支，网格规则在 08/09 号票落地）
- [x] 新周期收口：快照里该代码仍在、`shares > 0`，但 `cycleStartDate` 晚于计划记录的入场日 / 原周期起始日 → 旧计划自动转已离场（原因 `newCycle`）；不自动为新周期建计划
- [x] 数量变化：快照里 `shares` 增减但仍 > 0、做T → 计划保持持有中、入场日不变
- [x] 手动确认离场优先于快照：状态单调不回退，快照仍显示持有时详情返回差异提示，不再自动改状态
- [x] 自动收口不产生即时推送、不占每日推送额度，只记 `plan_event`，并能在计划页事件历史与日报「持有中计划」段体现
- [x] 计划详情 API 增加持仓对照与状态：合并后的真实股数、真实成本 `avgCost` / `cycleCost`、`cycleStartDate`、快照 `generatedAt` / 陈旧 / 从未同步、是否快照中缺失与差异提示；计划页展示成本对照与这些提示（含「持仓数据截至 YYYY-MM-DD」）
- [x] 测试：HTTP 级覆盖未持有快照自动入场、已持有/未同步不自动入场、手动来源不因缺失收口、snapshot 来源波段消失收口、`newCycle`、shares 变动/做T 保持、手动离场优先、自动收口无推送且不占额度、详情对照与提示字段
- [x] 全量后端测试与前端构建保持通过；计划页新增展示按既有惯例人工截图验收

## 备注（2026-12-21）

- 后端：`quant/backend/app/services/plans.py` 新增 `reconcile_with_snapshot(settings, trade_date=None)`；`create_plan` 读取当前快照合并持仓写入 `was_held`（1/0/NULL）；`app/services/holdings.py` 的 `receive_snapshot` 仅在 `outcome=accepted` 时调用对账；`plan_store.insert_plan` 写入 `was_held`。
- 对账规则：对账前先跑待入场到期检查（超过 10 个交易日的计划先转已失效，不能被快照误匹配入场）；仅 `was_held=0` 的待入场计划可在新快照里按 `cycleStartDate >= created_date` 自动匹配入场（`entry_source=snapshot`，事件 `entry_confirm` 载荷 `{entryDate, source:"snapshot"}`）；持有中代码仍在且 `cycleStartDate > entry_date/created_date` → 离场 `newCycle`；代码消失仅 `entry_source=snapshot` 的波段模板计划 → 离场 `snapshot`（网格分支不自动收口，也不出缺失提示）；`shares` 变动保持持有；手动离场后的终态不因快照回退。自动状态变更只写 `plan_event`（`auto_exit`），不写 `notification_log`、不占额度、不建新计划。
- 详情 API：`GET /plans/{id}` 新增 `holdings` 对象（`synced` / `generatedAt` / `storedAt` / `asOf` / `stale` / `inSnapshot` / `shares` / `avgCost` / `cycleCost` / `cycleStartDate` / `accounts`）与 `hints` 字符串数组（「请确认是否已入场」「尚未同步持仓」「持仓数据截至 YYYY-MM-DD」「快照中未找到该持仓，请手动确认离场」「已手动确认离场，但持仓快照仍显示持有该标的，请核对」）。`asOf` 为快照 `generatedAt` 按配置时区换算的日期。
- 前端：`quant/web/src/components/PlanDetailPage.vue` 新增「持仓对照」卡片（快照状态正常/陈旧/尚未同步、计划入场日与状态 vs 真实股数/均价/周期净投入/周期起始日/截至日期、分账户明细、陈旧与未同步提示）；`quant/web/src/lib/plans.js` 调整自动离场事件摘要与状态原因文案。
- 测试：新增 `quant/backend/tests/test_plan_holdings_reconciliation.py`（覆盖本票全部 HTTP 级场景与网格分支）；同步更新 `test_plans_api.py` 从未同步详情提示断言。
- 人工截图验收：`quant/docs/reports/2026-12-21-trade-plan-holdings/`（8 张截图、`measurements-fresh.json`、`measurements-stale.json`、`shoot.mjs`、`README.md`），隔离临时目录验收，控制台无异常。
- 日报「持有中计划」段与计划提醒文案属 10 号票，本票只保证事件与详情字段就绪。
- 校验：后端全量 `pytest -q` 通过；前端 `npm run build` 通过。
