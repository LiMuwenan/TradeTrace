# 02: 切换真相源 —— 读库，JSON 只导入一次

**What to build:** 把 `TradeState` 的来源从 AsyncStorage 里的整份 JSON 切到 SQLite。启动时一次查询把四张表与 `meta` 组装成完整的 `TradeState`；旧 JSON 仅在库为空时被读取并导入一次，成功后改名保留、永不删除；JSON 的写路径关闭。

**这是用户第一次真正感知到这次改造的票**：升级后打开 App 数据必须完好，改一笔后强杀重开必须还在。

失败语义必须沿用现有做法（`repository` 里已确立的 fail-closed 原则）：旧 JSON 损坏、或版本号无法识别时，**返回空状态、不写库、不改名旧键**，把原始数据原封不动留给人工恢复，下次启动继续重试。宁可这一次打开是空的，也不能让一次错误的导入覆盖掉仍可抢救的数据。

「已迁移」的判据是 `meta` 行存在，与旧键是否存在无关——这样用户清空业务数据后，旧 JSON 不会被重新导入、不会让已删数据复活。

来源：ADR `docs/adr/0015-everything-json-to-sqlite.md` 决策 2 与 8、计划 `everything/docs/plans/2026-12-01-存储迁移-sqlite.md` 的「加载与首次迁移」一节。

**Blocked by:** 01（需要已建好的库、行映射与导入能力）

**Status:** done（2026-12-01；9 条达成，第 9 条的真机手测未做，见「逐条结果」）

## 验收标准（原文保留，不作改写）

- [x] 库非空时一次查询组装 `TradeState`，`schemaVersion` 由 `PRAGMA user_version` 填入，四张表按原顺序还原
- [x] 库为空 + 旧 JSON 正常 → 单事务导入 → 改名 `tradetrace/state/v2.migrated` → 以库为准返回
- [x] 旧 JSON 损坏或解析失败 → 返回空状态，**不写库、不改名**，并打印可定位的告警
- [x] 版本号无法识别（不是 1 也不是 2）→ 同上，fail-closed
- [x] v1 旧 JSON 仍能经既有归一逻辑转成 v2 后导入，`legacyId` 保留、六项指标不回归
- [x] 迁移中途任何一步失败 → 事务回滚、不写 `meta`、不改名旧键，下次启动可重试
- [x] `meta` 存在时完全忽略旧键，即使用户清空过业务数据也不会触发再次导入
- [x] JSON 写路径关闭：日常变更不再写 AsyncStorage
- [ ] 冷启动后各页面数据与改造前逐项一致；新增 / 编辑 / 删除一笔流水后强杀重开，数据仍在
- [x] 迁移分支有测试覆盖：正常导入、v1 导入、损坏不写、已迁移忽略旧键

## 逐条结果

| # | 结果 | 说明 |
|---|---|---|
| 1 | 达成（表述已纠正） | 一次 `SELECT` 组装，`ORDER BY rowid` 还原数组顺序。**但 `schemaVersion` 不能从 `PRAGMA user_version` 填**——前者是数据模型版本（v1 数字 ID → v2 UUID，恒为 2），后者是表结构版本（`SCHEMA_VERSION = 1`），两条独立的演进线。原条目把两者当成一回事，是计划写错了；已在计划文档里改正并注明 |
| 2 | 达成 | 导入成功后 `markLegacyMigrated` 把旧键内容复制到 `<key>.migrated` 再删原键（AsyncStorage 没有 rename） |
| 3 | 达成 | 损坏 → 返回空状态、库内无 `meta`、旧键原样保留，并打印可定位告警 |
| 4 | 达成 | `detectStateVersion` 返回 `null` 时同样 fail-closed |
| 5 | 达成 | v1 → `normalizeState` → 入库；用例断言 UUID 已替换数字 ID、`legacyId` 保留为 1 |
| 6 | 达成 | 事务回滚后不写 `meta`、不改名，下次启动重试。**补充行为**：导入失败时把内存里这份数据交给界面（见下方偏差说明） |
| 7 | 达成 | 判据是 `meta` 行；用例真的清空了四张业务表再重载，确认不会回头读旧键 |
| 8 | 达成 | `saveRawState` 已删除，`storage.ts` 只剩读旧键与改名两个职责 |
| 9 | **部分完成** | 单测覆盖了冷启动读库、二次启动不碰旧键；**真机强杀重开未做**——本环境无 Android 设备 |
| 10 | 达成 | `repository.test.ts` 11 条，用真 SQLite 覆盖正常导入 / v1 导入 / 损坏 / 未知版本 / 已迁移 / 降级 / 二次启动 |

## 备注

**结构变化**

- 新增 `db/load.ts`（`readStoredMeta` / `readTradeState`）、`db/store.ts`（`openStore` + 写入队列 + `commitTradeState`）。
- `db/mirror.ts` 删除——「影子」语义已经死了，它现在是唯一写入入口。
- `db/persist.ts` 的 `mirrorState` 改名 `writeTradeState`。
- `storage.ts` 重写：`loadRawState` → `loadLegacyRaw`（返回值多一个 `key`，用于改名），`saveRawState` 删除，新增 `markLegacyMigrated`。
- `repository.saveState` 删除；`loadState(db)` 接管「读库 / 迁移 / 降级」。
- `trade-context` 改为 `openStore()` → `loadState(db)`，写入统一走 `commitTradeState`。

**与票面的三处偏差（都是 review 后改的）**

1. **写盘副作用移出了 `setState` 的 updater**。原来 `commit` 在 updater 里调持久化，而 React 会重放或丢弃 updater（StrictMode 下必然重放），库里可能出现一份界面从未展示过的状态，`nowIso()` 也会取两次不同值。改成用 `useRef` 持有当前 state，在 updater 之外算出 next 再 `setState`。
2. **全量写补上了「删除 state 里已消失的行」**。原来只有 upsert，`replaceState`（同步下载后整体替换）会让整批实体凭空少掉，但库里旧行还在、下次读库又被读回来——「库是真相源」就不成立。现在在一个事务内先按子表→父表顺序清理多余行。
3. **导入失败时不返回空状态，而是把内存里那份数据交给界面**。回滚、不写 `meta`、不改名这三条都满足；差别只在界面显示什么。理由：让用户打开就看到空列表比显示数据更糟。代价明确记下——这一轮的改动同样写不进库（写库会失败），用户可能以为存了其实没存。

**新增已知风险（留给 07/retro）**

`commitTradeState` 写失败只 `console.warn`。SQLite 成为唯一真相源后，这意味着静默丢数据。现有行为与改造前的 `saveRawState` 一致（也是只 warn），但重要程度变了——需要决定是否给界面一个「保存失败」的提示。

**未验证**：真机冷启动迁移、强杀重开、Expo Go 里 `expo-sqlite` 的可用性。并入 07。
