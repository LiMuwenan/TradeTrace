# 09: 真实数据修复执行、全量回归、性能与验收报告

**Spec:** `quant/docs/specs/2026-12-30-quant-backtest-kernel.md`（Implementation Decisions §2–§3、Testing Decisions 性能与真实数据验收、Further Notes 真实数据保护与运行环境注意）

**What to build:** 在本地真实数据环境上把 S1 真正跑起来：安全地对真实 Parquet 执行一次 `back_factor` 对齐重算（留完整可回滚备份）、刷新换码映射、跑通全量测试与前端构建，并用内置基准策略跑出第一份真实组合回测与性能报告。向用户交付明确的备份位置、对账数字与核心回测结果。

**Blocked by:** 08: 最小回测页（前端端到端）

**Status:** ready-for-agent

- [ ] 环境确认与依赖声明：核对 `quant` 后端 `pyproject.toml` 已显式声明 `numpy` 且 pandas 约束与本地 conda `lianghua`（pandas 3.1.1）不冲突；在交付报告中写明运行/测试环境路径与 Python/pandas/numpy/DuckDB 版本（测试用 `.venv` 的 pytest 或已在 `lianghua` 配好 pytest 的环境，不未经用户同意改全局环境包）。
- [ ] 运行前检查代码无跨项目耦合：回测与因子代码不 import `everything` 源码、不读取对方数据库；存储层以外没有直接拼 DuckDB SQL 读 Parquet 的代码（全局 grep/检查确认）。
- [ ] 真实 Parquet `back_factor` 对齐重算（对 `config/config.toml` 指向的真实 `parquet_dir`）：
  1. 先执行 **dry-run**，把重算前后对账报告（含重算前 `close×bf` 与 `pctChg` 偏差 >0.5pp 行数、302132 等换码股跳变样本、预计写入年份与总行数）输出到报告文件或临时目录，确认行数与非因子列无变更；
  2. 执行 `--apply`，确认时间戳备份目录已完整生成且每个备份文件 SHA-256 与原文件一致，然后原子替换写入；向用户明确报告**备份目录完整路径**（用于需要时人工回滚）；
  3. 写后抽查真实 Parquet 不变量：`close × back_factor` 与 `preclose` 收益链一致、无 302132 式单日 5.97 倍因子跳变；重算后触发一次换码映射刷新并核对 `code_alias` 表内 manual 4 对映射正确、auto 识别正常落库。
- [ ] 全量测试与构建回归：`quant` 后端全量 pytest 全部通过（含本 S1 接缝 1/2/3 与此前全部 534 项既有测试，无跳过无删断言掩盖问题）；`quant/web` `npm run build` 通过；若有权限/钩子拦截导致临时目录清理报错，按仓库惯例区分报告，不能跳过断言。
- [ ] 真实库端到端回测验证：用内置基准策略（v1）在真实库通过 HTTP 接口或应用内服务提交一次回测（区间默认 `2016-01-01` 至最新交易日，基准沪深300 `sh.000300`，`includeGross=true`），确认后台任务正常完成 `done`、无报错中断，沪深300 基准曲线非空且数据来自本地已落盘指数；接口返回的分页订单、净值序列与数据边界声明齐全（含已合并换码簇数）。
- [ ] 交付性能报告 `quant/docs/reports/YYYY-MM-DD-backtest-s1-perf.md`：记录机器/CPU/内存、Python 与 pandas/numpy/DuckDB 版本、数据规模（行数/标的数/区间）、冷缓存与暖缓存各跑 3 次的耗时与峰值内存；对照 04 软目标（暖缓存 <5 秒、冷启动 <20 秒、内存峰值 <2 GB），超目标处标黄并给出一句瓶颈分析与后续优化方向，不因超软目标阻断交付。
- [ ] 交付验收报告 `quant/docs/reports/YYYY-MM-DD-backtest-s1-acceptance.md`（若当日已有同名加后缀区分，不覆盖旧报告）：
  - 记录备份目录路径、dry-run 与 `--apply` 对账结果（修复前后偏差行数对比）；
  - 记录全量 pytest 与 `npm run build` 结果、接缝 1/2/3 覆盖摘要；
  - 附内置基准策略真实回测核心结果表（区间、总收益/CAGR、最大回撤、沪深300 收益与超额、夏普、单边年换手率、胜率、平均现金占比、无成本对照年化、拒单/部分成交原因分布笔数）；
  - 摘录六项数据边界声明内容并解释本次回测中行业未参与、价格为 `preclose` 链收益、基准为不含分红的价格指数等含义；声明「历史回测不代表未来收益，不构成投资建议」；
  - 明确标注 S2（策略拼装 UI）、S3（因子检验与指标图）、S4（每日求值与推送）未在本阶段交付。
