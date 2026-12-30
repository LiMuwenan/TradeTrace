---
id: 07
title: 计划提醒与现有规则引擎的边界
status: todo
type: grilling
blocked_by: [05]
---

## Question

参照 ADR 0013（筛选与规则分家），交易计划的提醒是新模块还是扩展 `alert_rule`？

要定的事：

- 归属：给 `alert_rule` 加方向（买/卖）与持仓上下文，还是新建独立模块与表。
- 「持有中」状态与既有 `alert_rule` 触发态、`rule_state_event` 的关系，是否复用边沿触发、静默回放、幂等重跑、每日推送上限。
- 计划状态来自 quant、持仓来自同步时以谁为准；同步到的持仓消失或数量变化时，计划怎么收口。
- 提醒文案与日报「行动条 / 观察条」如何容纳离场提醒。

> **2026-12-30 口径更新**：每日推送条数上限已被取消（见根 `docs/adr/0024-remove-daily-notification-limit.md`，取代 ADR 0009 的上限决策）。本票设计交易计划提醒时**不再复用「每日推送上限」配额拦截**；防刷屏用入场/离场边沿触发与状态幂等。另：quant 组合策略的调仓提醒已归 `quant-platform` 08 票（独立表 `strategy_eval_run`/`strategy_target_item`），交易计划提醒与它分模块并行、带来源标签，不合并指令。