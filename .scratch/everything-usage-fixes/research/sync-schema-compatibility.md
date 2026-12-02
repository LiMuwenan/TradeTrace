# 新增转账表后的库版本与同步兼容

> 调研对象：`everything/`（只读，未改动任何代码）。
> 结论均对应到具体文件与行号；凡代码里查不到的，标注「未找到」，不做推断补全。

## 结论（先看这五条）

1. **加表不需要写迁移分支。** `ensureSchema` 在 `user_version < SCHEMA_VERSION` 时会把整段 DDL 重跑一遍，DDL 全部是 `CREATE TABLE IF NOT EXISTS`，所以老库打开时会自动补上新表，并把版本推到新值。只有「给已有表加列 / 改约束」才需要显式分支，而这类分支目前**不存在**。
2. **`isSchemaCompatible` 是严格相等**，双向都拒（`remote > local` 和 `remote < local` 都返回 `false`）。后果不是「旧库能读」，而是「升级后的新 App 永远拉不下自己升级前的云端备份」。
3. **旧版本 App 遇到新库：本机打开时静默只读子集、下载时拒绝、上传时不做任何校验直接覆盖。** 「旧版本覆盖新库导致丢转账」的窗口**真实存在**，触发条件是旧设备点一次「上传到云端」——该按钮无二次确认、上传前不读云端。
4. **上传前没有任何版本比较**；`.bak` 只在一次 `move` 内有效，成功后立刻删除，**不能**当升级回滚点。
5. 升级后首次启动**不会**报「文件无法作为数据库打开」。真正发生的是：云端的 v1 库能被正常打开，随后被 schema 校验判死，提示「请先把两端 App 升级到同一版本」——单设备用户无法执行这句话，等价于云端备份在升级后不可访问。

---

## 1. `db/schema.ts`：建表与 `user_version`，老库如何补表

**结论：纯加表自动完成，无需显式迁移步骤；但注释里承诺的「迁移分支」在代码中并不存在。**

| 位置 | 内容 |
| --- | --- |
| `everything/src/data/db/schema.ts:3-4` | `SCHEMA_VERSION = 1`；注释写「加表/改列时 +1 并在 `ensureSchema` 里补迁移分支」 |
| `schema.ts:16-84` | `DDL` 常量，5 张表 + 索引，**每条都是 `IF NOT EXISTS`** |
| `schema.ts:86-89` | `readSchemaVersion` 读 `PRAGMA user_version`，空则按 0 |
| `schema.ts:95-100` | `ensureSchema`：`if (current >= SCHEMA_VERSION) return`（97）→ 否则 `execAsync(DDL)`（98）→ `PRAGMA user_version = SCHEMA_VERSION`（99） |

行为推论（逐条对应上面的代码）：

- **全新库**：`current = 0 < 1` → 跑全量 DDL → 版本置 1（`schema.test.ts:12-24` 覆盖）。
- **v1 老库升到 `SCHEMA_VERSION = 2`**：`current = 1 < 2` → 整段 DDL 重跑。已有 5 张表被 `IF NOT EXISTS` 跳过，只新建 `transfers` → 版本置 2。**这就是「补表」，不需要额外迁移代码。**
- **高版本库被低版本 App 打开**：`current >= SCHEMA_VERSION` 命中 97 行提前返回，**不降级、不改写版本号、不删表**。所以旧 App 打开新库本身是安全的（但看不看得见是另一回事，见 §3）。
- **未找到**：仓库里没有任何 `ALTER TABLE`。`schema.ts:3` 说的「补迁移分支」目前是空承诺。若转账只加表，不影响；若将来要给 `transactions` 加列，必须真的补一个分支。
- **注意**：`schema.ts:98` 的整段 DDL 是单次 `execAsync`，没有包事务。中途失败会留下「部分表已建、版本未推进」的状态，靠幂等在下一次启动重试——可接受，但升级时不要把新表的建表语句放在可能失败的语句之后。
- **`ensureSchema` 会被调用两次**：`db/expo.ts:47`（每次打开连接）与 `repository.ts:57`（`loadState`）。由于幂等，重复调用无副作用。

## 2. `sync-file.ts`：`isSchemaCompatible` 的判定条件

**结论：严格相等，双向都拒；没有任何「允许低版本读高版本」的余地。**

- `everything/src/data/sync-file.ts:35-37`：`return localVersion === remoteVersion`
- `sync-file.ts:29-34` 的注释把设计意图写死了：「不做向前兼容：跨版本的列差异会让读取直接错位，宁可报错让用户升级 App」
- `sync-file.ts:39-41`：`describeIncompatibleSchema` 生成「云端数据的表结构版本（x）与本机（y）不一致，请先把两端 App 升级到同一版本。」
- 该行为被测试固化：`src/data/sync.test.ts:79-84`，其中 `isSchemaCompatible(2, 1) === false`（82 行）。**只要把 `SCHEMA_VERSION` 提到 2，这条断言不会红（它用的是字面量），但 `isSchemaCompatible(SCHEMA_VERSION, remote)` 的真实行为会立刻变成「云端 v1 一律拒绝」。**
- 与之并列的 `compareRevision`（`sync-file.ts:11-15`）只看 `meta.revision`，与表结构版本是两条独立的线，互不校验。

## 3. 旧版本 App 下载到含 `transfers` 的新库会发生什么

**结论：不是「拒绝打开」，而是「静默读到一个没有转账的子集」；写入也不会破坏 `transfers` 行；但上传会把云端那份整体换成不含 `transfers` 的库。四条路径分开看：**

### 3.1 打开本机库 → 静默忽略新表，无任何提示

- `schema.ts:97` 提前返回，旧 App 不会改版本、不会删表。
- `src/data/db/load.ts:31-50`：`readTradeState` **不检查 `user_version`**，只 `SELECT` `accounts` / `stocks` / `transactions` / `t_trades`（35-38 行）并组装。
- 结果：`transfers` 里的行在文件里存在，但内存 state 里根本没有这个集合，界面表现为「没有转账记录」，**没有任何告警或降级提示**。

### 3.2 旧 App 写入 → 不会删掉 `transfers` 行

- `src/data/db/persist.ts:74`：`type SqlTable = 'accounts' | 'stocks' | 'transactions' | 't_trades'`，联合类型里没有新表。
- `persist.ts:49-72` 的 `applyChangeSet` 与 `persist.ts:127-140` 的 `pruneMissing` 只操作这 4 张表。
- 所以旧 App 在「已含 `transfers` 的文件」上做增删改，`transfers` 行原样留在磁盘上。**这一点是好消息：单机不会因旧 App 写库而丢转账。**

### 3.3 下载 → 直接拒绝

- `src/data/sync.ts:91-97`：`isSchemaCompatible(SCHEMA_VERSION=1, downloaded.schemaVersion=2)` → `false` → `discardPull` 删掉临时文件 → 返回「版本不一致，请先把两端 App 升级到同一版本」。
- 由此推出一个关键事实：**旧 App 的本地库永远拿不到 `transfers`**，因为唯一能把云端库搬进本机的通道就是 `preparePull`，而它被 91 行拦死。旧设备的本地库必然是 v1 且不含转账。

### 3.4 上传 → 无任何校验，直接覆盖云端（风险点）

- `src/data/sync.ts:55-71`：`pushToCloud` 只校验「配置齐全」（56）和「deviceId 存在」（57），然后 `uploadDatabaseFile`（59）。**没有读云端版本、没有读云端 revision。** 66-67 行的注释是自认的：「上传不读云端原来那份，因此不知道它当时的 revision」。
- `src/data/remote-file.ts:77-131`：`uploadDatabaseFile` 直接对本机文件 `PUT`（92 行），成功后唯一的校验是 `downloadDatabaseFile(..., 'verify')`（107）+ 字节长度（113）+ SHA-256（120）——校验的是「云端现在和本机一样」，**不校验「云端原来那份是什么表结构版本」**。
- 入口无二次确认：`src/app/settings.tsx:326-330` 的「上传到云端」按钮直接绑 `upload`（107 行调 `pushToCloud`）；只有下载有确认弹窗（`settings.tsx:362`）。
- 旧 App 本地库按 3.3 必然是 v1、不含 `transfers` → 一次点击就把云端的 v2 库替换成 v1 库，**云端转账数据被物理删除**。

### 3.5 「旧版本覆盖新库导致丢转账」的窗口：存在

| 条件 | 依据 |
| --- | --- |
| 旧设备本地库是 v1 且不含 `transfers` | `sync.ts:91` 拒绝了它下载新库（3.3） |
| 用户点一次「上传到云端」即执行 | `settings.tsx:326-330` 无二次确认 |
| 上传不检查云端版本 | `sync.ts:55-71`、`remote-file.ts:77-131`（3.4） |
| 覆盖后不可回滚 | `.bak` 在同一函数末尾被删（§4） |

**严重度**：多设备场景下，只要有一台还没升级的设备点过一次上传，窗口即触发；单设备场景下，用户在排查同步问题时最可能点的也正是这个按钮。

**可恢复性（重要修正）**：丢的是**云端**那份。只要升级过的设备本地库还在，再上传一次就能把转账补回云端。若升级设备重装/清数据，则永久丢失。

**一个反向的坑**：如果为了「升级后能拉旧备份」而放宽 `isSchemaCompatible`（允许 `remote < local`），上面这个窗口会**扩大**——新 App 会把被旧设备降级过的 v1 云端库当成「可用的旧版本」拉下来并 `adoptDatabaseFile` 覆盖本机，本机转账也随之消失。`describeRelation` 只会提示「云端是旧数据，下载会用旧数据覆盖本机」（`sync-file.ts:22-23`），用户很容易点「确认」。**所以「放宽下载兼容」与「补上传守卫」必须同一版落地。**

## 4. 上传前的版本比较与 `.bak` 回滚路径

**结论：上传前没有任何版本比较；`.bak` 不是回滚点，对新增表不构成保护。**

- 上传前比较：**未找到**。`sync.ts:55-71` 与 `remote-file.ts:77-131` 全文没有任何「先读云端再决定是否 PUT」的代码；唯一读云端发生在 PUT 之后（`remote-file.ts:107`）。`webdav.ts` 只实现了 `MKCOL`（59-72）与鉴权，**没有 PROPFIND**，所以目前也没有廉价的「取远端元数据」手段。
- `.bak` 生命周期（`src/data/db/store.ts:116-145`）：
  - 123-124：`target` = 正式库，`backup` = `tradetrace.db.bak`
  - 125：已存在的 `.bak` 先删掉（**上次的备份不会累积**）
  - 127：旧库 `move` 到 `.bak`
  - 129-130：删残留 `-journal`
  - 132-139：移入新文件，失败则 `.bak` 移回，抛错
  - **140：成功后立刻 `backup.delete()`**
  - 142-144：清空 `persisted` / `booting`，`bootstrapStore()` 重新加载
  → `.bak` 只覆盖一次 `move` 的时间窗，进程重启后不存在，**无法用来回滚一次错误的「升级覆盖」**。
- 换入旧库后是否会自动升级：会。`adoptDatabaseFile` → `bootstrapStore` → `getDatabase`（`store.ts:144`）→ `expo.ts:31-48` → `ensureSchema`（`expo.ts:47`）。纯加表场景下 v1 文件被换入后会被补上 `transfers` 并置 2 版本，安全。
- 但 `adoptDatabaseFile` **自己不校验版本**，版本校验全在 `sync.ts:91` 一处。若将来放开兼容又漏了方向判断，把 `remote > local` 的文件换进来，`ensureSchema` 会在 `schema.ts:97` 提前返回，`readTradeState` 只读到子集 → **静默半对数据**。这条路径必须保持拦截。

## 5. 云端旧库升级后首次启动，会不会报「文件无法作为数据库打开」

**结论：不会。该文案与版本号无关。**

- 「云端文件无法作为数据库打开」出自 `src/data/remote-file.ts:212`，触发条件是 `SQLite.openDatabaseAsync`（198 行）抛异常；另有 206 行「缺少版本信息」的独立分支（`meta` 行不存在）。
- `PRAGMA user_version` 的高低**不影响文件能否打开**；打开成功后 199-200 行照常读出 `schemaVersion`，206 行的判据是 `meta` 行（201-204）而不是版本号。
- 升级后首次启动的真实时序：
  1. 本机库打开 → `ensureSchema` 自动补表升到 2（§1），不涉及云端，不会报错。
  2. 云端仍是 v1。用户点「检查云端」→ `preparePull` 下载（`sync.ts:86`）→ `readRemoteDatabase` **正常打开**，读到 `schemaVersion = 1` → `sync.ts:91` 判 `isSchemaCompatible(2, 1) === false` → 删临时文件、返回「请先把两端 App 升级到同一版本」。
  3. 用户原地打转：只有一个设备，「两端」无处可升；想要数据只能点「上传」——而那正是 §3.5 里会覆盖云端的动作。
- 「无法作为数据库打开」在哪些场景真的会出现（与本票无关但同属该函数）：下载被截断 / 上传未真正落盘 / 远端同名路径放的不是本 App 的库 / 旧版 JSON 快照残留。这些属于既有风险，升级 schema 不会新增。

## 6. 升版必须配套的最小改动（供 spec 引用）

### 必须（缺一项就会丢数据或无法恢复）

1. **`schema.ts:4`** `SCHEMA_VERSION` 1 → 2；`schema.ts:16-84` 的 `DDL` 追加 `transfers`（`CREATE TABLE IF NOT EXISTS`，索引同样 `IF NOT EXISTS`）。纯加表**不需要**新的迁移分支。
2. **`sync-file.ts:35-37`** 改为方向性判定：`remote > local` → 拒绝；`remote === local` → 通过；`remote < local` → 通过（换入后由 `ensureSchema` 升级）。同步改 `sync-file.ts:29-34` 的注释与 `sync.test.ts:79-84` 的断言。
3. **`sync.ts:55-71` 上传前置守卫**：`PUT` 之前必须知道远端 `schemaVersion`，`remote > local` 时拒绝上传。当前没有廉价元数据接口（`webdav.ts` 无 PROPFIND，`未找到`），二选一在 spec 里定：
   - (a) `remote-file.ts` 增加 `TempPurpose = 'guard'`，上传前先 `downloadDatabaseFile` 读版本（多一次全量下载，改动最小、无新协议）；
   - (b) 另传一个小的 sidecar 版本文件（省带宽，但要多维护一份一致性与 `ensureFolders` 的目录创建）。
   **第 2 项和第 3 项必须同一版落地**，否则 §3.5 末尾描述的新窗口会比现状更糟。
4. **新表的读写接线**：`load.ts:31-50` 增加 `SELECT * FROM transfers`；`persist.ts:74` 的 `SqlTable` 联合、`persist.ts:128-133` 的 `pruneMissing` 计划、`applyChangeSet`（49-72）增加对应 upsert/删除；`test-helpers.ts:10` 的 `TestTable` 联合补 `'transfers'`。否则表建了也没人写。
5. **若把「转账」做成 `transactions.type` 的第四个取值**（而不是独立表）：`schema.ts:53` 的 `CHECK (type IN ('买入','卖出','股息'))` 与 `schema.test.ts:50-60`（断言 `'转账'` 被 CHECK 拒绝）必须一起改。本票选择独立表则这两处不动——这也是选独立表更省事的理由。

### 建议（不是硬要求，但直接决定事故可挽回程度）

6. **`store.ts:140` 不要立刻删 `.bak`**：改为「下次成功启动后再删」，才有对一次错误覆盖的持久回滚点。当前形态对升级零保护。
7. **`preparePull` 的失败文案要按方向区分**（`sync.ts:91-97`）：`remote > local` 才是「请升级 App」；`remote < local` 应是「云端是旧版本数据，下载后会被本机升级」，而不是让用户去升一个不存在的「另一端」。
8. 同步路径无自动触发，只有 `settings.tsx:107/130/158` 三处手动调用（已确认 `src/app` 下只有 `settings.tsx` 引用 sync）。这降低了窗口概率，但不改变结论——窗口就在用户最常点的那个按钮上。

## 附：核查过程中「未找到」的项

- `everything/docs/decisions/`：**不存在**。`schema.ts:9` 与执行文档引用的 ADR 实际在仓库根 `docs/adr/0015-everything-json-to-sqlite.md`。
- `schema.ts:3` 所说的「在 `ensureSchema` 里补迁移分支」：**代码中不存在**（全仓无 `ALTER TABLE`）。
- 上传前的远端版本/修订号比较：**不存在**（`sync.ts:55-71`、`remote-file.ts:77-131`）。
- WebDAV 元数据（PROPFIND/HEAD 读远端属性）：**未实现**（`webdav.ts` 只有鉴权与 `MKCOL`）。
