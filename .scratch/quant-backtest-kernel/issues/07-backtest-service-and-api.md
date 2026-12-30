# 07: 回测持久化、后台任务调度与回测 API

**Spec:** `quant/docs/specs/2026-12-30-quant-backtest-kernel.md`（Implementation Decisions §1 存储纪律、§6 信号日锚定、§7 期末未执行信号、§9 表结构 backtest_*、§10 回测 API 契约、§11 后台执行/并发/恢复、§12 数据边界声明；Testing Decisions 接缝 3 API 部分）

**What to build:** 把数据底座、收益链复权、目标生成器与回测引擎/统计串成完整的后台回测服务：用户通过接口提交一个已保存的策略版本与日期区间，后台最多并发 2 个任务执行，结果安全落 `meta.db` 并可查询净值、分段统计、数据边界声明与分页成交明细。本票打通回测的完整后端闭环（前端页面在下一票接入）。

**Blocked by:** 01: 存储层区间批量读取与换码代码簇合并；02: preclose 收益链与 back_factor 对齐重算工具；04: 策略存储、内置基准种子与目标持仓生成器（含只读接口）；06: 回测分析统计与无成本对照

**Status:** ready-for-agent

- [ ] `meta.db` 新增三张表及索引（沿用首次加锁建表脚本）：
  - `backtest_run`：`id` PK、`strategy_version_id`（外键引用 strategy_version.id）、`start_date`、`end_date`、`benchmark`、`params_json`（补齐默认值后的实际运行参数快照）、`engine_version`（常量如 `"bt-v1"`）、`include_gross`（默认 0）、`status`（`running`/`done`/`failed`）、`summary_json`、`error`、`elapsed_ms`、`created_at`（非空）、`started_at`、`finished_at`；
  - `backtest_daily`：`id` PK、`run_id`（索引）、`trade_date`、`nav`、`benchmark_nav`、`gross_nav`（未开无成本为 NULL）、`total_value`、`cash`、`position_count`、`positions_json`（每项 `{code, shares, price, marketValue, weight}`），`UNIQUE(run_id, trade_date)`；
  - `backtest_order`：`id` PK、`run_id`（索引）、`created_date`、`executed_date`、`code`、`side`、`requested_shares`、`filled_shares`、`price`、`gross_amount`、`commission`（默认 0）、`stamp_duty`（默认 0）、`transfer_fee`（默认 0）、`status`、`reason`、`target_weight`、`force_sell`（默认 0），为 `(run_id, status)` 查询提供索引支持。
- [ ] 回测数据准备流程（在工作线程内完成）：
  - 从 `strategy_version` 读出不可变 `config_json`；回测交易日序列 `D` 取库内 `[startDate, endDate]` 实际存在的交易日升序（区间内无交易日返回参数错误，由 API 前置校验拦为 400）；
  - 按策略最大窗口（S1 内置最大 60）向前多取 `maxLookback + 10` 个库内交易日预热数据（预热只用于窗口因子，不产生早于 `startDate` 的信号或订单）；
  - 通过存储层「合并换码后的区间读取」取数（并保证代码映射表 `code_alias` 非空：为空时先调 01 的映射构建函数自动构建一次，非空不重复全库扫描），在合并序列上对齐 `back_factor` / 计算派生 `adjClose`（复用 02 的收益链函数），保证输入引擎的价格与复权因子满足恒等关系；
  - 预热段数据一次性拼接好供因子内核在信号日打分，只把落在 `D` 内的调仓信号日目标交给回测引擎。
- [ ] 参数校验（在接口层同步完成，不进入后台才失败）：
  - `POST /api/v1/backtests` 请求体 camelCase：`strategyVersionId`（必填，不在 `strategy_version` 中返回 **404**）、`startDate`（默认 `"2016-01-01"`，格式 `YYYY-MM-DD`）、`endDate`（默认库内最新交易日）、`benchmark`（默认 `"sh.000300"`，须为指数目录中已有指数代码或 `"equal_weight"`，否则 **400**）、`executionPrice`（默认 `"open"`，仅允许 `open`/`close`）、`includeGross`（默认 false）、`params` 对象；
  - `params` 未知键返回 **400**（用 Pydantic `extra="forbid"` 或显式键集合校验）；越界一律 **400 不 clamp**：`initialCapital`（10000~1e9，默认 100000）、`commissionBp`（0~100，默认 0.8）、`minCommission`（0~100，默认 0）、`transferFeeBp`（0~10，默认 0）、`stampDutySellBp`（0~20，默认 5）、`slippageBp`（0~50，默认 10）、`volumeParticipationCap`（0.01~0.30，默认 0.1）、`riskFreeRate`（0~0.2，默认 0）、`splitRatio`（0.1~0.9，默认 0.7）；`startDate > endDate`、非法日期格式、区间内无行情交易日返回 **400**；错误体沿用仓库 `{code, message}` 或项目统一 HTTP 错误结构。
- [ ] 后台执行与并发控制：API 在 `backtest_run` 插入 `status="running"` 行后立即返回 `{ runId, status: "running" }`；使用 `threading.Thread` + 进程内 `threading.BoundedSemaphore(2)`，最多 2 个任务同时进入计算（排队任务在拿到信号量前保持 DB `running`），支持通过模块级可注入「任务执行器」在测试中用同步执行器替代（不 sleep 真实时间）；每个工作线程独立打开 `meta.db` 连接。
- [ ] 事务原子落库：全部计算在内存完成后，在**一个事务**里批量写入 `backtest_daily`、`backtest_order` 并把 `backtest_run` 更新为 `done`（`summary_json` 含 full/inSample/outOfSample/gross 与 `boundaries`、`elapsed_ms`、`finished_at`）；计算中途任何异常回滚明细事务，并用独立新事务把 run 更新为 `failed`（`error` 写简明错误信息截断至 500 字，不返回堆栈给 API）与 `elapsed_ms`、`finished_at`。
- [ ] 基准自动补拉（在工作线程准备阶段同步执行，先于计算信号量 acquire 更好）：`benchmark` 为指数代码时检查 `IndexStore` 本地文件是否覆盖 `[startDate, endDate]`（或按目标起始向前缓冲 30 个自然日到 `endDate`），不足则同步调用 `index_quotes` 的区间拉取/分段补拉逻辑（单只、分段 ≤5 年，不引新全市场路径）写入本地后再读；补拉抛错或补拉后仍无基准数据时**不中断策略回测**，在 `boundaries` 设 `benchmarkMissing: true` 与原因，`benchmark_nav` 与超额指标为 `None`；`equal_weight` 基准从合并后默认硬过滤股票池每日有效 `close/preclose − 1` 简单平均（无有效标的日收益 0）累计计算，无需指数文件。
- [ ] 启动恢复：在应用启动流程（参照现有 `pipeline.recover_interrupted_runs` 的调用位置）调用回测恢复函数，把所有残留 `status='running'` 的 `backtest_run` 更新为 `status='failed'`、`error='服务重启中断，请重新运行'`。
- [ ] 查询 API（全部挂 `/api/v1`，不存在 `runId` 返回 404）：
  - `GET /api/v1/backtests`：query `page`（默认 1）、`pageSize`（默认 20，1~100，越界 400）→ `{ items, total, page, pageSize }`，按 `id` 降序；每项含 `{ id, strategyVersionId, strategyName, startDate, endDate, benchmark, status, summary（done 时给标量摘要，不含 navSeries）, error, elapsedMs, createdAt }`；
  - `GET /api/v1/backtests/{runId}`：`{ id, strategyVersionId, startDate, endDate, benchmark, params（解析对象）, status, summary（done 时为解析对象）, navSeries（done 时逐日 [{date, nav, benchmarkNav, grossNav, totalValue, cashRatio}]，running/failed 时 null）, boundaries（done 时取 summary.boundaries 平铺返回）, error, elapsedMs, createdAt, finishedAt }`；
  - `GET /api/v1/backtests/{runId}/orders`：query `status`（`all` 默认，或 `filled`/`partial`/`rejected`，非法值 400）、`page`（默认 1）、`pageSize`（默认 50，1~200，越界 400）→ `{ items, total, page, pageSize }`；每项含 `{ id, createdDate, executedDate, code, side, requestedShares, filledShares, price, grossAmount, commission, stampDuty, transferFee, status, reason, targetWeight, forceSell }`；`running` 状态的 run 返回 `200` 与空列表。
- [ ] 数据边界声明 `boundaries` 包含 spec §12 全部键：`universeScope`、`delistedCoverage`、`mergedClusterCount` 与 `mergedAliases`（`{aliasCode, masterCode}` 列表）、`industryPitNote`、`adjustmentNote`、`benchmarkNote`、`benchmarkMissing`、`rangeAndGaps`（含实际起止日期、`tradingDays`、 `unexecutedSignalsCount` 以及相邻交易日间隔 >10 自然日且不属于春节/国庆长假窗口的 `suspectedGaps` 列表）、`disclaimer`（「历史回测不代表未来收益，不构成投资建议；信号日收盘计算、次日才可执行」）。
- [ ] 接缝 3 集成测试全过（TestClient + 临时目录 Parquet/meta.db，注入同步执行器）：端到端提交内置基准 v1 → done 后详情/列表/分页 orders 字段完整且与库内一致、同事务落库无半截数据；404/400 校验矩阵（含未知 params 键与每个越界数值）；执行函数抛错 → run 变 failed 且错误截断；残留 running 启动恢复为 failed；用信号量/事件替身模拟 3 个并发任务断言同时计算数 ≤2；本地指数缺失时 mock `sync_range` 触发补拉、补拉失败时回测仍 done 且 `benchmarkMissing=true`。全量后端 pytest 通过。
