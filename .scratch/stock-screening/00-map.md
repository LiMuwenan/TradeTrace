---
id: 00
title: 选股功能决策地图
status: done
type: map
blocked_by: []
---

# 选股功能决策地图

## Destination

一份可评审、可直接交给 `zh-to-spec` 的选股功能 spec：产品定位（发现候选 → 加入自选 → 现有规则跟踪）、四套预置方案及其默认条件/阈值、模块边界与复用方式、计算与数据访问策略、API 与页面交互、验收与测试口径。

实现代码不在本 map 范围。map 完成时交给 `zh-to-spec`，产出 `quant/docs/specs/2026-11-28-quant-stock-screening.md`，再按 spec 拆实现票。

## Notes

- 领域：`quant/`。只读行情，不接交易，不输出买卖建议。
- 词汇以根 `GLOSSARY.md` 为准；股票筛选、筛选方案、命中、候选列表的定义见 02 号票与 glossary。
- 本仓库 tracker 是 local markdown：map = 本文件；child ticket = 同目录 `NN-*.md`；`blocked_by` 表达 blocking；`status: doing` 即 claim。
- 每个 session 最多解决一个 ticket（research 除外）；解决后把答案写进 ticket 的 `## Resolution`，`status` 改成 `done`，并在本 map 的 Decisions so far 加一行。
- 本仓库没有 `research/<name>` branch 约定：research 产物写到 `.scratch/stock-screening/research/`，由 ticket 链接，不推送 branch。
- 已确认的产品前提见 01 号票；后续 ticket 不得默默推翻它，要推翻先回写 01。

## Decisions so far

- [选股功能的第一版定位与边界](01-screening-baseline.md)：spec 终点；硬过滤 + 轻量排序；发现→自选→预警；只用现有日线；新 `/screen` 页；命中=当日满足；四套预置方案；单只加自选；默认排除 ST/停牌/数据不足/低成交额/2 元以下。
- [选股相关术语与边界](02-screening-domain-language.md)：对外叫「股票筛选」；命中=当日状态、触发只给规则；一方案一行；只当日快照；禁用「策略」；加入自选后现有 watchlist 规则自动覆盖（A），页面须提示。
- [选股是新模块还是扩展规则模块](03-module-boundary.md)：新 `screening` 服务；提取共享信号内核 `signals.py`；`ParquetStore` 负责横截面读取；v1 不建表；独立 API 与 `/screen` 页面。见 ADR 0013。
- [四套预置方案的条件与默认参数](05-preset-rules.md)：共享硬过滤五项；趋势 N=60/量比≥1；超跌 N=20/15% + 止跌确认；放量 k=2.5/上涨/低位/换手≥2%；低估值 E/P 前 20% + 排除最小 30% 市值。
- [排序分与结果字段](06-ranking-and-fields.md)：每套按核心信号排；同分按成交额/代码；最多 100 条带 total；字段含命中依据；默认推荐排序 + 前端本地排序。
- [全市场计算策略与性能](07-compute-strategy.md)：请求时算 + 进程内缓存，不预计算不建表；单方案 P95 ≤1s；逐只读取外推约 18 分钟，已排除。
- [选股页面交互与加入自选](09-page-ux.md)：工作区侧栏 `/screen`；四方案 Tab + 参数行 + 100 行表格；显式「开始筛选」；URL query 保持条件；0/少量/上千条状态矩阵；加入自选行保留并提示规则覆盖。
- [选股 API 与持久化](08-api-and-persistence.md)：`GET /screenings` 元数据 + `GET /screenings/{preset}` 运行；GET + query 参数；统一响应含 total/returned/truncated/ranking；400/404/503；LRU 缓存；不建表。
- [验收与测试口径](10-acceptance.md)：两层 seam + 页面人工清单；CI 只跑合成 fixture；缓存用 monkeypatch 验命中断言；性能只出报告，不作验收门槛。
- [把决策收束成选股 spec](11-spec-handoff.md)：产出 `quant/docs/specs/2026-11-28-quant-stock-screening.md`，覆盖四套方案、硬过滤、排序、API、页面状态、测试 seam 与数据陷阱。
- [四类预置选股方案的规则研究](04-screening-rules-research.md)：低估值有较强实证但须用 E/P 并排除最小 30% 市值；突破用收盘价 + 量比 ≥1.0；超跌存在期限错配；放量只能当“关注度雷达”。

## Not yet specified

- 与日报、通知的关系：v1 明确不推送；未来是否进日报未定。
- 05 的默认阈值需要更长历史校准；v1 先标注“未校准”，页面已按 0–10 条与上千条设计空态/截断。
- 北交所数据质量、是否默认排除。

## Out of scope

- 交易、持仓、收益统计、做T（属于 `everything/`）。
- 盘中实时选股、实时行情。
- 买卖点、投资建议、策略回测、组合调仓。
- 财务明细、行业分类、资金流、第二数据源。
- 多用户、登录、权限、配额。
- 选股结果推送/预警；v1 不产生通知。
- Android / iOS 页面；先做 Web。
- 用户自定义表达式引擎；v1 只做预置方案 + 少量可调参数。
