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

**Status:** ready-for-agent

- [ ] 首次启动时库文件不存在则建表，`PRAGMA user_version` 置 1；重复启动不重复建表、不重复导入数据
- [ ] 库为空且旧 JSON 存在时，在单个事务内按 账户 → 股票 → 流水 → 做T 的依赖顺序全量导入，同时写入 `meta`（deviceId / revision / updatedAt）
- [ ] 导入阶段关闭外键；导入后检查 股票.accountId、流水.stockId、做T 两端交易 id 是否悬空，有孤儿则计数告警，不删除数据、不阻塞启动
- [ ] 此后每次业务变更把整份 state 全量 upsert 进库，语句形如 `INSERT ... ON CONFLICT(id) DO UPDATE`，同一变更重复执行结果完全相同
- [ ] 行映射往返无损：`fromRow(toRow(x))` 与 `x` 深度相等，覆盖 `sourceRef` 的 JSON 文本列、可选字段的 `NULL ↔ undefined`、`legacyId` 的 `number | null ↔ number | undefined`
- [ ] `type` 与 `source` 有 CHECK 约束，非法取值被拒绝；`dedupe_key` 只有普通索引
- [ ] 单测在 node 环境跑**真 SQL**，用 Node 内置 SQLite（需 `--experimental-sqlite`），不引入 native 模块依赖
- [ ] 测试断言四张表的行数与 `TradeState` 对应数组长度一致，`meta.revision` 与 state 一致
- [ ] 读取路径零改动：`typecheck` 0 error，既有全部用例照旧通过，页面手测行为与改造前一致
- [ ] `db` 访问被收在一个可注入的接口后面（生产用 `expo-sqlite`，测试用 Node 内置 SQLite），业务代码不直接 import 原生模块
