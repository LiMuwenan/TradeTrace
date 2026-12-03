# 01: 同步版本守卫

**What to build:** 升级后的 App 能正常下载升级前的云端备份；旧版本 App 无法用低版本库覆盖云端的高版本库。上传前先确认远端库的表结构版本，高于本机就中止并说明原因，不出现「以为传上去了」。

**Blocked by:** None（can start immediately）

**Status:** done（2026-12-03；6 条达成，真机 WebDAV 未验，见「实施记录」）

- [x] 版本兼容判定改为方向性：远端高于本机拒绝，相等通过，远端低于本机通过（换入后由建表逻辑升级）
- [x] 上传前读取远端库的表结构版本；远端更高时中止上传，并提示「云端由更新版本的 App 写入」，给出可执行的动作
- [x] 下载被拒的文案按方向区分：只有远端更高才提示升级 App；远端更低应提示「下载后会被本机升级」，不让用户去升一个不存在的「另一端」
- [x] 覆盖库时保留的备份文件改为「下次成功启动后再清理」，让一次错误覆盖有持久回滚点
- [x] 单元测试覆盖：兼容判定三态矩阵、远端更高时上传中止、备份保留时机
- [x] 现有同步测试全绿，`typecheck` 无报错

**备注：** 本票不新增表、不改表结构版本，只改兼容判定与上传路径。新增表的升版在 02 与 05 里各做一次。

## 实施记录

- **方向性判定**：`sync-file.ts` 新增 `compareSchema(local, remote)` → `same | remoteNewer | remoteOlder`；`isSchemaCompatible` 改为「只有 `remoteNewer` 拒绝」。旧的严格相等测试被替换为三态矩阵。
- **文案分开写**：`describeIncompatibleSchema` 现在只描述「云端更新、本机读不了、请升级本机 App」这一侧；新增 `describeSchemaOnPull` 负责云端更低那一侧（「下载后本机会把它升级到 N」），返回 `null` 表示无需提示。`preparePull` 把它拼在版本关系说明之后，用户在确认弹窗里能同时看到「会覆盖」和「会被升级」。
- **上传中止**：`remote-file.ts` 在 PUT 之前先 `probeRemoteSchema`（下载到 `incoming-guard-*` 临时库、读 `PRAGMA user_version`、读完即删），判定交给纯函数 `judgeUploadByRemoteSchema(本机版本, 远端版本|null)`。中止发生在 PUT 之前，云端那份新版数据一个字节都没动。
- **预检的三种「没有可比版本」**：云端 404（第一次上传）、云端文件不是库（旧版 JSON、缺 `meta`、损坏）都放行——覆盖它正是用户想要的；只有网络/权限失败才拦。为此给 `RemoteDownloadResult` 加了 `unusable` 字段，把「文件到手了但不能当库用」与「下载失败」分开。这一条不在票面里，是为了不把旧版 JSON 场景堵死（旧代码允许直接覆盖它）。
- **备份保留时机**：`store.ts` 的替换动作抽到新模块 `db/database-file.ts`（注入 `FileOps`），旧库改名 `.bak` 后不再当场删除；清理交给下一次启动的收尾。`shouldRetireBackup({ loaded, justAdopted })` 是这条时序规则的唯一出口：`loaded` 为假（库没打开/数据没读出来）不删，`justAdopted` 为真（这次启动就是覆盖本身触发的）也不删——覆盖后这次启动成功只证明新库是合法库，证明不了用户没点错设备。标志位是进程内变量，重启即失效。
- **能测的都抽成纯函数**：`swapDatabaseFile` / `dropBackup` / `shouldRetireBackup` 三个纯函数配 6 条用例（覆盖后备份还在、清理只动备份、换入失败回滚、三种不该清的情形）。
- **顺手去掉的重复**：临时库清理形状重复了四处，抽成 `deleteTempFileQuietly`；`sync.ts` 的 `discardPull` 改为调用它，不再自己操作 `File`。
- **验证**：`npx tsc --noEmit` 0 error；`npx vitest run` 22 个文件 169 条用例全绿；`npx expo export -p android` 构建成功（1222 modules，2.9MB hbc）。
- **未做的验证**：真实坚果云账号的 WebDAV 上传/下载、二次确认弹窗走查需 Android 真机，本机无设备，未执行。真机验收时重点看两条：云端是更新版本时上传被中止且文案说清原因；覆盖后第二次启动不再有 `.bak`。
- **留给后续票的风险**：`ensureSchema` 只跑 `CREATE TABLE IF NOT EXISTS`、不 `ALTER` 已有表，却无条件把 `user_version` 推到 `SCHEMA_VERSION`。本票放行「云端更低」后，02/05 若给已有表**加列**，一份低版本库会被标成新版本但缺列。届时必须在 `ensureSchema` 里补 ALTER 分支，不能只靠 DDL。
