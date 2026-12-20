---
id: 04
title: 持仓与成本同步协议
status: done
type: grilling
blocked_by: []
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

## Resolution（2026-12-20，用户确认）

协议定稿：[docs/protocols/2026-12-20-持仓与成本同步协议.md](../../docs/protocols/2026-12-20-持仓与成本同步协议.md)（v1）。

- **载荷粒度：只推分账户明细**（用户选择）。`everything` 对每个 `(accountId, code)` 推一条当前持仓：`shares`、`avgCost`、`cycleCost`、`cycleStartDate`；quant 收到后按代码加总（`shares`、`cycleCost` 相加，`avgCost = |ΣcycleCost| ÷ Σshares`，起始日取最早），不重算建仓周期。
- **成本与字段**：只透传当前周期 `avgCost` + `cycleStartDate`（用户选择）；不加 `totalAvgCost`、不加加权买入均价；做T 不影响股数/成本，不单列字段。
- **方向与幂等**：`everything` 主动 `POST /api/v1/holdings/snapshot`，整份替换、只含 `shares > 0`，快照里没有的即已清仓；`snapshotId` 判重、`generatedAt` 判新旧（`dataRevision` 跨设备不单调，只作追溯）。响应沿用 quant 现有 `{ code, message, data }` 信封。
- **鉴权**：延续 ADR 0003，无鉴权，靠家庭局域网隔离；协议里记下风险与「开放公网/多用户前先补鉴权」的约束。
- **推送时机与退化**：启动/回前台、导入或数据变更后防抖、设置页手动按钮；从未同步 → 依赖持仓的离场提醒不启用并明示「尚未同步持仓」，既有规则预警照常；超 7 个自然日标陈旧但继续用。
- 根 `GLOSSARY.md`：「持仓」条校正为 quant 仅消费快照，并新增「持仓快照」词条；「股息」口径以 08 号票确认的代码口径为准，无需再改。