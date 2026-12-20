---
id: 08
title: everything 持仓与成本口径现状
status: done
type: research
blocked_by: []
---

## Question

`everything/` 现有的持仓、成本、做T 与建仓周期口径是什么，能否支撑 04 号票的同步协议？

调研范围：`everything/` 的领域文档与代码（根 `GLOSSARY.md` 相关词条、`everything/AGENTS.md`、`everything/docs/`、db 层与 repository）。

要整理：

- 持仓数据以什么结构存储，按代码还是按账户聚合。
- 成本价怎么算：是否含费用、做T 分摊、建仓周期。
- 一只股票是否可能同时有多个建仓周期，清仓后再买怎么记。
- 有没有现成的对外接口或可直接复用的查询函数。

产出写到 `.scratch/trade-plan/research/everything-holdings.md`，由本票链接，供 04 号票使用。

## Resolution（2026-12-20）

调研产物：[everything-holdings.md](research/everything-holdings.md)

要点：

- 持仓不存储，由 `transactions` 流水的 `shares` 累加推导；建仓周期 0→正开始、回 0 重置；做T不切分周期、不影响持仓股数与周期成本。
- 持仓成本 `avgCost = |当前周期累计费用 ÷ 持有股数|`，净现金流口径，含手续费，卖出盈利会拉低票面成本；不是加权买入均价。
- 同一代码可挂多个账户、各自独立周期与成本；代码是 6 位裸码（可能空串），与 quant 的 `sh.600519` 格式需归一；软删除墓碑需过滤。
- `everything` 是纯客户端：本地 SQLite 唯一真相源、坚果云整库同步、无对外 HTTP 服务；现有跨项目通道是它 `GET` quant。同步只能由 `everything` 主动 `POST` 推送。
- 无现成对外接口或导出；`stockCycleSummary` 是 app 内纯 TS 函数，不返回周期起始日。
- **发现口径矛盾**：GLOSSARY / AGENTS 说股息不计入当前周期成本摊薄，但 `stats.ts` 把股息计入 `currentCycleCost`（影响 `avgCost` 与持仓收益），需用户确认以哪边为准。
- 对 04 的建议：由 `everything` 算好按代码聚合的持仓快照推送，quant 只消费不重算。