---
id: 02
title: 行业快照的存储与读取
status: todo
type: grilling
blocked_by: [01]
---

# 行业快照的存储与读取

## Question

当前这份行业归属存在哪、长什么样、消费方怎么读、导入后怎么失效。只保快照意味着不需要历史表，但仍要决定它与 `meta.db`、`data/meta/*.json` 的分工。

## 已定约束

- 只保当前快照，**不留导入批次历史**（01 号票已定整表替换）。
- 行业不是行情：不写 Parquet，不进 `data/market/`。
- 消费场景：温度页（04）、行业内估值分位（05）、日报行业异动（06）。三处必须读同一份数据。

## 要决定的事

1. **落点**：`meta.db` 新表，还是 `data/meta/industry.json` 字典。权衡：原子写入、查询便利、与 `stock_names.json` 的既有做法是否一致、坚果云同步备份是否天然覆盖。
2. **结构**：`industry_node(code, level, name, parent_code, index_code)` + `stock_industry(code, sw3_code)` 两张表，还是把一/二/三级名称冗余进个股表（读取少一次 join，但改名要全表重写）。
3. **读路径**：每次请求查库，还是进程内缓存 + 导入后失效。缓存键是什么、并发导入时怎么避免读到半份数据。
4. **缺省语义**：股票没有行业时，接口返回 `null`、空字符串还是 404；前端展示「—」还是「未分类」。
5. **与 `meta.db` 备份的关系**：若落 `meta.db`，现有整库同步会连带行业，是否接受；若落 JSON，是否需要单独备份。
6. **写入原子性**：先写临时文件/事务再替换，还是直接覆盖；失败时如何保证旧数据可用。

## 完成标志

schema 或 JSON 结构、读写接口签名、缓存与失效规则、缺省语义，四件齐。

## 备注

- 现有用户记录库 schema 见 `quant/backend/app/storage/meta_db.py`；字典类缓存的既有做法见 `data/meta/stock_names.json`。
