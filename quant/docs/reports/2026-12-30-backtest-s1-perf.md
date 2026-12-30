# 回测内核 S1 性能报告（09 号票）

- 日期：2026-12-30
- 票：`.scratch/quant-backtest-kernel/issues/09-data-realign-acceptance-and-perf.md`
- 范围：真实行情库上内置基准策略（`strategyVersionId=1`，2016-01-01 至库内最新交易日 2026-12-29，沪深300 `sh.000300` 基准，`includeGross=true`）的回测耗时与峰值内存，对照 04 号票软目标。
- 结论：**三项软目标全部未达标，标黄**（暖缓存 <5s、冷启动 <20s、内存峰值 <2GB）。按票面约定软目标不作交付阻断；瓶颈已定位（见第 5 节）。

## 1. 运行环境

| 项 | 值 |
|---|---|
| 机器 | 台式机（主板 MS-7C94），x64 |
| CPU | AMD Ryzen 7 5800X 8-Core Processor（8 核 16 线程，标称 3.80 GHz） |
| 内存 | 32 GB（`TotalVisibleMemorySize` 33,478,752 KB ≈ 31.9 GiB） |
| 操作系统 | Windows 11 专业版，版本号 10.0.26200 |
| Python 解释器 | `F:\Project\TradeTrace\quant\backend\.venv\Scripts\python.exe`（CPython 3.13.5，Anaconda 打包） |
| pandas / numpy | pandas 3.1.1 / numpy 2.5.5 |
| DuckDB / pyarrow | duckdb 2.0.0 / pyarrow 26.0.1 |
| pytest | 9.2.0 |
| Node / npm（前端构建） | v22.23.4 / 10.9.9 |
| 磁盘 | G: 卷剩余约 2.6 TB（Parquet 压缩后约 1,200 MB） |

## 2. 数据规模

数据目录 `G:\各种资料\量化数据\data\market`（`back_factor` 对齐重算之后），按 1990–2026 年度分区：

| 口径 | 行数 | 标的数 | 交易日数 | 日期范围 |
|---|---|---|---|---|
| 全库（37 个年度文件） | 18,845,373 | 5,570 | — | 1990-12-19 ~ 2026-12-29 |
| 本次回测区间 `2016-01-01`~`2026-12-29` | 11,367,126 | 5,481 | 2,670 | 2016-01-04 ~ 2026-12-29 |
| 实际读取窗口（含预热 70 个交易日，2015-09-18 起） | 11,562,206 | 5,483 | — | 2015-09-18 ~ 2026-12-29 |

策略配置（内置基准 v1）：`reversal_20`(w=20, dir=-1) + `momentum_60`(w=60, dir=+1) + `ep`(dir=+1) 等权，硬过滤（`tradestatus=1`、非 ST、`amount≥5000 万`、`close≥2`、≥60 根 K 线），Top 20 等权，每 20 个交易日调仓（区间内 142 个调仓执行日）。最大预热窗口 `maxLookback(60)+10=70` 个交易日。

## 3. 计时口径与方法

脚本与原始结果全部落 `2026-12-30-backtest-s1-support/`，可复跑：

- **冷缓存（cold）**：`bench_cold.py` 由父进程 `bench_driver.py` 拉起 3 次，每次一个全新 Python 进程（导入、解析配置、`ParquetStore`/DuckDB 连接等进程内状态全部从零开始），进程内只跑 1 次回测；记录 `elapsed_ms`（应用 `backtest_run.elapsed_ms`，工作入口到落库的 monotonic 耗时）、`inProcessWallSeconds`（脚本导入完成后调用 `submit_backtest` 到返回）与 `totalProcessWallSeconds`（父进程计的整体进程墙钟，含解释器启动与导入）。
- **暖缓存（warm）**：`bench_warm.py` 同一进程内连续跑 3 次（共享已导入模块、已初始化的 DuckDB/PyArrow 与进程内缓存）。
- **执行方式**：基准脚本注入同步执行器（`set_executor(lambda job: job())`），避免线程调度抖动；HTTP 端到端用 `TestClient`（run 1，默认后台线程执行器 + 0.3s 轮询）。
- **缓存说明（重要）**：Windows 无法在非管理员下可靠丢弃系统文件缓存，因此这里「冷」指**新进程冷（无进程内缓存）**，操作系统的页缓存仍是热的；真正磁盘冷读时耗时只会更长。冷/暖差值见第 4 节（几乎无差）。
- **峰值内存**：以进程 `PeakWorkingSetSize`（Windows，含 numpy/pandas 原生扩展内存）为准——冷进程由 `mem_probe.py` 修正 ctypes 原型后由子进程自报并父进程交叉核对（`mem_probe.json`）；暖进程由外部 `Get-Process -Id <pid> | PeakWorkingSet64` 采样（`warm_peak_working_set.txt`）；另有一次 `tracemalloc` 运行（run 2，受采样开销拖慢约 4.5 倍，仅作 Python 层分配参考）。

## 4. 结果（3 次冷 + 3 次暖）

| 轮次 | runId | 口径 | `elapsed_ms`（秒） | 进程内墙钟（秒） | 整进程墙钟（秒） | 峰值内存 |
|---|---|---|---|---|---|---|
| 冷 1 | 4 | 新进程 | 112.361 | 112.646 | 113.483 | — |
| 冷 2 | 5 | 新进程 | 112.620 | 112.916 | 113.825 | — |
| 冷 3 | 6 | 新进程 | 111.853 | 112.156 | 113.023 | — |
| **冷中位数** | — | — | **112.361** | 112.646 | 113.483 | **9,915.2 MB**（run 10 同口径实测，≈9.68 GiB） |
| 暖 1 | 7 | 同进程第 1 次 | 112.364 | 112.657 | — | — |
| 暖 2 | 8 | 同进程第 2 次 | 110.170 | 110.507 | — | — |
| 暖 3 | 9 | 同进程第 3 次 | 111.847 | 112.125 | — | — |
| **暖中位数** | — | — | **111.847** | 112.125 | 整进程 336.269（3 次连跑） | **9,932.8 MB**（PID 25456 PeakWorkingSet64，≈9.70 GiB） |

其他参考运行（不计入计时表）：

| runId | 用途 | 结果 |
|---|---|---|
| 1 | HTTP 端到端（`TestClient` + 默认后台线程 + 0.3s 轮询，`e2e_run_1.json`） | `done`，`elapsed_ms=115,648`，端到端墙钟 116.161s |
| 2 | tracemalloc 内存剖析（`profile_summary.json`） | `done`，`elapsed_ms=517,688`（采样拖慢约 4.5×），Python 分配峰值 **8,944,003,606 B ≈ 8.33 GiB** |
| 3 | cProfile 耗时剖析（`profile_cumulative.txt`） | `done`，`elapsed_ms=176,680`（剖析拖慢约 1.6×） |
| 10 | 冷进程峰值内存实测（`mem_probe.json`） | `done`，`elapsed_ms=112,283`，`peakWorkingSetMB=9,915.2` |

冷/暖差异在噪声范围内（中位数 112.4s vs 111.8s，<1%）：耗时由 CPU 计算与 Python 对象构造主导，文件读取不是瓶颈。

### 软目标对照（标黄）

| 指标 | 04 号票软目标 | 实测 | 判定 |
|---|---|---|---|
| 暖缓存耗时 | < 5 秒 | 中位数 111.85 秒（约 22 倍） | 🟡 未达标 |
| 冷启动耗时 | < 20 秒 | 中位数 112.36 秒（约 5.6 倍） | 🟡 未达标 |
| 内存峰值 | < 2 GB | 暖 9,932.8 MB / 冷 9,915.2 MB（约 5 倍）；tracemalloc Python 峰值 8.33 GiB | 🟡 未达标 |

## 5. 瓶颈分析与优化方向

cProfile（run 3，`profile_cumulative.txt`，`_execute_run` 内 176.9s）归因：

| 阶段 | 累计耗时（s） | 占比 | 说明 |
|---|---|---|---|
| `_build_bars`（逐行构造 `DailyBar`） | 110.0 | 62.2% | 3,903,330 个 `DailyBar` 冻结 dataclass；其 `__post_init__` 77.5s，`_dec_opt` 被调 35,129,970 次耗时 54.1s（每行 9 个字段逐个 `Decimal` 构造） |
| `ParquetStore.merged_range_frame`（DuckDB 读 + 换码合并） | 29.2 | 16.5% | 读 1,156 万行 × 全列；`_query` 13.5s、`_normalize_series` 5.9s |
| `_align_frame`（逐代码 `preclose` 对齐） | 18.8 | 10.6% | 5,480 个代码逐个 pandas `groupby`/`sort_values` + `align_back_factor`（向量化部分仅 7.7s，分组与复制占大头） |
| `build_target_portfolio`（含因子计算） | 15.4 | 8.7% | `compute_factor_values` 2 次共 7.9s、`compute_strategy_scores` 5.2s |
| 撮合引擎 + 统计分析 + 落库 | ≈3.4 | ≈1.9% | 引擎逐日撮合与统计本身很快，不是瓶颈 |

**一句话瓶颈**：`_build_bars` 把约 1,462 只曾入选标的 × 2,670 个交易日的 3,903,330 行全部物化成带 9 个 `Decimal` 字段的 `DailyBar` 对象（约 3,500 万次 `Decimal` 构造），一项就吃掉约 62% 的 CPU 并主导了 ~9.7 GB 的内存峰值。

**后续优化方向（本阶段不改代码，仅记录）**：

1. **推迟/压缩 bar 物化**（收益最大）：引擎按持仓与当日目标取数，无需为全部历史行建 `DailyBar`；可只对「持仓/目标涉及且落在持有窗口内」的 (code, date) 构造对象，或用 `float` 列式数组（`{code: (dates, open, high, ...)}`）传给引擎、边缘再转 `Decimal`（成交与费用计算才需要精确十进制）。
2. **对齐与读取向量化**：`_align_frame` 用 `np.lexsort` 分段 + 整块 numpy 运算替代逐代码 pandas groupby/sort；`merged_range_frame` 只 SELECT 实际用到的列（当前 20 列中含多列未参与因子/撮合）。
3. **因子窗口裁剪**：`compute_factor_values` 已按 `last_needed` 截断，但 3.9M 行全量输入仍被多次转换；可把 `bars` 计数、硬过滤与因子候选先行过滤到「候选代码 × 最近窗口」，减少 70% 以上无效行。

优化方向 1 预计可把耗时从 ~112s 降到 20s 以内、内存降到 2GB 以内；但在本轮验收范围内未实施，故按票面标黄交付。

## 6. 复跑方式

```powershell
# 后端目录下，真实配置（quant/config/config.toml，未入库）指向真实行情与 meta.db
cd quant/backend
& F:\Project\TradeTrace\quant\backend\.venv\Scripts\python.exe ..\docs\reports\2026-12-30-backtest-s1-support\bench_driver.py   # 3 冷 + 3 暖，写 bench_results.json（约 11 分钟）
& F:\Project\TradeTrace\quant\backend\.venv\Scripts\python.exe ..\docs\reports\2026-12-30-backtest-s1-support\mem_probe.py     # 冷进程峰值内存，写 mem_probe.json
& F:\Project\TradeTrace\quant\backend\.venv\Scripts\python.exe ..\docs\reports\2026-12-30-backtest-s1-support\profile_run.py   # tracemalloc + cProfile（约 12 分钟）
```

注：每次运行都会在真实 `meta.db` 的 `backtest_run` 中新增一条记录（本轮为 runId 1–10，均为 `done`）。
