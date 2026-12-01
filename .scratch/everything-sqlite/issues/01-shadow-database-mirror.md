# 01: 影子建库 —— 把现有数据镜像进 SQLite，读取仍走 JSON

**What to build:** 在应用启动时于本地建立一个 SQLite 数据库，四张业务表（账户 / 股票 / 交易流水 / 做T关联）加一张 `meta` 表与现有 `TradeState` 一一对应；库为空且旧 JSON 存在时，在单个事务内把 JSON 全量导入。此后每次业务变更，把整份 state 全量 upsert 进库。

**这一票刻意不改读取路径**——`TradeState` 仍然从 JSON 加载，页面、统计、所有用户可见行为与改造前完全一致。它的价值在于：把 DDL、行映射、参数绑定、SQL 执行与测试底座这条完整路径先跑通并验证，同时保留「随时可以整个丢掉、用户毫无感知」的退路。

关键决策（理由见 ADR 0015）：

- 不启用 WAL，保持默认 rollback journal，保证单个 `.sqlite` 文件即完整真相。
- `dedupe_key` 只建普通索引，**不加 UNIQUE**：同日同价同量同费的两笔真实买入必然撞键，约束会让合法交易写不进去。
- 外键声明但不做级联；删除仍由应用层的墓碑负责。
- 导入阶段临时关闭外键，导入后做孤儿检查并计数告警，不删除、不阻塞启动。

来源：ADR `docs/adr/0015-everything-json-to-sqlite.md`、计划 `everything/docs/plans/2026-12-01-存储迁移-sqlite.md` 的数据模型与 Task 1/2/4 部分、调研 `.scratch/everything-sqlite/research/2026-12-01-expo-sdk58-api.md`。

**Blocked by:** None（can start immediately）

**Status:** done（2026-12-01；9 条达成，第 9 条的真机手测未做，见「逐条结果」）

## 验收标准（原文保留，不作改写）

- [x] 首次启动时库文件不存在则建表，`PRAGMA user_version` 置 1；重复启动不重复建表、不重复导入数据
- [x] 库为空且旧 JSON 存在时，在单个事务内按 账户 → 股票 → 流水 → 做T 的依赖顺序全量导入，同时写入 `meta`（deviceId / revision / updatedAt）
- [x] 导入阶段关闭外键；导入后检查 股票.accountId、流水.stockId、做T 两端交易 id 是否悬空，有孤儿则计数告警，不删除数据、不阻塞启动
- [x] 此后每次业务变更把整份 state 全量 upsert 进库，语句形如 `INSERT ... ON CONFLICT(id) DO UPDATE`，同一变更重复执行结果完全相同
- [x] 行映射往返无损：`fromRow(toRow(x))` 与 `x` 深度相等，覆盖 `sourceRef` 的 JSON 文本列、可选字段的 `NULL ↔ undefined`、`legacyId` 的 `number | null ↔ number | undefined`
- [x] `type` 与 `source` 有 CHECK 约束，非法取值被拒绝；`dedupe_key` 只有普通索引
- [x] 单测在 node 环境跑**真 SQL**，用 Node 内置 SQLite（需 `--experimental-sqlite`），不引入 native 模块依赖
- [x] 测试断言四张表的行数与 `TradeState` 对应数组长度一致，`meta.revision` 与 state 一致
- [ ] 读取路径零改动：`typecheck` 0 error，既有全部用例照旧通过，页面手测行为与改造前一致
- [x] `db` 访问被收在一个可注入的接口后面（生产用 `expo-sqlite`，测试用 Node 内置 SQLite），业务代码不直接 import 原生模块

## 逐条结果

| # | 结果 | 说明 |
|---|---|---|
| 1 | 达成 | `ensureSchema` 读 `PRAGMA user_version`，为 0 时执行 DDL 并置 1；`importIfEmpty` 以 `meta` 行是否存在为判据，重复调用返回 `null` 且不重写 |
| 2 | 达成 | 单事务按外键依赖顺序写入，`meta` 同事务落库 |
| 3 | 达成 | 导入前 `PRAGMA foreign_keys = OFF`（事务外切换），`finally` 恢复；`countOrphans` 统计三类悬空，`mirror.ts` 按总数选择告警文案 |
| 4 | 达成 | 四张表 + `meta` 各一条 `ON CONFLICT(id) DO UPDATE` 的幂等 upsert；测试验证重复写两次行数与内容不变 |
| 5 | 达成 | 每类实体都有往返用例，样例数据刻意覆盖 `time` / `sourceRef` / `expected*` / `note` / `dividend` / `legacyId` / `deletedAt` |
| 6 | 达成 | `type` / `source` 两条 CHECK 各有用例；`dedupe_key` 只有 `idx_tx_dedupe` 普通索引 |
| 7 | 达成 | `vitest.config.ts` 的 `poolOptions.forks.execArgv` 加 `--experimental-sqlite`；`node-adapter.ts` 只被测试引用 |
| 8 | 达成 | `persist.test.ts` 断言四表行数与三份 `meta` 字段 |
| 9 | **部分完成** | `typecheck` 0 error；17 个既有用例文件全部照旧通过（113 → 140 全绿）。**真机手测未做**——本环境无 Android 设备/模拟器，页面行为一致性只能由「读取路径一行未改」来保证，需在设备上补验 |
| 10 | 达成 | `Db` 接口在 `db/types.ts`；生产实现 `db/expo.ts`、测试实现 `db/node-adapter.ts`；`trade-context` 只引用 `db/mirror`，不直接 import `expo-sqlite` |

## 备注

**新增文件**

`src/data/db/` 下：`types.ts`（Db 接口）、`schema.ts`（DDL + user_version）、`mappers.ts`（行↔实体）、`persist.ts`（全量 upsert / 导入 / 孤儿统计）、`expo.ts`（生产适配器 + 单例）、`node-adapter.ts`（测试适配器）、`mirror.ts`（影子库接线）、`fixtures.ts`（测试样例）。测试：`schema.test.ts`、`mappers.test.ts`、`persist.test.ts`。

**新依赖**：`expo-sqlite@58.0.18`（`npx expo install` 安装，config plugin 被自动写入 `app.json`）。

**实现时补的三个判断（其中一个是被 review 抓出来的真 bug）**

1. **`ON CONFLICT DO UPDATE` 会重新校验外键——这是真 bug，已复现并修**。孤儿行导入时靠关外键放行，但之后每次全量重写都在 UPDATE 路径上触发 `FOREIGN KEY constraint failed`（**值没变也报错**，已用 `node:sqlite` 实测确认），异常被 `mirror.ts` 的 catch 吞掉，影子库从此永久停摆——恰好违背票面「不阻塞」的要求。修法是把全量写入同样放进「关外键」区间，并补了回归用例。代价：写入路径失去外键兜底，改由导入时的 `countOrphans` 报数；票 03 改成增量写后，未改动的孤儿行不再进 UPDATE，届时可恢复强制。
2. **空状态不写库，但建库照常**。旧 JSON 损坏时 `loadState` 返回空状态，若照写就会凭空产生 `meta` 行——等于伪造「已迁移」，让后续 fail-closed 保护失效。改成「建库建表总是执行（`user_version` 落到 1），但没有数据就不写」，既满足票面第 1 条又不伪造标记。墓碑机制保证「用户删光数据」不会让集合变空，判空是安全的。
3. **`Number(null) === 0`**，映射层原本会把缺失的价格静默变成 0。已改为显式拦 `null` / `''` 并报错，由用例守护。顺带把 `type` / `source` 的读回从断言改成显式窄化校验，脏数据报错而非静默变成任意字符串。

**代码组织上的两处收敛**：四类实体的公共尾部字段（`deletedAt` / `legacyId`）抽成 `applyOptionalFields`，避免每张表抄一遍；两个测试文件各自重复的「数行数 / 读 user_version」抽到 `test-helpers.ts`。

**顺带引入、留给 03 收口**：`mirror.ts` 里已有一条 promise 队列用于写入串行化。ticket 03 会把这套机制下沉到持久化层，届时删掉这里的临时版本。

**未验证**：真机上的首次导入、强杀重开、`expo-sqlite` 在 Expo Go 的可用性。这三项并入 07 做。
