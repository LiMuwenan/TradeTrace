# 01: 存储层区间批量读取与换码代码簇合并

**Spec:** `quant/docs/specs/2026-12-30-quant-backtest-kernel.md`（Implementation Decisions §1 模块边界、§2 换码合并；Testing Decisions 接缝 3）

**What to build:** 在行情存储层提供按日期区间一次批量读取所需字段的能力，并建立持久化的换码代码映射：同一公司因历史换码产生的平行代码在读取合并行情时自动归并为一个主代码序列。下游计算层不再写 DuckDB SQL、不自己处理换码重复。本票是后续回测数据准备的前置 prefactor，可通过存储层接口直接验证。

**Blocked by:** None（can start immediately）

**Status:** ready-for-agent

- [ ] `meta.db` 建表脚本中加入 `code_alias` 表（沿用 `CREATE TABLE IF NOT EXISTS` 与首次打开加锁初始化纪律，不改已有表）：列为 `alias_code`（TEXT 主键）、`master_code`（TEXT 非空，不等同于 alias）、`source`（TEXT，`'manual'` 或 `'auto'`）、`updated_at`（TEXT ISO 本地时间）。
- [ ] 内置 4 对 `source='manual'` 映射在首次写入时落库且幂等：`sz.300114→sz.302132`、`sz.000043→sz.001914`、`sz.000022→sz.001872`、`sh.600849→sh.601607`（内部统一 `sh.600000` / `sz.000001` 格式，复用存储层 `normalize_code`）。
- [ ] 提供独立的映射构建/刷新函数：自动识别「重叠区间 ≥250 个交易日，且所有 `volume` 非空且 >0 的重叠日上 `close` 与 `volume` 均完全相等」的代码对，连通分量归簇后选簇内最晚行情日期 `max(date)` 最晚的代码为主代码（并列取代码字典序更大者），写为 `source='auto'`。
- [ ] manual 映射优先级高于 auto：自动识别不得覆盖、改写或绕过 manual 映射的主代码；同一别名重复刷新幂等，不产生重复行；代码成环（A→B 又 B→A）时有防御，不会映射出环。
- [ ] 行情存储类新增区间批量读取方法：按显式 `startDate` / `endDate`（含边界）与所需列名列表读取年度 Parquet，DuckDB SQL 只出现在存储层；返回按 `(code, date)` 升序排列的 DataFrame，代码格式归一。
- [ ] 提供「合并换码后的区间读取」方法（或参数开关）：先将命中 `code_alias` 的 `code` 替换为 `master_code`，再按 `(主代码, date)` 去重——同一天既有主代码行又有别名行时优先保留主代码行，只有别名行时保留别名行但把输出 `code` 字段写成主代码；合并后结果对 `(code, date)` 唯一。
- [ ] 代码映射与合并读取测试只用临时目录 Parquet 和临时 `meta.db` fixture（不读 `G:\` 真实行情目录）：覆盖区间边界、列裁剪、4 对 manual 映射、≥250 天自动识别（249 天不识别）、manual 不被 auto 覆盖、平行代码合并后每日只有 1 行且优先主代码行。
- [ ] 新增必要的存储层函数不破坏现有筛选/个股详情调用；相关现有测试与新增测试全部通过。
