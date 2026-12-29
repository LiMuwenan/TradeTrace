---
id: 04
title: 持仓与成本同步协议
status: todo
type: grilling
blocked_by: [02, 03, 08]
---

## Question

按仓库「先协议后代码」规则，在 `docs/protocols/` 写一份持仓同步协议：quant 的离场提醒需要从 `everything` 拿到哪些持仓事实，怎么拿？

要定的事：

- quant 离场提醒需要哪些字段：代码、数量、成本价口径、建仓日期、是否做T影响成本、账户维度。
- 这些数据在 `everything/` 里现在以什么口径存在，见 08 号票调研。
- 拉取还是推送：everything 提供 HTTP 接口由 quant 拉取，还是 everything 主动推送；增量游标。
- 鉴权与局域网部署（ADR 0003）怎么处理。
- 字段语义：成本是否含费用、做T 分摊、建仓周期、多账户怎么聚合。
- 更新频率，以及拿不到持仓时提醒如何退化为不依赖持仓的模式。

只定协议，不写实现；协议写好后在 map 的 Decisions so far 记一行。