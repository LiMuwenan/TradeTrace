# 02: quant 接收持仓快照与读取

**What to build:** quant 实现《持仓与成本同步协议 v1》的接收侧：`everything` 推送整份分账户持仓快照后，quant 在 `meta.db` 只保存一份当前快照（整份原子替换、不留历史），按代码合并出「这只票一共持有多少、成本多少、周期从哪天开始」；同时提供 quant 页面读取当前快照与新鲜度的接口。重试、旧队列、空持仓、非法代码、重复行都不能破坏已有快照或误写持仓。

规格依据：`docs/protocols/2026-12-20-持仓与成本同步协议.md`（v1 全文）与 `quant/docs/specs/2026-12-21-quant-trade-plan.md`（持仓快照接收、API 契约 → 持仓）。

**Blocked by:** None（can start immediately）

**Status:** done

- [x] `POST /api/v1/holdings/snapshot` 按协议接收：`accepted` 整份替换当前快照；同一 `snapshotId` 重推返回 `duplicate` 不改写；`generatedAt` 更早或相等的异 id 快照返回 `stale`、返回当前生效快照信息且不改写；`holdings: []` 合法并清空当前快照
- [x] 成功响应含 `schemaVersion`、`outcome`、当前生效快照的 `snapshotId` / `generatedAt` / `storedAt` / `rowCount` / `codeCount` / `accountCount` / `skipped`
- [x] 校验与错误：缺必填 / 类型不符 → 400；请求体超 1 MB → 413；`schemaVersion` 非 1、`shares` 非正整数、`avgCost < 0`、`holdings` 内重复 `(accountId, code)`、`cycleStartDate` 非法日期 → 422 整批拒绝且旧快照不变；写失败 → 500 且保持上一份快照；错误体 `{code, message}` 不含本地路径、文件名或堆栈
- [x] 代码归一：6 位裸码按现有归一规则转 `sh./sz./bj.`；无法归一的行进响应 `skipped`（`reason: invalidCode`）不拒整批；缺代码持仓进 `unmapped` 只作提示，不保存为持仓
- [x] 只保存当前一份快照：元数据 + 按 `(accountId, code)` 的明细行（`accountName`、`name`、`shares`、`avgCost`、`cycleCost`、`cycleStartDate`）；写入串行且整份原子，失败时上一份逐行不变
- [x] 按代码合并读取公式唯一：`shares` 求和、`cycleCost` 求和、`avgCost = |ΣcycleCost| ÷ Σshares`（四舍五入 4 位）、`cycleStartDate` 取最早、`name` 取 `shares` 最大那条；跨账户一正一负 `cycleCost` 的结果不等于各账户 `avgCost` 的加权平均
- [x] `GET /api/v1/holdings` 返回按代码合并后的持仓（含分账户明细）与 `generatedAt`、`storedAt`、`stale`、`synced` 状态；从未同步时 `synced: false`、不返回伪造持仓
- [x] 新鲜度：`generatedAt` 与服务器 UTC 时间差超过 7 个自然日标 `stale: true`，不阻止读取与使用；quant 不轮询、不主动拉取、不因陈旧清空快照
- [x] HTTP 级测试覆盖上述全部行为（含重复 `(accountId, code)` 422、重复 `snapshotId`、旧快照 `stale`、空持仓清空、非法代码 `skipped`、跨账户合并公式、从未同步读取）
- [x] 全量后端测试保持通过

## 备注（2026-12-21）

- 实现：存储 `quant/backend/app/storage/holdings_store.py`（`holding_snapshot` 单行 + `holding_row` 明细，`BEGIN IMMEDIATE` 事务内判重/判旧/整份替换）、服务 `quant/backend/app/services/holdings.py`、路由 `quant/backend/app/api/holdings.py`，表结构加入 `meta_db.SCHEMA`。
- `POST` 成功响应在 `{code, message, data}` 信封内；`duplicate` / `stale` 同样返回 200 与当前生效快照信息（含当时保存的 `skipped`）。`unmapped` 存进快照元数据仅作提示。
- 错误码：`generatedAt` 非法时间或 `dataRevision < 0` 按语义校验返回 422；`code` 非字符串 422；`(accountId, code)` 同时按原始写法与归一后代码判重，重复即 422 整批拒绝。写失败返回 500 固定文案「持仓快照保存失败，请稍后重试」。
- `GET /api/v1/holdings` 返回 `{ synced, generatedAt, storedAt, stale, items, unmapped }`；`items` 按 `code` 升序，每项含 `code`（归一后）/ `name` / `shares` / `avgCost` / `cycleCost` / `cycleStartDate` / `accounts`（按 `accountId` 升序，含 `accountId`、`accountName`、`name`、`shares`、`avgCost`、`cycleCost`、`cycleStartDate`）。
- 全量后端测试：595 passed。
