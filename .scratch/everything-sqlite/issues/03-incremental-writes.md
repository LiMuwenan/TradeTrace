# 03: 增量写入 —— 全量 upsert 换成 diff

**What to build:** 把「每次变更把整份 state 写进库」换成「对前后两份 state 求差、只写变化的那些行」。用户加一笔流水时，库里只发生一条 INSERT，而不是重写所有行。

**为什么单独一票**：02 的全量写是正确的但慢的。先保证「对」，再保证「快」——混在一票里，一旦数据不对就分不清是映射错了还是 diff 漏了。

两根支柱：

1. **diff 靠引用相等跳过**。`state.ts` 的更新全部走不可变路径（`[...arr]`、`.map(item => match ? {...item} : item)`），未变更的实体保持同一个对象引用，未变更的集合保持同一个数组引用。所以 diff 可以先做集合级短路（`next.accounts === prev.accounts` 就整张表跳过），再做实体级短路（`prevById.get(id) === item` 就连字段比较都省掉）。成本落在「变更条数」而不是「数据总量」上。

2. **写入必须串行化**。`withTransactionAsync` 不是独占的——官方文档原话是「This transaction is not exclusive and can be interrupted by other async queries」。而 `trade-context` 的 `commit` 里写盘是不 `await` 的，用户快速连点两次保存就会有两个事务交织，结果是「一半变更落在前一个事务、一半落在后一个」，甚至 `database is locked`。所以在持久化层维护一条 promise 队列，所有写入排队执行，并对外暴露一个「排空队列」的能力供同步上传/下载前调用。

墓碑机制下不存在物理删除，所以变更集只有 `inserts` 与 `updates` 两类。

来源：ADR `docs/adr/0015-everything-json-to-sqlite.md` 决策 2、计划 `everything/docs/plans/2026-12-01-存储迁移-sqlite.md` 的「增量写入设计」一节。

**Blocked by:** 02（需要以库为真相源、且已有可用的全量写入作为对照基准）

**Status:** ready-for-agent

- [ ] `diffState(prev, next)` 返回的变更集只含真正变化的实体；集合引用未变时该表整张跳过
- [ ] 未变更的实体靠引用相等被跳过，不产生任何 UPDATE
- [ ] 墓碑（`deletedAt` 由无到有）产生 UPDATE 而不是 DELETE；级联删除产生的多条墓碑都被捕获
- [ ] `undefined` 与字段缺失不产生假变更（同一内容往返一次得到空变更集）
- [ ] 每个业务动作（加账户 / 改股票 / 加流水 / 加做T / 删账户）都有一条测试断言变更集规模精确符合预期，而不只是「非空」
- [ ] 一次「新增一笔流水」只产生 1 条 INSERT，其余三张表零写入
- [ ] 并发调用写入不交织事务、不出现 `database is locked`；排空队列的能力可被调用方 await
- [ ] 单个事务内任一条失败则整批回滚，内存 state 与库不出现半更新
- [ ] upsert 幂等：同一变更集连续执行两次，库内结果与执行一次完全相同
- [ ] 加一笔流水的写入耗时不再随流水总量线性增长（用 100 条与 10000 条两个规模的对照测试或日志佐证）
