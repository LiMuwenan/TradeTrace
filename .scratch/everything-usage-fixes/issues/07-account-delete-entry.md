# 07: 账户删除入口

**What to build:** 用户在账户详情页就能删掉当前账户，不用先退回账户管理页去找那个小按钮。删除前能看清会影响多少股票和流水。

**Blocked by:** None（can start immediately）

**Status:** done（2026-12-03；6 条达成，真机/Expo Go 未验，见「实施记录」）

- [x] 账户详情页右上角有「⋯」菜单，其中一项是「删除账户」
- [x] 确认框写明「将连带删除 N 只股票、M 笔流水」，数字取当前账户的真实数量
- [x] 确认后账户被软删除，页面回到上一级，首页与账户管理页都不再显示它
- [x] 账户管理页原有的行内删除按钮保留，行为一致
- [x] 有流水的账户也能删，不要求先清空
- [x] `typecheck` 无报错，全部用例通过

**备注：** 只加入口与文案，不改删除语义（软删除 + 级联已存在）。

## 实施记录

- **入口位置**：账户详情页 `TopBar` 的 `right` 槽放一个 `IconButton glyph="···" label="账户操作"`，点开 `ActionSheet`，里面只有一项「删除账户」并标 `danger`。这与 `stock/[id].tsx` 里交易行的「···」→ `ActionSheet` 是同一套交互，用户在详情页不必退回账户管理页找那个行内小按钮。`TopBar` 本就有 `right?: ReactNode` 参数，无需改组件。
- **计数函数**：`accountDeleteImpact(state: TradeState, accountId: string): AccountDeleteImpact`，返回 `{ stockCount, transactionCount }`，落在 `src/data/state.ts`，紧挨 `deleteAccount`。口径与级联删除严格对齐：先圈出该账户下 `!deletedAt` 的股票 id 集合（`stockCount = 集合大小`），再数这些股票下 `!deletedAt` 的流水。**墓碑一律排除**——已删股票不占股票数，已删流水（活股票下的单笔墓碑）不占流水数，确认框不会把历史坟头算成人头。
- **确认与回退**：`ConfirmDialog` 文案为「确定删除账户「X」？将连带删除 N 只股票、M 笔流水。」，数字取自 `accountDeleteImpact`。确认后调用现有 `actions.removeAccount(accountId)`（即 state 层 `deleteAccount` 的软删除 + 级联），再 `goBack()` 回上一级；首页与账户管理页都按 `!deletedAt` 过滤，删除后不再显示。有流水的账户照删，不要求先清空。
- **复用的组件**：`TopBar`（右侧 `right`）、`IconButton`、`ActionSheet`、`ConfirmDialog`，全部来自 `components/ui.tsx`；页面未新增任何样式或魔法数字。计数在页面里只经 `useMemo` 调一次纯函数，JSX 不再算数。
- **账户管理页未动**：行内「删除」按钮原样保留，走的仍是同一个 `actions.removeAccount`，软删除与级联语义与详情页一致；它的确认文案保持原文「该账户下所有股票与交易记录将被一并删除」，因为票面只要求在详情页给出真实数量。
- **刻意不改的地方**：删除语义一行未动（软删除 + 级联已在 state 层实现）；表结构未动，`SCHEMA_VERSION` 未变（仍为 3），本票不触发任何库迁移。
- **验证**：`npx.cmd tsc --noEmit` 0 error；`npx.cmd vitest run` 25 个文件 238 条用例全绿（新增 3 条：空账户 0/0、只有墓碑不计数、多股票合计流水且排除已删流水与其它账户）；`npx.cmd expo export -p android` 构建成功（2.9MB hbc）。计数用例写在 `state.test.ts`，用相对路径 `./state` 引入，未用 `@/` 别名。
- **未做的验证**：真机 / Expo Go 上的实际点击走查（右上角「···」打开、菜单项、确认框数字、确认后是否回到上一级、首页与账户管理页是否已消失），本机无可用设备，与其它号票同样挂着。

## Review 修正（2026-12-03，合并入 main 后）

三票并行开发、合入 main 后对整体 diff 跑了双轴审查，本票相关修正：

- **删除后先回退再删**：原来先 `removeAccount` 再 `goBack`，`account` 会在一次渲染里变成 `undefined`，屏幕上可能闪一帧「账户不存在」。改成 `setPendingDeleteAccount(false)` → `goBack()` → `removeAccount`，页面直接退出，不再有中间态；删除动作仍由 Provider 的 action 完成，不依赖页面是否还挂在栈上。
