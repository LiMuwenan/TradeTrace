# 03: everything 推送持仓快照端

**What to build:** `everything`（Expo App）按《持仓与成本同步协议 v1》生成并主动推送本地持仓快照。只在持仓内容可能变化时推：启动/回到前台若距上次成功推送后本地数据有变化则推一次；导入确认入库、手工增删改交易/做T、删除账户或股票、改账户名后落库防抖约 2 秒合并推送；设置页提供「立即同步持仓」按钮立即生成并推一份；失败只记录最近错误不循环重试、不清空 quant 已有快照，下一次触发点再推；重发同一份快照复用原 `snapshotId`。

规格依据：`docs/protocols/2026-12-20-持仓与成本同步协议.md`（§3–§5）与 `quant/docs/specs/2026-12-21-quant-trade-plan.md`（持仓快照接收、User Stories 21–22）。只在 `everything/` 内实现，复用设置页已有 `baseUrl`，不新增地址配置，不 import/读取 quant 源码或数据。

**Blocked by:** None（can start immediately；可与 02 并行，联调时依赖 quant 接收端）

**Status:** done

- [x] 快照生成按协议 §4.1：过滤软删除的账户、股票与流水；每 `(accountId, code)` 一条当前 `shares > 0` 的行；`shares`、`avgCost`、`cycleCost`、`cycleStartDate` 口径与 `everything` 现有统计一致（净现金流口径、做T 不影响股数与成本、手续费缺失按 0、同账户同代码多条历史记录先合并）；6 位裸码，`name` 非空
- [x] 缺代码持仓（`stocks.code` 为空串）不进 `holdings`，列入 `unmapped` 且原因 `missingCode`；不按名称反查代码
- [x] 请求字段完整：`schemaVersion: 1`、`snapshotId`（UUID v4，一次生成一个新值，网络重试复用原值）、`generatedAt`（UTC ISO 8601）、`dataRevision`（当前 `TradeState.revision`）、`holdings`（无持仓为 `[]`）、`unmapped`
- [x] 推送时机：启动/回前台仅在本地数据相对上次成功推送有变化时推；导入、交易/做T/账户/股票/账户名变更落库后约 2 秒防抖合并；设置页「立即同步持仓」无论有无变化立即推
- [x] 失败处理：记录最近错误与尝试时间并在设置页可见；不自动循环重试；不清空或改动 quant 已有快照；网络重发同一份快照复用同一 `snapshotId`；下一次触发点再推
- [x] 响应处理：`accepted` / `duplicate` / `stale` 都按成功处理（不重试），记录最近成功同步时间；`skipped` 非空只记录诊断
- [x] 单测覆盖：快照生成（多账户、清仓、做T、缺代码、合并同账户同代码）、`snapshotId` 复用、防抖合并、有变化才推/手动必推、失败记录不重试不清空
- [x] `everything` typecheck / 测试通过；未改动无关交易记录与做T行为
- [x] 与 02 联调验收：推送真实快照后 quant `GET /api/v1/holdings` 能读到一致的合并持仓、成本与周期起始日

## 备注（2026-12-21）

- 实现：`everything/src/data/stats.ts` 的 `CycleSummary` 增加 `cycleStartDate`；新增 `everything/src/data/holdings-snapshot.ts`（协议 §4.1 生成与合并公式）、`everything/src/data/holdings-sync.ts`（防抖、状态持久化、失败记录、`snapshotId` 复用）、`everything/src/data/api/holdings.ts` 与 `client.ts` 的 POST 支持；`trade-context.tsx` 接入启动/回前台与落库防抖触发；`settings.tsx` 新增「持仓同步」卡片与「立即同步持仓」按钮。
- 状态存于本机 AsyncStorage `tradetrace/holdings-sync/v1`；待发快照在请求前落盘，失败后下一次触发布复用原 `snapshotId`；本地数据变化或上次失败待重发时自动推送，否则跳过。失败只记录 `lastError` / `lastAttemptAt`，不设置重试定时器，不发送空快照。
- 规划与执行文档：`everything/docs/plans/2026-12-21-持仓快照推送.md`、`everything/docs/execution/2026-12-21-持仓快照推送.md`。
- 验证：`npm.cmd run typecheck` 0 error；`npm.cmd run test` 42 个测试文件 / 562 条用例全部通过；`npx.cmd expo export -p android` 导出成功；用真实生成快照对 quant `TestClient` 联调 `POST /api/v1/holdings/snapshot` → `GET /api/v1/holdings` 通过（跨账户同代码合并、成本与周期起始日、`unmapped` 一致，临时脚本与文件已删、未改动 quant 源码）。真机设置页 UI 实测未做（本机无 Android 设备）。
