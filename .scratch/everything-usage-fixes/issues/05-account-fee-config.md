# 05: 账户费率配置

**What to build:** 用户能在账户里配置自己的券商费率——买入组与卖出组各配佣金率、最低佣金、过户费开关、印花税开关（卖出组才有印花税），外加一个「佣金已含规费」开关。保存后重启还在，跟着同步走。

**Blocked by:** 01（同步版本守卫）

**Status:** done（2026-12-03；8 条达成，真机与 WebDAV 未验，见「实施记录」）

- [x] 账户可保存买入组与卖出组两组费率，字段为佣金率、最低佣金、过户费开关、印花税开关
- [x] 卖出组才有印花税开关；买入组不显示该字段
- [x] 有「佣金已含规费」开关，默认开启
- [x] 未配置的账户保持「无费率」状态，不写入任何默认值
- [x] 配置持久化：重启后仍在，通过同步传到另一台设备
- [x] 表结构版本再 +1，老库打开自动补表
- [x] 读写、增量 diff、老库补表的测试通过
- [x] `typecheck` 无报错，全部用例通过

**备注：** 配置入口就近放在账户相关页面即可，不新增导航层级。本票只做「存与改」，自动计算在 06。

## 实施记录

- **佣金率的单位定成「万分之」**：字段名 `commissionRateBp`（万 2.5 = 2.5，上限 30 即 0.3%），界面输入、落库、后续 06 的计算全程同一单位，不做「万 2.5 ↔ 0.025%」的中间换算。费率单位是这条链路上最容易错 100 倍的地方，单位写进字段名比写进注释可靠。
- **存储**：新增 `account_fees` 一张表；与 02 的 `transfers` 合并后，`user_version` 由 1 升到 3（两张新表同处一个版本）。纯加表，全部 `IF NOT EXISTS`，没有 `ALTER` 分支——这正是 spec 选择「单独建表而不是给 accounts 加列」的原因。布尔列存 0/1 并用 `CHECK (... IN (0,1))` 钉住取值域。
- **一对一靠 state 层保证**：`saveFeeConfig` 按 `accountId` 定位那一行，存在就改写（保留 `id` 与 `createdAt`），墓碑过的会被「复活」成同一行而不是再插一条；否则同账户会读出两份配置，谁生效全靠运气。`deleteAccount` 级联给费率写墓碑，账户没了不会留下还能算的配置。
- **读写、增量、清理三处都接入**：`load.ts` 读表、`persist.ts` 全量写入与 `applyChangeSet`、`pruneMissing`，删除顺序仍是子表先于父表。`diff.ts` 的字段表用 `Record<keyof AccountFeeConfig, true>`，嵌套的 `buy` / `sell` 走结构化比较，只改一个开关也能识别成 update。
- **脏数据不猜真假**：`requiredFlag` 遇到 0/1 之外的值直接抛错。费率的开关猜错会直接算错钱，宁可让这一行读不出来。
- **界面**：账户详情页汇总卡下方加一行「交易费率」摘要（未配置时写「未配置 · 点此设置买入与卖出费率」），点开是同一页的 Sheet，不新增导航层级。表单里买入组没有印花税字段（类型上 `AccountBuyFee` 就没有这个键），卖出组才有。未配置时**不预填**任何默认值，占位符里只写参考值「例如 2.5 / 例如 5」；最低佣金留空按 0 处理（不设最低），与「还没配过费率」区分开。
- **验证**（合并 02 之前）：`npx tsc --noEmit` 0 error；`npx vitest run` 23 个文件 202 条用例全绿（新增 33 条：费率纯函数 17、state 5、mappers 3、diff 2、persist 3、schema 3）；`npx expo export -p android` 构建成功（2.9MB hbc）。
- **未做的验证**：真机的「保存 → 杀进程重开 → 读数还在」，以及坚果云上传下载带费率配置的往返，本机无设备。同步本身不需要改代码：费率在同一个 `.sqlite` 文件里，跟着整库上传下载走。
- **并行施工与合并**：本票在独立 worktree（`F:/Project/TradeTrace-05`）上做，基线是只有 `user_version=1` 的 main；02 号票同时在主工作区把库推到 `2`（加 `transfers`）。两条分支各自都写了 `SCHEMA_VERSION = 2` 且 DDL 不同，合并时已按计划统一成 **3**：`ensureSchema` 的 DDL 里 `transfers` 与 `account_fees` 并存，`TradeState` 里两个集合都按可选集合处理（读取侧 `?? []`，与 02 的写法一致）。
- 合并后重新验证：`npx tsc --noEmit` 0 error；`npx vitest run` 24 个文件 227 条用例全绿；`npx expo export -p android` 构建成功。

## Review 修正（2026-12-03）

双轴审查（Standards / Spec）后改的地方：

- **一对一约束落到库层**：`account_fees.account_id` 改成唯一索引，并用「同账户插第二行必须被拒」的用例锁住。此前只有 `state.saveFeeConfig` 在应用层保证唯一，一条脏数据就能让 `activeFeeConfig` 悄悄只认其中一份。
- **表单移出页面**：`AccountFeeSheet` 放进 `components/forms.tsx`，账户页只留「交易费率」摘要行和一个 `visible` 开关。与「页面不堆表单、不用零散魔法数字」的约定对齐，`feeChevron` 的字号改用 `typography.title`、间距改用 `spacing.xs`。
- **固定费率集中一处**：0.001% / 0.05% / 0.00541% 收进 `fee-config.ts` 的常量，界面文案引用它们，06 的计算也复用同一份，避免两处各写一个百分比。
- **命名对称**：`AccountFeeSide` → `AccountBuyFee`，与 `AccountSellFee` 对应，读名字就知道哪一侧没有印花税。
- **文档归位**：新增 [ADR 0016](../../docs/adr/0016-everything-account-fees-table.md)（为什么单独建表而不是给 `accounts` 加列，并标注它补的是 0015 的表边界）；`GLOSSARY.md` 补佣金率、最低佣金、全佣/净佣、过户费、印花税、账户费率六条。
- **刻意没改的两处**，理由记在这里：
  - spec 说 `feeConfigs` 「按可选集合处理（读取时 `?? []`）」。实现里它是**必填数组**，在三个入口兜底：`createEmptyState`、`migrate.normalizeV2`（旧 JSON 一律 `[]`）、`load`（新表建好后读出来天然是数组）。字段可选会让 `state.feeConfigs` 在每个消费点都变成 `| undefined`，把兜底成本从入口摊到全部调用方；「老数据读得出来」这个目的已经达到。
  - 佣金率上限 30、最低佣金上限 100 万是输入校验，不在票面里。前者来自 `research/a-share-fee-rules.md` 的监管上限（0.3%），后者只是防手抖多打几位，两者都只在保存时报错、不写默认值。
