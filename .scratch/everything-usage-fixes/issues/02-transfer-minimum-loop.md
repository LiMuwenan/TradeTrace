# 02: 转账最小闭环

**What to build:** 用户能记录一笔银证转账——选账户、选转入或转出、填金额与日期、可写备注——存进本地库，杀掉 App 重开还在，并在「银证转账」页看到按时间倒序的列表。这些钱不进入任何收益计算。

**Blocked by:** 01（同步版本守卫）

**Status:** done（2026-12-03；8 条达成，Android 真机走查未做，见「实施记录」）

- [x] 新增转账表与索引，表结构版本 +1；老库打开时自动补表且原有数据不丢
- [x] 领域层支持新增与读取转账；删除账户时该账户的转账一并软删除
- [x] 独立页能看到按时间倒序的转账列表，并能新增一笔
- [x] 金额必须大于 0、保留两位小数、上限 1 亿；日期默认今天，允许补录过去、不允许未来
- [x] 方向用分段控件表达，金额恒为正数，方向单独存储
- [x] 用同时含交易与转账的数据断言：收益、成本、建仓周期、做T 分摊的结果与只有交易时完全一致
- [x] 测试覆盖：读写、增量 diff、老库（版本落后）自动补表
- [x] `typecheck` 无报错，全部用例通过

**备注：** 本票只做「记一笔 + 看列表」。筛选、汇总、编辑删除、首页小卡都在 03。账户页不出现转账入口。

## 实施记录

- **表结构**：`transfers(id, account_id, direction, amount, date, note, created_at, updated_at, deleted_at, legacy_id)` + `idx_transfers_account_date`；`direction` 由库层 `CHECK (direction IN ('in','out'))` 兜住。`SCHEMA_VERSION` 1 → 2。**纯加表不写迁移分支**：`ensureSchema` 在版本落后时整段重跑 DDL，全是 `IF NOT EXISTS`，老库补齐新表、原数据一行不动；只有给已有表加列才需要 ALTER（01 号票留的那条风险，本票不触发）。
- **领域层**：`Transfer` / `TransferInput` / `TransferDirection` 落在 `types.ts`；`TradeState.transfers` 按 **可选集合** 处理（老版本写下的库与云端备份没有这个键，缺失即空数组），读取侧统一 `?? []`，`migrate.ts` 的 `normalizeV2` 也按「缺失即空」解析，并对金额 ≤ 0、方向非法、缺日期的脏行直接丢弃。`addTransfer` 走既有不可变路径；`deleteAccount` 级联写转账墓碑；`deleteStock` 不碰转账（转账只归属账户）。
- **存储层**：`mappers` / `load` / `persist` / `diff` 全部接入第五张表。删除顺序保持子表在前（`t_trades` → `transfers` → `transactions` → `stocks` → `accounts`），写入顺序父表在前（账户 → 股票 → 流水 → 做T → 转账）。`pruneMissing` 与 `countOrphans` 都把 transfers 算进去——写入路径关着外键，孤儿转账只能靠事后报数发现。
- **校验（新 seam）**：`src/data/transfer.ts` 三个纯函数——`parseTransferAmount`（正则只放正整数/最多两位小数，且 (0, 1 亿]）、`isTransferDateAllowed`（合法日期且不晚于今天）、方向文案。放 data 层而不是页面里，是为了能脱离 UI 单测。
- **页面**：`src/app/transfers.tsx` 独立页（倒序列表 + FAB + 空状态 + 「不计入收益」副标题）；`components/forms.tsx` 新增 `TransferForm`（账户 chip 单选 / 方向分段控件 / 金额 / 日期 + 「今天」/ 备注）。入口暂时放在首页「账户」区标题右侧的「银证转账」，等 03 做小卡时再收敛。
- **倒序口径**：`stats.ts` 新增 `sortTransfersDesc` / `transfersDesc`，日期倒序 → 同日按 `createdAt` → `id` 兜底，多次渲染顺序稳定。汇总三数留给 03，这里不提前算。
- **测试**：23 个文件 193 条用例全绿（本票新增 27 条：transfer 9、state 4、stats 3、diff 3、persist 3、schema 2、mappers 3）。防回归重点是「转账不进入收益」——把同一份混合数据的转账摘掉得到「只有交易」副本，逐项断言 `mergedProfit`、`accountProfit`、`stockProfit`、`stockSummary`、`stockCycleSummary`、`accountRows`、`tTradeDetails` 完全相等。
- **验证**：`npx tsc --noEmit` 0 error；`npx vitest run` 194/194 通过；`npx expo export -p android` 成功（1224 modules，2.9MB hbc）。
- **审查回补（code-review 双轴）**：库层给 `amount` 补 `CHECK (amount > 0)`（原先只有 `direction` 有 CHECK，绕过表单的写入能存 0/负数）；老库用例改成整份 `sampleState` 导入后断言五张表行数都不丢（原来只塞了一个账户）；倒序用例补上「同日期按 `createdAt` 兜底」的真实覆盖（原来两笔不同日期，那一支没跑到）；方向选项从 `data/transfer.ts` 移回 `forms.tsx`（label 是 UI 关注点，与既有 `TYPE_OPTIONS` 同层），顺手删掉仓库里并不存在的 eslint 抑制注释。
- **审查留下不动的两条**：`transfers.legacy_id` 列保留——`Transfer` 继承 `EntityMeta`，与其余四张表保持同一套映射与 diff 字段表；`normalizeTransfer` 只做结构校验（金额 > 0、方向合法、日期非空），不套「上限 1 亿 / 不许未来」——那两条是**表单输入规则**，写进读库路径会把云端备份里的大额或时钟偏差记录静默丢掉。
- **未做的验证**：Android 真机走查（本机无设备）。真机验收看三条：老库升级后转账页可用且原数据还在；未来日期被拦并有文案；杀掉 App 重开列表还在。
- **留给 03**：账户筛选、转入/转出/净额三数、编辑删除（含二次确认）、首页小卡与收益卡说明行；首页入口位置届时收敛到小卡。
