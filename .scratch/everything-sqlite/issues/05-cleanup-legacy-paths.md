# 05: 清理遗留 —— 删掉实体级合并与 JSON 写路径

**What to build:** 把 01–04 之后已经没有调用方的东西删干净，让代码里只剩一条真实路径。

要删或要收窄的：

- 实体级合并模块及其测试：整库替换之后它没有任何调用方，留着只会误导后来的读者以为还有合并这回事。
- AsyncStorage 里整份 state 的写路径：`storage` 只剩「读旧 JSON」与「改名标记已迁移」两个职责。
- 同步层里的 JSON 载荷序列化与解析。
- 冲突日志的类型与语义：从「实体的 `localUpdatedAt` / `remoteUpdatedAt` / winner」改为「设备间覆盖记录」。

这一票不改任何用户可见行为，纯粹是让代码与 ADR 0015 的决策对齐。做完之后，代码里不应再有第二条存储路径或第二套冲突模型。

来源：ADR `docs/adr/0015-everything-json-to-sqlite.md` 决策 4 与 8、`docs/adr/0011-watchlist-in-meta-db.md` 决策 4（同名思路的先例）。

**Blocked by:** 04（必须等同步真正切到库文件之后，合并逻辑才没有调用方）

**Status:** done（2026-12-01；7 条达成，第 8 条有偏差，见「逐条结果」）

## 验收标准（原文保留，不作改写）

- [x] 实体级合并模块与其测试文件删除
- [x] AsyncStorage 的整份 state 写路径删除，只保留读旧 JSON 与改名标记迁移
- [x] 同步层不再有 JSON 载荷的序列化与解析；云端文件路径指向 `.sqlite`
- [x] 冲突日志类型改为覆盖记录（覆盖方向、两侧 revision、时间），读取端同步适配，旧记录不导致崩溃
- [x] `typecheck` 0 error，无未使用变量/导入残留
- [x] 全仓库检索合并相关符号（实体合并函数、旧冲突类型）无残留
- [x] 全部用例通过；删除的用例数与新增数在提交信息里写明
- [ ] 领域层（`state` / `stats` / `migrate` / `types` 及其测试）未被改动，作为「统计口径与领域逻辑零回归」的证明

## 逐条结果

| # | 结果 | 说明 |
|---|---|---|
| 1 | 达成 | `merge.ts` + `merge.test.ts`（6 条用例）删除 |
| 2 | 达成 | 写路径在票 02 已删；本票把 `storage.ts` 改名为 `legacy-storage.ts`，名字才对得上「只剩只读与改名」 |
| 3 | 达成 | `sync.ts` 已无载荷序列化；`SYNC_FILE` 指向 `tradetrace.sqlite` |
| 4 | 达成（review 后补齐） | 覆盖记录补了 `direction: 'pull' \| 'push'`——原实现只有两侧 revision，无法区分「云端覆盖本机」和「本机覆盖云端」；同时**上传也补了记账**，之前 `pushToCloud` 覆盖云端却什么都不记。旧冲突日志不仅「不导致崩溃」，还在启动时被清掉（`dropLegacyConflictLog`） |
| 5 | 达成（并固化成编译期检查） | 清掉 `webdav.ts` 一个空导入后，把 `noUnusedLocals` / `noUnusedParameters` 写进 `tsconfig.json`——让「不保留未使用导入」这条从 review 时用眼睛找，变成编译器强制 |
| 6 | 达成 | `grep -rn "mergeState\|MergeConflict\|ConflictLogEntry\|appendConflictLog\|loadConflictLog\|CONFLICT_KEY" src` 无结果 |
| 7 | 达成（补在后续提交） | 原提交信息漏了用例数，已在 review 后的提交里写明：删除 9 条（merge 6、冲突日志 2、合并后统计 1），改写 2 条，新增 3 条 |
| 8 | **有偏差** | 领域层**实现**（`state.ts` / `stats.ts` / `migrate.ts`）一行未改，这是零回归的真正证据。但**测试**被迫改：`stats.test.ts` 里两条用例依赖 `mergeStates`，删掉 merge 后无法编译。<br>处理方式：一条改写成不依赖合并的等价断言（「账户写墓碑后其下股票与流水一并失效」），并补了一条退化形态（父级有墓碑、子级没有）——这条退化形态恰好是原用例覆盖的、改写后差点丢掉的东西；另一条「合并后统计 覆盖双端交易」直接删除，它在单设备语义下不再有意义 |

## 备注

**新增的编译期约束**

`tsconfig.json` 加了 `noUnusedLocals` / `noUnusedParameters`。这不是为了本票通过，而是让 `everything/AGENTS.md` 里「不保留未使用变量/导入」这条从「靠 review 自觉」变成「编译器不通过就提交不了」。开启时全项目 0 报错，说明之前也没欠账。

**README 提前改完**

原计划 README 的存储/同步描述留到票 07。但删掉 `merge.ts` 之后，README 里「合并规则：`src/data/merge.ts`」「按实体合并」「实体级合并同步」都成了**指向已删文件的死引用和描述已删行为的错话**——这已经不只是措辞问题。所以本票一并改到与代码一致，票 07 只剩验证。

**没有做去重**

`appendSyncOverride` 不做「同一条记录只记一次」。每次覆盖是一次独立发生的不可逆操作，用户如果连点两次确认，就是真的覆盖了两次，应该记两笔。

**未处理（已知、非本票范围）**

`isRecord` 在 `repository` / `migrate` / `market-config` / `api/client` 各有一份，`nowIso` 与 `utils/format.ts` 重复。属改造前就存在的重复，不在这次迁移的范围内。
