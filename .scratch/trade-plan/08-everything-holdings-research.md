---
id: 08
title: everything 持仓与成本口径现状
status: todo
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