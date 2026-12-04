---
id: 02
title: 行业快照的存储与读取
status: done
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

## Resolution

2026-12-04 定稿。**统一落在 `meta.db`**（用户选择统一管理），不建 JSON 字典；审计写同一库的新表。

### 表结构

```sql
-- 行业节点：当前生效的一级/二级/三级。导入时整表替换，不留历史
CREATE TABLE IF NOT EXISTS industry_node (
    code        TEXT PRIMARY KEY,              -- 6 位分类代码
    level       INTEGER NOT NULL CHECK (level IN (1, 2, 3)),
    name        TEXT    NOT NULL,
    parent_code TEXT,                          -- 一级为 NULL
    index_code  TEXT                           -- 申万指数代码，可空
);
CREATE INDEX IF NOT EXISTS idx_industry_node_parent
    ON industry_node (parent_code);

-- 个股当前所属三级行业；没有行业的股票不写行
CREATE TABLE IF NOT EXISTS stock_industry (
    code     TEXT PRIMARY KEY,                 -- sh.600519
    sw3_code TEXT NOT NULL REFERENCES industry_node(code)
);
CREATE INDEX IF NOT EXISTS idx_stock_industry_sw3
    ON stock_industry (sw3_code);

-- 每次导入尝试一行（含失败），同时作为快照版本的依据
CREATE TABLE IF NOT EXISTS industry_import (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    imported_at   TEXT    NOT NULL,
    source        TEXT    NOT NULL CHECK (source IN ('cli', 'web')),
    file_name     TEXT,
    sha256        TEXT,
    file_rows     INTEGER,
    written_rows  INTEGER,
    warning_count INTEGER,
    added         INTEGER,
    changed       INTEGER,
    removed       INTEGER,
    coverage      INTEGER,
    elapsed_ms    INTEGER,
    result        TEXT    NOT NULL CHECK (result IN ('ok', 'failed')),
    detail        TEXT
);
```

schema 直接加进 `meta_db.py` 的 `SCHEMA`（全部 `IF NOT EXISTS`，无需迁移脚本）。

### 写入

- 单事务整表替换：`BEGIN IMMEDIATE` → `DELETE FROM stock_industry` → `DELETE FROM industry_node` → 批量插入 → 写 `industry_import` → `COMMIT`；任何异常 `ROLLBACK`，旧快照原样可用。
- 成功与失败都写 `industry_import`：失败行 `result='failed'`，`detail` 记原因。
- 先删子表再删父表，避免外键顺序问题。

### 读取

- 新增 `app/services/industry.py`：`snapshot(conn)` 返回不可变快照（节点字典、`parent_code` 子索引、`code → sw3_code`）。
- 进程内缓存，缓存键 = `SELECT MAX(id) FROM industry_import WHERE result = 'ok'`；每次取用先查这个 id，变化才重载。**不用文件 mtime**。
- 「上次导入时间」= 最近一条 `result='ok'` 的 `imported_at`。

### 语义

- 股票无行业：`stock_industry` 无行，接口返回 `null`，前端显示「—」，不写「未分类」。
- 个股表只存三级代码，名称从 `industry_node` 反查；改名只改一处。
- `meta.db` 随整库同步：恢复旧库会带回旧行业，属预期行为。

### 完成标志

三张表进入 `meta_db.SCHEMA`、快照读接口与缓存键、导入事务、审计写入，四件齐备。
