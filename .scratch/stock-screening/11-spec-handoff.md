---
id: 11
title: 把决策收束成选股 spec
status: done
type: task
blocked_by: [02, 03, 05, 06, 07, 08, 09, 10]
---

## Question

把 map 中已经解决的决策收束成一份可评审、可拆票的 spec。

## 前置（全部已关闭）

01 定位、02 术语、03 模块边界、04 规则研究、05 预置方案、06 排序与字段、07 计算策略、08 API、09 页面、10 验收均已完成；本票只剩“写 spec”，不再访谈。

## Resolution（2026-11-28）

spec 已写入 `quant/docs/specs/2026-11-28-quant-stock-screening.md`，按 `zh-to-spec` 模板包含 Problem Statement / Solution / User Stories / Implementation Decisions / Testing Decisions / Out of Scope / Further Notes。

- 前置 01–10 全部关闭，本票未新增访谈。
- 四套方案、硬过滤、排序、API、页面状态、测试 seam、性能报告与数据陷阱均已收进 spec。
- 未决事项留在 spec 的 Further Notes：阈值校准、日报集成、自定义方案、行业中性化、北交所专项。

## 交付

`quant/docs/specs/2026-11-28-quant-stock-screening.md`，用 `zh-to-spec` 的模板：

- Problem Statement / Solution / User Stories
- Implementation Decisions：模块边界、数据访问、API、页面、持久化
- Testing Decisions：seam、fixture、性能目标
- Out of Scope：与本 map 的 Out of scope 对齐
- Further Notes：数据陷阱、免责声明、已知风险

## 要求

- 不再访谈；只综合本 map 已关闭的 ticket。
- 02 号票定义的新词先写进 `GLOSSARY.md`，spec 使用同一套词汇。
- 如果某个决定改变了 01 号票的前提，先回写 01 并在 map 的 Decisions so far 说明，不得在 spec 里静默改口。
- 完成后把本 ticket 标 `done`，map 标 `done`，并在 map 里指向 spec。
