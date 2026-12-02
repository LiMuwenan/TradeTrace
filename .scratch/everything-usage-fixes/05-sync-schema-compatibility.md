---
id: "05"
title: 新增转账表后的库版本与同步兼容
status: done
blocked_by: []
type: research
---

## Question

转账要新增一张表并提升 `user_version` / `schemaVersion`。需要查清现有机制会怎么反应：

1. `db/schema.ts` 的建表与 `user_version` 迁移逻辑：老库打开时如何补表，是否需要显式迁移步骤。
2. `sync-file.ts` 的 `isSchemaCompatible` 判定依据是什么：版本号相等、还是允许低版本读高版本？
3. 旧版本 App 下载到含 `transfers` 表的新库时会发生什么：拒绝、只读、还是静默丢弃新表数据后回传覆盖云端？
4. 上传前的版本比较与 `.bak` 回滚路径，对新增表是否仍然成立。
5. 坚果云上已存在的旧库，升级后首次启动会不会触发「文件无法作为数据库打开」或 schema 校验失败。

产出 `research/sync-schema-compatibility.md`：列出实际代码路径、判定条件与风险点，给出「必须做什么才能安全升版」的结论。不要改代码。

## 验收

- 每个问题都有代码位置与行为结论，不靠推断。
- 明确指出是否存在「旧版本覆盖新库导致丢转账」的窗口。
- 给出升版必须配套的最小改动清单（供 spec 引用）。

## Resolution（2026-12-02）

产物：[research/sync-schema-compatibility.md](research/sync-schema-compatibility.md)（只读调研，未改代码）

1. **纯加表不用写迁移分支**：`ensureSchema` 在版本落后时重跑整段 `IF NOT EXISTS` DDL，老库自动补表并推进版本。但 `schema.ts:3` 注释承诺的迁移分支实际不存在，全仓无 `ALTER TABLE`。
2. **`isSchemaCompatible` 是严格相等**（`sync-file.ts:35`），双向都拒。升版后新 App 拉不下自己升级前的云端备份，文案让用户「把两端升级到同一版本」，单设备用户无解。
3. **丢转账窗口存在**：旧 App 下载被 `sync.ts:91` 拒死 → 其本地库必然 v1 且无 `transfers`；而「上传到云端」按钮（`settings.tsx:326`）无二次确认、`pushToCloud` 不读云端版本，一次点击即用 v1 库覆盖云端 v2 库。丢的是云端那份，升级设备本地还在则可补回。
4. **必须同版落地**：放宽下载兼容（允许 `remote < local`）与上传前置守卫必须一起发，否则新 App 会把被旧设备降级的库当旧数据拉回本机，窗口扩大。
5. `.bak` 在 `store.ts:140` 成功即删，不能当回滚点；建议改为下次成功启动后再删。

**留给 spec 的技术约束**：`SCHEMA_VERSION` 1→2 加 `transfers` 表；`sync-file.ts` 改方向性兼容；上传前读远端 `schemaVersion` 再决定（当前 WebDAV 无 PROPFIND，需先下载读版本或加 sidecar，二选一由 spec 定）；`load.ts` / `persist.ts` / `test-helpers.ts` 补新表接线。

> 附带发现：上传不校验云端版本是**既有风险**，与本次转账改造无关也会触发，spec 里应单列一条。
