# 回测内核 S1 真实数据修复与验收报告（09 号票）

- 日期：2026-12-30
- 票：`.scratch/quant-backtest-kernel/issues/09-data-realign-acceptance-and-perf.md`
- Spec：`quant/docs/specs/2026-12-30-quant-backtest-kernel.md`
- 工作分支：`issue/bt-09`（基于 `feat/quant-backtest-s1` d651b69，含 01–08 号票）
- 范围：真实行情环境下的 `back_factor` 对齐重算（dry-run → 备份 → apply）、换码映射刷新、全量回归与构建、内置基准策略真实回测、性能实测与交付说明。性能明细见 `2026-12-30-backtest-s1-perf.md`。

## 验收结论

**功能验收通过；性能软目标三项全部未达标（标黄，不阻断交付）。** 逐项证据如下；期间发现并修复了 `back_factor` 重算工具在超大累计复权价上的写后校验误判、非除权日因子末位漂移两处缺陷（见 §3.3、§8）。代码复盘后按修正口径（候选池打分顺序、除权双轨股数、T+1/ST 重入、FIFO 已平仓片段）用真实数据重跑了一次端到端回测（**runId = 11**，见 §5；原 runId = 1 留档仅作历史对照）。

> **免责声明：历史回测不代表未来收益，不构成投资建议。** 本报告所有收益、回撤、换手等数字均为对历史数据的模拟结果。

---

## 1. 环境确认与依赖声明

- `quant/backend/pyproject.toml` 已显式声明 `numpy>=1.26`、`pandas>=2.2`（第 12–14 行），与本地实际 pandas 3.1.1 / numpy 2.5.5 兼容；`requires-python = ">=3.11"`。
- 本次运行与测试解释器：`F:\Project\TradeTrace\quant\backend\.venv\Scripts\python.exe`（CPython 3.13.5，Anaconda 打包），未改动任何全局 conda 环境。
- 关键版本（实测输出）：

| 组件 | 版本 |
|---|---|
| Python | 3.13.5 |
| pandas | 3.1.1 |
| numpy | 2.5.5 |
| duckdb | 2.0.0 |
| pyarrow | 26.0.1 |
| pytest | 9.2.0 |
| Node / npm | v22.23.4 / 10.9.9 |

- Spec 提到的用户本地 conda `lianghua`（Python 3.13.18、pandas 3.1.1、numpy 2.5.5、duckdb 1.5.5）未安装 pytest；若后续要直接在 `lianghua` 跑后端/测试，需在该环境安装 pytest（本次未擅自改动）。
- 运行真实操作的工作副本配置 `quant/config/config.toml` 为**未入库**文件（`quant/.gitignore` 已忽略），指向真实 `G:\各种资料\量化数据\data\market` 与真实 `F:\Project\TradeTrace\quant\data\meta\meta.db`；未提交。

## 2. 跨项目耦合检查（运行前）

| 检查 | 命令 | 结果 |
|---|---|---|
| 不 import 其它项目 | `grep -rnE "^\s*(import\|from)\s+(everything\|lianghua)\b\|lianghua/\|everything/" quant/backend/app --include=*.py` | 无输出（0 命中） |
| DuckDB import 限定在存储层 | `grep -rn "import duckdb\|from duckdb" quant/backend/app --include=*.py` | 仅 `app/storage/parquet_store.py:17`；`app/backtest/factors.py:5` 仅注释「…不 import duckdb」 |
| 存储层外无 DuckDB SQL 读 Parquet | `grep -rnE "read_parquet\|\.parquet['\"]\|COPY .*PARQUET\|FROM ['\"]?.*\.parquet" quant/backend/app --include=*.py \| grep -v "^quant/backend/app/storage/"` | 仅 `app/services/factor_realign.py` 定位 `<year>.parquet` 文件路径（数据修复工具用 pyarrow 读写年度文件，不含 DuckDB SQL） |
| `backtest/` 包不触存储 | `grep -rnE "duckdb\|read_parquet\|pyarrow\|parquet_store\|import.*storage" quant/backend/app/backtest --include=*.py` | 仅 `factors.py:5` 的注释，无任何存储/Parquet/DuckDB 依赖 |

结论：回测与因子内核只接收 DataFrame，不 import `everything`/`lianghua`，不读写对方数据库；存储层独占 DuckDB SQL 与 Parquet 路径。

## 3. 真实 Parquet `back_factor` 对齐重算

### 3.1 dry-run 对账（真实目录，未写任何文件）

对 `G:\各种资料\量化数据\data\market` 全部 37 个年度文件（1990–2026，共 **18,845,373 行**）执行：

```
python -m app.realign_back_factor --parquet-dir "G:\各种资料\量化数据\data\market"
```

原始输出留档 `2026-12-30-backtest-s1-realign-dryrun.txt`：

- `close × back_factor` 日收益与 `pctChg` 偏差 > 0.5pp 的行数：**改前 833 → 改后 90**；
- 空 `close` 异常行（沿用前值因子）：3 行（2018 / 2019 / 2025 各 1 行，合计 3）；
- 目标年份 1990–2026 共 37 年、18,845,373 行；旧/新因子比值范围 0.0000 ~ 116.0713（旧因子存在 0 值与常数倍缩放，不影响收益链）；
- 异常跳变 Top 20 全部是 1991 年 `sh.600602` 的 `preclose` 单位异常（当日 `close/preclose≈100`、`pctChg≈10000%`）与 1993-05-17 `sh.600654`（旧因子 137.8128 造成 +10632% 假收益，改后 +7.32% 与 pctChg 一致）。

### 3.2 `--apply` 与备份目录

**最终备份目录（可用于人工回滚，请保留）：**

```
G:\各种资料\量化数据\data\backup\back_factor_realign_20261230\back_factor_realign_20261230-155815
```

- 内容：1990–2026 共 37 个**原始**年度 Parquet（约 1.23 GB），由工具在写盘前整年复制并逐文件核对 SHA-256 与原件一致；
- 回滚方法：把该目录下 37 个 `.parquet` 原样复制回 `G:\各种资料\量化数据\data\market\` 即可；
- 另有首次尝试产生的同内容备份 `...\back_factor_realign_20261230\back_factor_realign_20261230-151326`（见 §3.3）。独立复核两次备份目录 37 个文件 SHA-256 **逐字节相同**（均为原始文件），例如 `1991.parquet` `e84dc011967f7bf9…`（129,201 B）、`2016.parquet` `a0fd45d0faa1be23…`、`2026.parquet` `5d8e2a28af983327…`；
- 最终 apply 命令：`python -m app.realign_back_factor --parquet-dir "G:\各种资料\量化数据\data\market" --backup-dir "G:\各种资料\量化数据\data\backup\back_factor_realign_20261230" --meta-dir "F:\Project\TradeTrace\quant\data\meta" --apply`，输出留档 `2026-12-30-backtest-s1-realign-apply.txt`。

### 3.3 首次 apply 失败与修复（如实记录）

首次 `--apply` 在写盘后的重读校验阶段中止：`写后校验失败：1991.parquet 有 40 行 close×back_factor 与 adjClose 误差超过 1e-09（最大 1.004e+59）`（失败日志 `2026-12-30-backtest-s1-realign-apply-attempt1-failed.txt`）。

- **根因**：1991–1992 年源数据存在 `preclose` 单位异常（如 `sh.600602` 多日 `close/preclose≈100`、`pctChg≈10000%`），按 spec §3 收益链累计后复权价可达 1e80 量级；此时一个 float64 ulp 约 1e64，远大于 1e-9 的**绝对**容差，正确结果被误判失败。写盘实际已全部完成，备份完整可用。
- **处理**：从已校验备份原样恢复全部 37 个原文件并逐个复核 SHA-256（37/37 一致），修复代码（TDD，新增 4 个测试）后重新 dry-run + apply：
  1. `factor_realign._verify_written`：写后恒等式校验改为**相对误差** `≤ 1e-9`（`|close×bf − adj| / max(1, |adj|) ≤ 1e-9`），并显式拒绝 NaN/Inf 因子；
  2. `adjust.AdjustChain`：非除权日（`preclose == 上一行 close`）**逐位沿用上一行因子**，消除 `adj/close` 往返除法的末位漂移（原先因子末位漂移在 1e80 量级上被放大为 1e64 绝对差，会让「因子有变化即除权日」的绝对差判定误报；修复后 2016 年因子变化行 2140→2143，与原始数据真实除权日数量一致）；
  3. `factor_realign.format_report`：超大因子改用科学计数法，避免打印几十位小数；`realign_back_factor` CLI 新增 `--meta-dir`（仅与 `--apply` 同用），写盘校验通过后自动刷新 `code_alias`。

### 3.4 写后抽查真实 Parquet（独立脚本复核，不经工具代码）

- **备份对应原件**：两次备份目录 37 个文件 SHA-256 全部相同（均为原始文件）；
- **行数与非因子列**：37 个年度文件逐列比对（`pyarrow` 表逐列 `.equals`，除 `back_factor` 外的全部列 + 行数 + 列名）全部相同；
- **恒等式/收益链**：工具写后校验通过，`18,845,370` 个有效价格行满足 `close×back_factor == adjClose`（相对误差 < 1e-9）；另独立复算 `close×(新因子)` 日收益与 `close/preclose−1` 的差异：2015 年 665,917 行最大 4.4e-13、2016 年 704,878 行最大 3.8e-13、2020 年 952,245 行最大 5.3e-13；无 NaN/Inf 因子；
- **302132 式跳变消除**：`sz.302132` 旧因子在 2025-02-18 由 1.0 跳到 5.975678（单日假收益 +462.51%，与 pctChg 偏差 468.38pp；另 2015/2016/2017 各 1 行历史除权未对齐偏差 24.89/33.15/33.49pp）；重算后 2015–2026 共 2,914 行 `close×bf` 收益与 pctChg 偏差 >0.5pp 的行数 **0**（旧 4 行），因子单日最大变化 0.5041（与无拼接问题的 `sz.300114` 旧因子最大变化 0.5041 一致，是真实除权日）；`sz.300114` 重算前后偏差均 0 行；
- **偏差行数 dry-run vs apply**：均为 **833 → 90**（apply 写的正是 dry-run 预览的同一套结果）；
- **残留 90 行说明**：按年分布 1990:3、1991:24、1992:5、1995:1、1996:1、2001:1、2002:9、2003:26、2007:13、2010:1、2020:1、2023:2、2024:3。逐行核查为**源数据 `pctChg` 与 `close/preclose` 自相矛盾**（或停牌行 `tradestatus=0` 仍带非零 `pctChg`）：如 2003-11-17 多只股票 `close == preclose` 但 `pctChg` 非零；2010-03-05 `sh.601607` 停牌且 `preclose=4.5` 而 `pctChg=227.33`；2020-11-02 `sh.689009`（CDR 首日）`pctChg=0` 而 `close/preclose−1=+19.27%`；2023/2024 为停牌或折算日行。收益链严格等于 `close/preclose−1`，这 90 行是源字段不一致而非收益链误差；**2015–2026 仅 6 行**（2020:1、2023:2、2024:3），2015/2016/2017/2018/2019/2021/2022/2025/2026 均为 0；
- **数据质量提示（风险）**：受 1991–1992 年 `preclose` 单位异常累计影响，`sh.600602` 与 `sh.600601` 两条老代码的对齐因子在 2026 年为超大但有限的值（约 4.49e80 / 8.43e41），收益比值正常且 2015–2026 无任何偏差行；作为已知源数据瑕疵记录，不影响本次 2016 至今回测（两票未被选入组合）。

### 3.5 换码映射刷新与核对

- apply 时经 `--meta-dir F:\Project\TradeTrace\quant\data\meta` 自动触发 `code_alias.refresh_code_aliases`，CLI 输出：`代码映射已刷新：manual 4 行 / auto 0 行 / 簇 0 个`；
- 真实 `meta.db` 的 `code_alias` 表核对（`updated_at` 均为 `2026-12-30T15:58:56+08:00`）：

| alias_code | master_code | source |
|---|---|---|
| `sz.300114` | `sz.302132` | manual |
| `sz.000043` | `sz.001914` | manual |
| `sz.000022` | `sz.001872` | manual |
| `sh.600849` | `sh.601607` | manual |

- **auto 为 0 行的核实**：独立调用 `ParquetStore.identical_history_pairs(min_overlap=250)` 返回 `[]`（即使降到 ≥20 天也为 `[]`）；用 DuckDB 逐个核对 4 对 manual 的重叠日：`sz.300114/302132` 重叠 3,510 天中 `close` 与 `volume` 均相等仅 3,420 天、`sz.000043/001914` 6,126 天中 5,900 天、`sz.000022/001872` 6,249 天中 5,870 天、`sh.600849/601607` 3,880 天中 3,879 天。自动规则要求「全部重叠日 close 与 volume 均相等」，真实数据不满足，因此不产生 auto 行；4 对已知换码由内置 manual 兜底，与设计一致。auto 识别/防覆盖逻辑本身由 `tests/test_code_alias.py`（16 项）覆盖；
- 真实回测边界声明 `mergedClusterCount = 4`、`mergedAliases` 4 对，证明映射已生效（映射表非空，回测准备阶段不再全库扫描）。

## 4. 全量回归与构建

### 4.1 后端全量 pytest

```
cd quant/backend
F:\Project\TradeTrace\quant\backend\.venv\Scripts\python.exe -m pytest -q
=> 909 passed, 1 warning in 147.49s
```

- 0 失败、0 跳过；唯一 warning 为 `StarletteDeprecationWarning: Using httpx with starlette.testclient is deprecated`（环境既有，与本次改动无关）；
- 909 项 = 票 09 基线 903 项（01–08 号票既有 899 项 + 本票新增 4 项：`test_non_ex_right_days_keep_factor_bit_identical`、`test_apply_handles_large_accumulated_factor_magnitudes_with_relative_invariant`、`test_cli_apply_with_meta_dir_refreshes_code_aliases`、`test_cli_apply_without_meta_dir_does_not_touch_meta_db`）+ 复盘修复新增 6 项（`test_forced_exit_sell_is_limited_by_t_plus_one_and_releases_next_day`、`test_execute_day_sets_sellable_shares_to_closing_shares_for_next_day`、`test_st_forced_exit_blocks_reentry_while_still_st_and_allows_after_st_lifted`、`test_factor_scores_are_computed_within_filtered_candidate_pool`、`test_hard_filter_exclusion_reshapes_rank_scores_before_weighting`、`test_partial_close_keeps_lot_open_until_fully_closed_and_aggregates_proceeds`）。

### 4.2 前端构建

```
cd quant/web && npm run build   （worktree 的 node_modules 为指向主仓的未入库 junction）
=> ✓ built in 7.25s
```

产物 chunk（`dist/` 未入库，复盘修复后重建）：

| 文件 | 大小 | gzip | 说明 |
|---|---|---|---|
| `dist/index.html` | 0.54 kB | 0.40 kB | |
| `dist/assets/index-BAX4Q0wE.css` | 26.16 kB | 6.02 kB | |
| `dist/assets/index-DwIG-FNt.js` | 397.43 kB | 128.82 kB | 主包（首屏，未含 ECharts 与回测页） |
| `dist/assets/BacktestPage-hdn-LVCF.js` | 64.04 kB | 21.93 kB | 回测页异步 chunk（懒加载，仍为独立 chunk） |
| `dist/assets/StockDetailPage-R5FfW07a.js` | 107.42 kB | 36.79 kB | 个股详情页异步 chunk |
| `dist/assets/chartColors-CvIHmMay.js` | 531.19 kB | 182.92 kB | ECharts 渲染器共享异步 chunk（两个懒加载页共用 `lib/chartColors` 后 Vite 以该模块命名） |

Vite 对 `chartColors`（>500 kB，ECharts 渲染器）给出既有体积提示；ECharts 及回测页均不在首屏主包，符合懒加载约定。

### 4.3 接缝 1/2/3 覆盖摘要（pytest 收集计数）

| 接缝 | 测试文件（项数） | 合计 |
|---|---|---|
| 接缝 1：因子与目标持仓计算内核（含指标与收益链纯函数） | `test_factors.py`(46)、`test_strategy_config.py`(75)、`test_targets.py`(41)、`test_indicators.py`(38)、`test_backtest_adjust.py`(11) | 211 |
| 接缝 2：回测引擎纯函数（撮合/账本/分析） | `test_backtest_engine.py`(36)、`test_backtest_analytics.py`(25) | 61 |
| 接缝 3：存储与 HTTP API 集成（含重算工具、换码映射、种子策略、后台执行） | `test_backtests_api.py`(43)、`test_strategies_api.py`(16)、`test_strategy_store.py`(7)、`test_code_alias.py`(16)、`test_range_read.py`(10)、`test_factor_realign.py`(25) | 117 |
| 其余既有功能（规则、预警、日报、行业、筛选、均线等） | 其余测试文件 | 520 |
| **总计** | | **909** |

## 5. 内置基准策略真实回测（HTTP 端到端）

> **复盘修复后重跑说明**：代码复盘修正了目标生成候选池打分顺序、除权双轨股数、T+1 可卖股数与 ST 强平后重新入选规则、FIFO 已平仓片段口径后，于同日用**完全相同的真实配置与请求参数**重新执行了一次端到端回测。**当前口径以 runId = 11 为准**（摘要留档 `2026-12-30-backtest-s1-support/e2e_run_11.json`）；票 09 首跑的 runId = 1（`e2e_run_1.json`）仅作历史对照，其数字不再代表当前实现。真实 Parquet 的 `back_factor` 对齐重算未重做（§3 的备份路径 `G:\各种资料\量化数据\data\backup\back_factor_realign_20261230\back_factor_realign_20261230-155815` 与 dry-run/apply 对账数字保持不变）。

通过 `TestClient` 加载真实配置的应用（`create_app(load_settings())`，注入的 `index_fetcher` 一旦被调用即抛错，确保不触网），完整走 HTTP 接口：
`GET /api/v1/strategies` → `GET /api/v1/strategy-versions/1` → `POST /api/v1/backtests` → 轮询 `GET /api/v1/backtests/{id}` → 分页 `GET /api/v1/backtests/{id}/orders`。摘要留档 `2026-12-30-backtest-s1-support/e2e_run_11.json`。

- **runId = 11**，状态 **`done`**，`error = null`，`elapsedMs = 112,547`（端到端墙钟 112.845s）；
- 策略：`内置基准：反转动量价值` v1（`strategyVersionId=1`：`reversal_20`(w20, −1) + `momentum_60`(w60, +1) + `ep`(+1) 等权；硬过滤 `tradestatus=1`、非 ST、`amount≥5000 万`、`close≥2`、≥60 根 K 线；Top 20 等权；每 20 个交易日调仓）；
- 请求与生效参数：`startDate=2016-01-01`、`endDate` 缺省取库内最新 `2026-12-29`、`benchmark=sh.000300`、`includeGross=true`、`executionPrice=open`；初始资金 100,000；佣金 0.8bp（最低 0）、过户费 0、卖出印花税 5bp、滑点 10bp、成交量参与率 10%、无风险利率 0、样本内占比 0.7；
- 区间实际交易日：2016-01-04 ~ 2026-12-29，**2,670** 个交易日；`navSeries` 长度 2,670，逐日 `benchmarkNav` 与 `grossNav` 全非空；`boundaries.rangeAndGaps.unexecutedSignalsCount = 0`；
- 基准来自本地已落盘指数 `G:\各种资料\量化数据\data\market\index\sh.000300.parquet`：首日 2016-01-04 收盘 3469.066 → 末日 2026-12-29 收盘 3912.0072，原始收益 0.1276831285 与 `summary.full.benchmarkReturn = 0.1276831285`、`navSeries[-1].benchmarkNav = 1.1276831285` 完全一致；`benchmarkMissing = false`。

### 5.1 核心结果表（全区间 / 样本内 / 样本外 / 无成本对照）

| 指标 | 全区间（2016-01-04~2026-12-29，2670 日） | 样本内前 70%（2016-01-04~2023-09-06，1869 日） | 样本外后 30%（2023-09-07~2026-12-29，801 日） | 无成本对照·全区间（含成本 vs 毛） |
|---|---|---|---|---|
| 总收益 | **−57.90%** | −36.82% | −33.13% | −45.51%（毛） |
| 年化收益 CAGR | **−7.60%** | −5.82% | −11.54% | **−5.40%**（毛） |
| 基准收益（沪深300） | **+12.77%** | +9.89% | +4.08% | +12.77% |
| 超额收益 | **−70.67%** | −46.71% | −37.22% | −58.28% |
| 最大回撤（峰→谷） | **62.29%**（2016-01-06 → 2024-09-18） | 44.88%（2016-01-06 → 2022-04-26） | 37.39%（2023-09-07 → 2024-09-18） | 54.55%（2019-04-10 → 2024-02-07） |
| 年化波动率 | 23.37% | 24.15% | 21.47% | 24.42% |
| 夏普比率 | **−0.2209** | −0.1269 | −0.4643 | −0.1046 |
| 卡玛比率 | −0.1220 | −0.1297 | −0.3086 | −0.0989 |
| 单边年换手率 | **8.32 倍** | 8.98 倍 | 6.78 倍 | 8.70 倍 |
| 平均每次调仓换手 | 64.56% | 68.76% | 54.32% | 67.51% |
| 调仓执行次数 | 141 | 100 | 41 | 141 |
| 胜率（FIFO 已平仓片段） | **43.70%** | 45.19% | 39.81% | 44.19% |
| 盈亏比 | 1.1525 | 1.1159 | 1.2842 | 1.1608 |
| 平均持有天数 | 21.63 | 21.70 | 21.39 | 21.61 |
| 平均现金占比 | **26.13%** | 20.09% | 40.21% | 23.02% |
| 已平仓片段 / 未平仓标的 | 2,245 / 14 | 1,693 / 17 | 535 / 14 | 2,333 / 14 |
| 成交 / 部分成交 / 拒单 | 4,455 / 0 / 469 | 3,359 / 0 / 217 | 1,096 / 0 / 252 | 4,610 / 0 / 382 |
| 低样本告警 | 否 | 否 | 否 | 否 |

### 5.2 拒单 / 部分成交原因分布（全部订单 4,924 笔）

| 状态 | 原因码 | 笔数 |
|---|---|---|
| filled | — | 4,455 |
| partial | — | 0 |
| rejected | `lot_rounding`（不足一手） | **412** |
| rejected | `suspended`（停牌不可交易） | 46 |
| rejected | `insufficient_cash`（资金不足） | 7 |
| rejected | `limit_down`（跌停不可卖） | 4 |
| rejected | `limit_up`（涨停不可买） | 0 |
| **合计** | | **4,924** |

说明：10 万元本金做 Top 20 等权，单只目标市值约 5,000 元，股价高于 50 元即不足 100 股一手，因此 `lot_rounding` 成为最大拒单来源（412 笔），并推高平均现金占比（26.13%，样本外 40.21%）；这是小资金 + 整手约束的真实体现，不是计算错误。`partial` 为 0 说明区间内没有标的触及 10% 成交量参与率截断；本轮无 `limit_up` 拒单。分页接口按 `status=filled/partial/rejected` 过滤的 `total` 与全量逐页汇总一致（25 页，每页 200）。

### 5.3 六项数据边界声明摘录与解释（`data.boundaries`，与 `summary.boundaries` 同步）

| # | 字段 | 本次真实回测返回值 | 含义 |
|---|---|---|---|
| 1 | `universeScope` | 「沪深 A 股（不含北交所），非官方指数成分股 point-in-time 名单」 | 股票池是库内全部沪深 A 股日横截面（5,481 只），**不是**沪深300 成分股；不含北交所；没有官方历史成分股名单，因此回测没有「当时指数成分」约束 |
| 2 | `delistedCoverage` | 「退市股票按日横截面数据保留至退市日；退市股名称可能缺失，以代码展示」 | 退市/长期停牌标的行情保留到退市日；不会因为今天已退市就把历史删掉，但名称可能缺失 |
| 3 | `mergedClusterCount` / `mergedAliases` | `4`；`[sh.600849→sh.601607, sz.000022→sz.001872, sz.000043→sz.001914, sz.300114→sz.302132]` | 本次读取范围内实际生效合并的换码簇 4 组：同一家公司只保留主代码一条序列，Top 20 不会把同一家公司买成两份仓位 |
| 4 | `industryPitNote` | 「未使用行业归属做历史因子或过滤条件」 | **本次回测行业完全未参与**：因子只用价格/成交/估值字段（20 日反转、60 日动量、EP），硬过滤只用 `tradestatus`、`isST`、`amount`、`close` 与 K 线根数；没有行业因子、行业过滤或行业历史归属 |
| 5 | `adjustmentNote` | 「跨日收益基于 preclose 收益链；分红送转按再投资近似，忽略红利差别化税；费用按真实成交价计」 | **价格口径**：落盘是不复权价 + 对齐后 `back_factor`，跨日收益用 `close/preclose` 收益链累计（除权/送转/换码拼接不会产生假跳空）；现金分红与送转按再投资近似处理，未扣红利差别化个人所得税；佣金/印花税/过户费按真实成交价与成交额计算，滑点 10bp 且夹在当日高低价内 |
| 6 | `benchmarkNote` / `benchmarkMissing` | 「基准为价格指数，不含成分股分红再投」；`false` | **基准口径**：沪深300 用本地指数收盘点位归一（3469.066 → 3912.0072，+12.77%），是**价格指数**、不含成分股分红再投（全收益指数会更高），因此组合相对基准的超额收益被相对高估了约分红率量级 |
| — | `rangeAndGaps` | `startDate 2016-01-04`、`endDate 2026-12-29`、`tradingDays 2670`、`unexecutedSignalsCount 0`、`suspectedGaps [2023-09-28→2023-10-09, 2026-02-13→2026-02-24]`、`note「若存在未补齐断档请以缺失列表为准」` | 期末最后一个信号日在区间内都有次日可执行，无未执行期末信号（0）。`suspectedGaps` 两条按界面约定标黄，但核查为**长假规则误报**：2023-09-29 是中秋节（规则只豁免 10-01~10-08 与春节窗口）；2026-02-16 为除夕窗口起点，前两日 02-14/02-15 为周末不在窗口内；两段实际都没有交易日的异常缺失 |
| — | `disclaimer` | 「历史回测不代表未来收益，不构成投资建议；信号日收盘计算、次日才可执行」 | 页面与接口固定返回的免责声明与前视纪律说明 |

### 5.4 复盘修复后的口径差异说明

重跑结果与 runId = 1 的差异来自复盘修复后的口径变化，而非行情数据变化（行情与 `back_factor` 未改动）：

1. **候选池打分顺序（item 4）**：因子缩尾/位次得分改为只在通过硬过滤与过滤条件的候选池内计算，候选池外标的的排名不再影响入选与权重分配 → 每期目标持仓、成交笔数与换手随之变化（调仓执行 142→141 次，订单 5,034→4,924 笔）；
2. **除权双轨股数（item 3）**：除权日只缩放复权股数 `shares_adj`，名义股数 `shares` 保持真实成交股数，卖出与整手检查用名义股数、估值用复权股数；卖光时按名义股数成交并清空持仓；
3. **T+1 与 ST 强平重入（items 1/2）**：`sellable_shares` 显式维护（收盘后更新为次日可卖股数），ST 强平退出后当日仍 ST 则进入禁买集合，直到某个收盘观察到不再 ST 才允许后续调仓信号重新入选；
4. **FIFO 口径（item 5）**：只有买入批次被全部卖完才记一个已平仓片段，部分卖出累计净回款到同一批次；因此 `closedLotCount`（2,383→2,245）、`avgHoldingDays`（25.81→21.63）与胜率/盈亏比按新口径重算。

## 6. 性能结论（摘要，详见 `2026-12-30-backtest-s1-perf.md`）

| 软目标（04 号票） | 实测（中位数/峰值） | 判定 |
|---|---|---|
| 暖缓存 < 5 秒 | 111.85 秒（3 次：112.36 / 110.17 / 111.85） | 🟡 未达标（约 22 倍） |
| 冷启动 < 20 秒 | 112.36 秒（3 次：112.36 / 112.62 / 111.85，新进程口径） | 🟡 未达标（约 5.6 倍） |
| 内存峰值 < 2 GB | 9,932.8 MB（暖进程）/ 9,915.2 MB（冷进程 run 10） | 🟡 未达标（约 5 倍） |

瓶颈：`_build_bars` 把约 390 万行（曾入选标的 × 全区间交易日）逐行物化为带 9 个 `Decimal` 字段的 `DailyBar`（约 3,500 万次 Decimal 构造），cProfile 中占 62% 累计耗时并主导内存峰值；其次为 DuckDB 全列读取/合并（16.5%）与逐代码对齐（10.6%）。优化方向（推迟/列式物化 bar、对齐向量化、只读所需列）见性能报告 §5；按票面约定软目标未达标不阻断交付，但本阶段真实大区间回测单次需约 2 分钟、峰值约 10 GB，**不建议在低内存机器上并发跑多个全区间回测**。

## 7. 范围边界：S2 / S3 / S4 未在本阶段交付

- **S2（策略拼装 UI）**：策略新建/编辑/复制/保存新版本、多选因子/权重滑杆/自定义过滤编辑、多版本对比回测——**未交付**。本阶段只有内置基准策略只读展示；
- **S3（因子检验与指标图）**：因子页、RankIC/ICIR/分位检验、个股详情页技术指标叠加/副图——**未交付**。因子与指标只有计算内核与测试；
- **S4（每日求值与推送）**：`strategy_eval` 每日流水线、自动求值、调仓差分推送、日报策略小节、`enabled`/`notify_enabled` 启用交互——**未交付**（表列已预留，恒为 0）；
- 同样不在本阶段：从 `everything` 同步持仓、目标持仓 vs 真实持仓差分、HTTP 下单或券商接口、每日推送上限相关改动；
- **支撑接口说明**：`GET /api/v1/indices` 是回测页基准下拉的只读支撑接口（08 号票交付，返回 `index_catalog.json` 指数清单），spec §10 的 API 清单未逐项列出，但属于有意保留的配套接口，本次不删除。

## 8. 改动清单、偏差与风险

### 8.1 代码改动（相对 `feat/quant-backtest-s1` d651b69）

| 文件 | 改动 |
|---|---|
| `quant/backend/app/backtest/adjust.py` | `AdjustChain` 非除权日沿用上一行因子（消除末位漂移）；新增 `_last_close` 跨段状态；文档更新 |
| `quant/backend/app/services/factor_realign.py` | 写后恒等式校验改相对误差（≤1e-9）、拒绝非有限因子；异常样例表因子列科学计数法；文案更新 |
| `quant/backend/app/realign_back_factor.py` | 新增 `--meta-dir`：`--apply` 成功后自动 `refresh_code_aliases` 并打印刷新结果 |
| `quant/backend/tests/test_backtest_adjust.py` | 新增 1 项：非除权日因子逐位一致 |
| `quant/backend/tests/test_factor_realign.py` | 新增 3 项：超大累计因子相对容差写后校验（含报告紧凑格式断言）、CLI `--meta-dir` 刷新映射、不带 `--meta-dir` 不触碰 `meta.db` |

### 8.2 报告与支撑产物

- `quant/docs/reports/2026-12-30-backtest-s1-perf.md`（性能报告）
- `quant/docs/reports/2026-12-30-backtest-s1-acceptance.md`（本报告）
- `quant/docs/reports/2026-12-30-backtest-s1-realign-dryrun.txt` / `-realign-apply.txt` / `-realign-apply-attempt1-failed.txt`
- `quant/docs/reports/2026-12-30-backtest-s1-support/`：`bench_driver.py`、`bench_cold.py`、`bench_warm.py`、`mem_probe.py`、`profile_run.py`、`bench_results.json`、`mem_probe.json`、`profile_summary.json`、`profile_cumulative.txt`、`warm_peak_working_set.txt`、`e2e_run_1.json`（票 09 首跑历史留档）、`e2e_run_11.json`（复盘修复后重跑）

### 8.3 偏差与遗留风险

1. **性能三项软目标全部标黄**（§6），瓶颈与优化方向已定位但未在本票实施；当前大规模真实回测 112s / 9.7GB，排障与资源占用需知悉。
2. **1991–1992 年源数据 `preclose` 单位异常**导致 `sh.600602`/`sh.600601` 对齐因子达到 1e41~1e80 量级（有限、无 NaN/Inf、2015+ 无偏差行）；已通过相对容差与因子沿用修复写后校验与除权判定漂移，但若未来有页面按绝对数值展示这两只票 1991–1992 的后复权价，会出现极大数字，属源数据问题，建议后续增量清洗早期异常比值。
3. **残留 90 行 `pctChg` 偏差**为源字段自相矛盾（2015+ 仅 6 行），收益链口径未跟随 `pctChg`，已逐类核查并在 §3.4 说明。
4. **auto 换码识别在真实库为 0 行**（4 对已知换码全部依赖内置 manual 清单，原因与独立核验见 §3.5），不是功能故障但需知晓「自动识别无法覆盖真实库的换码对」。
5. **`suspectedGaps` 两条长假误报**（中秋节、除夕前周末）源于 spec 规定的简化节假日窗口，未改规则，仅在本报告说明。
6. **首次 apply 校验中止**：已从备份原样恢复并复核 37 个文件 SHA-256，修复后重新 apply 与校验通过；两次备份目录内容均为原始文件，回滚用 `G:\各种资料\量化数据\data\backup\back_factor_realign_20261230\back_factor_realign_20261230-155815`。
7. 真实 `meta.db` 新增 `backtest_run` / `backtest_daily` / `backtest_order` 记录（runId 1–11，均 `done`；其中 runId 11 为复盘修复后重跑）与 `code_alias` 4 条 manual 行；未删除任何既有用户数据。
