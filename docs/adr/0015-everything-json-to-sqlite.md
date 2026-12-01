# 0015 everything 的交易数据从 JSON 快照迁入 SQLite

- 状态：已接受
- 日期：2026-12-01
- 影响范围：仅 `everything/`（Expo / React Native 交易记录端），不涉及 `lianghua/`

## 背景

`everything/` 的全部领域数据（账户、股票、交易流水、做T关联）装在一个 TypeScript 接口 `TradeState` 里，序列化成**单个 JSON 字符串**存在 AsyncStorage 的 `tradetrace/state/v2` 键下。同一个对象同时承担三种身份：

| 身份 | 载体 | 代码位置 |
|---|---|---|
| 内存快照 | `useState<TradeState>` | `src/data/trade-context.tsx:35` |
| 落盘格式 | `JSON.stringify(整个 state)` | `src/data/storage.ts:45` |
| 同步协议 | `{app, version, exportedAt, state}` | `src/data/sync.ts:9-19` |

问题出在「每次改动都写整份」：`commit()` 里每完成一次业务变更（加一笔流水、改一个股票名）都会把四张表的全部内容重新序列化一次并整份覆写。一天 5 笔、十年约 1.8 万条流水时，这份 JSON 约 1.5 MB，写一次是「序列化 1.5 MB + 跨桥写盘」的量级，而实际变更只有一行。

第二个问题是可靠性：整份快照是一个不可分割的写入单元，没有事务、没有单条不牵连全库的能力；一份 JSON 损坏就是全部数据不可用（`repository.ts:48-58` 的处理方式是「宁可不写盘也不覆盖」，这是对的，但它是兜底而非解药）。

第三个问题来自 `everything/AGENTS.md:88-97` 的口径：所有派生统计（建仓周期、做T分摊、六项指标）都在 `stats.ts` 里对整份内存数组现算，页面每次渲染都重新扫描。这在数据量小时是优点（口径唯一、纯函数可测），但没有任何下推到存储层的余地。

同一仓库的 `quant/` 侧已经做过两次同类迁移（ADR-0007 触发态事件流、ADR-0011 自选清单），结论一致：**用户记录该进 SQLite**，可重建缓存留在文件里。

## 决策

1. **领域数据进 SQLite**：`accounts` / `stocks` / `transactions` / `t_trades` 四张业务表 1:1 映射现有类型，外加一张单行 `meta` 表存 `device_id` / `revision` / `updated_at`。表结构版本用 `PRAGMA user_version`，与业务元数据分两条演进线。
2. **内存里继续保留整份 `TradeState`**：启动时一次 `SELECT` 组装出完整快照，UI、`stats.ts` 的 17 个统计函数、6 个页面、113 个既有用例全部不改。只把「写盘」从「序列化整份」换成「对比前后两份 state、在一个事务里发增量 SQL」。
3. **墓碑保留**：`deleted_at` 列照旧，级联删除仍由 `state.ts` 应用层复刻。理由不是同步还需要它（见决策 4），而是这次的目标是换存储、不是重设计删除语义——`deletedAt` 在全仓库有 57 处引用，其中 `stats.ts` 17 处，为删一个字段去动统计口径的唯一权威实现，收益远小于风险。改为物理删除 + 外键级联列为后续独立任务。
4. **同步改为传数据库文件**：坚果云上不再放 JSON，改放 `.sqlite`。冲突靠「库内 `meta.revision` 比较 + 用户裁决」，放弃 `merge.ts` 的实体级并集合并。既然不再做跨设备实体合并，墓碑原本唯一的正当理由（防止另一台设备的旧副本复活已删数据）随之消失——这与决策 3 不矛盾：墓碑留着是为了不动 `stats.ts`，不是为了合并。
5. **不启用 WAL**：保持 SQLite 默认的 rollback journal。WAL 的收益是「读写不互相阻塞」，而决策 2 之下并发根本不存在（读全走内存，数据库只在 `commit` 瞬间被写），收益为零；代价却是「忘 `wal_checkpoint` 就上传了过期数据」这个真实陷阱。单文件即真相，直接拷贝上传、直接替换下载。
6. **移除 Web 端支持**：`app.json` 的 `web` 段、`package.json` 的 `web`/`export:web` 脚本与 `react-dom`/`react-native-web` 依赖一并删除，同步修改 `AGENTS.md` 第 3 条、交付验证第 3/5 条与 `README.md`。这么做是为了不做存储适配层：`repository` 直接对 SQLite 编程，不存在「哪个平台走哪条路径」的分叉。保留一个不再验证的 Web 构建目标只会让它在某次升级后悄悄坏掉。
7. **配置与缓存留在 AsyncStorage**：`sync-config`（含坚果云应用密码）、`market-config`、`market-cache`、`conflicts` 不搬。决定性理由：库文件会被整体上传到坚果云，把应用密码搬进库等于把密码传上云，直接违反 `AGENTS.md:105`。划分原则是「会被同步的进库，本机私有的留 AsyncStorage」。
8. **旧 JSON 一次性导入并改名保留**：库为空且 AsyncStorage 有旧数据时，单事务全量导入，成功后把键改名为 `tradetrace/state/v2.migrated`，永不删除。任何一步失败就回滚、不标记完成、下次启动重试，旧 JSON 始终完好。
9. **统计暂时仍是纯 TS 现算**：`stats.ts` 的函数签名保持 `TradeState` 入参不变，后续逐个把内部实现下沉为 SQL 聚合，页面零改动。不在这次一起做。

## 备选方案

| 方案 | 未采用的原因 |
|---|---|
| 继续用整份 JSON 快照 | 每次变更都序列化全量数据；无事务，单条写入失败会牵连整份快照 |
| SQLite 只做哑存储，每次仍全量重写 | 拿不到任何写入收益，还多一层序列化开销 |
| 去掉内存快照，全面改为按需异步查询 | 6 个页面的同步渲染全部要改成异步 + loading 态，`stats.ts` 17 个函数与 113 个用例大面积重写；1.8 万条流水的全量载入是几十毫秒量级，不构成瓶颈 |
| 保留 Web，做「SQLite / AsyncStorage」双实现适配层 | Web 端同样要维护一套领域语义；expo-sqlite 的 Web 是 alpha（需 Metro 支持 wasm + COEP/COOP 响应头），缺失即白屏，而交付验证只验构建成功、验不出白屏 |
| Web 端走 wa-sqlite 全端 SQLite | 同上，且静态托管必须配两个响应头才能跑，属于部署期的隐性依赖 |
| 同步继续传 JSON 快照 | 与「SQLite 是本地真相源」并存需要一层导出/导入转换，且导出的 JSON 会随表结构演进反复失配；用户明确选择传库文件 |
| 同步传 `.sqlite` + `ATTACH` 跨库合并 | 等于把 `merge.ts` 用 SQL 重写一遍，边界情况（墓碑、同戳、部分字段差异）比 JS 版更难测 |
| 启用 WAL | 决策 2 之下无并发读写，性能收益为零，却引入「上传前必须 checkpoint」的失败模式 |
| `dedupe_key` 加 UNIQUE 约束 | 该键由 `code\|date\|type\|shares\|price\|commission` 拼成，同日同价同量同费的两笔真实买入必然撞键，约束会让合法交易写不进去 |
| 迁移后删除旧 JSON | 迁移代码本身可能有 bug；只读备份通常仅几百 KB，是唯一能兜住这种情况的手段 |
| 新依赖 `better-sqlite3` 跑 SQL 单测 | Node 22.23 内置 `node:sqlite`（`--experimental-sqlite`）已足够，本项目在 Windows 上开发，避免原生模块编译风险 |

## 后果

**失去的能力**

- **多设备自动合并**：以前两台设备各改各的、下载时按实体 `updatedAt` 取新者胜；现在整库替换，两台都在改时必然有一方要手动放弃本地改动。`merge.ts`（6 个用例）整体删除，冲突日志的语义从「实体冲突」降级为「设备间覆盖记录」。
- **浏览器端**：Web 不再是交付目标，`npm run web` / `export:web` 消失。
- **手改数据修错**：以前可以直接编辑 AsyncStorage 里的 JSON 修正一条记录，现在得把库文件取出来用 `sqlite3` 命令。这也和 ADR-0011 的代价一致。

**新增的负担**

- 迁移代码要长期留在代码里：老用户的旧 JSON 可能在任何一次升级后的第一次启动时出现。
- 二进制上传下载的可行性必须先验证：现有 `webdav.ts` 是文本 PUT + GET 回读逐字节比对，改成二进制后回读比对需要换成长度 + 哈希。React Native 的网络层对二进制 body 的支持与 `expo-file-system` 的上传能力必须按 SDK 58 文档核实，不能凭记忆写。**（2026-12-01 已核实：`expo-file-system` 的 `File.upload()` 支持 `httpMethod: 'PUT'` 且默认 `uploadType: BINARY_CONTENT`，`File.digest('SHA-256')` 可直接对文件内容求哈希，本决策维持不变。详见 `.scratch/everything-sqlite/research/2026-12-01-expo-sdk58-api.md`。）**
- 增量写入的正确性依赖「不可变更新」这个前提：`state.ts` 里未变更的实体必须保持同一个对象引用（现在确实如此），否则 diff 会退化成全量比较。

**遗留风险**

- 历史数据可能含孤儿行（`stocks.account_id` 指向不存在的账户），外键约束会在导入时拒绝。迁移阶段临时关闭外键、导入后做一次孤儿检查并记录，不阻塞启动。
- `trade-context.tsx` 目前在 `setState` 的 updater 里做写盘副作用，React StrictMode 下会被调用两次。改用 `INSERT ... ON CONFLICT(id) DO UPDATE` 让持久化幂等，从而对重复调用免疫。
- 迁移到 SQLite 后，`replaceState`（同步下载后整体替换）不能再走 diff 持久化——那时内存 state 是从新库文件读出来的，回写会覆盖刚下载的内容。
