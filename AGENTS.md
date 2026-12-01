# TradeTrace 仓库 — 项目边界与协作约束

本仓库包含两个**独立项目**，本文件只规定两者之间的边界，各自内部规则以子目录的 `AGENTS.md` 为准：

| 项目 | 目录 | 技术栈 | 职责 |
|---|---|---|---|
| 交易记录 everything | `everything/` | Expo SDK 58 / React Native / TypeScript | 账户、股票、交易流水、做T、收益统计、坚果云同步 |
| 量化数据平台 quant | `quant/` | Python 3.11+ / FastAPI / Vue 3 / DuckDB / SQLite | 行情数据、预警规则、股票筛选、均线位置、日报与通知 |

## 1. 边界原则

- **两个项目各自独立构建、独立运行、独立部署**。任何一方都不得依赖另一方的源码、目录结构或构建产物。
- **一切交互只通过显式接口进行**：HTTP REST API、WebSocket（以及后续明确约定的流式接口）。除此之外的耦合方式一律禁止：
  - 禁止跨项目 `import` / 引用对方源码或配置文件；
  - 禁止直接读写对方的数据库、行情文件、`outputs/` 目录或日志；
  - 禁止在对方仓库内放置本方代码，或在 `everything/` 中内嵌 Python 脚本。
- **数据所有权清晰**：行情、预警规则、筛选与回测结果归 `quant`；账户、交易、做T、收益记录归 `everything`。需要另一方的数据时，通过接口请求，不做本地镜像复制。
- **当前阶段尚未对接**：`everything` 先保持本地存储（SQLite 经 `db/` 层读写，`repository.loadState` 与 `db/store.commitTradeState` 是唯一预留替换点），未完成协议约定前不得在页面里直接发起后端请求。

## 2. 先约定协议，再开发功能

任何跨项目功能，**必须先形成书面数据协议，评审通过后才开始写代码**，顺序为：

1. 写协议文档 → 2. 双方确认字段与语义 → 3. 后端实现接口 → 4. 前端接入 → 5. 联调验证。

协议文档统一存放在仓库根目录 **`docs/protocols/`**，命名 `YYYY-MM-DD-<主题>.md`（例如 `2026-10-23-交易记录同步.md`）。

协议至少写清以下内容：

- **接口清单**：路径、方法、用途，统一前缀 `/api/v1`；
- **请求 / 响应结构**：字段名、类型、必填性、取值范围与默认值；
- **数据语义**：与 `everything` 领域口径对齐（`shares` 正=买入负=卖出、`cost` 计算方式、做T分摊、建仓周期），金额与股数的精度、单位；
- **时间与编码**：时间为 ISO 8601 UTC 字符串，文本 UTF-8，JSON 字段使用 camelCase；
- **错误约定**：HTTP 状态码 + 统一错误体 `{ code, message }`；
- **分页与增量**：分页参数、增量同步游标（如 `updatedAt` / `since`）；
- **实时通道**：若使用 WebSocket，写明连接地址、鉴权方式、消息类型、心跳与断线重连策略；
- **兼容策略**：字段新增/废弃规则、版本演进方式。

## 3. 协议变更纪律

- 已约定的字段**不得单方面改名、改类型或改语义**；必须变更时，先改协议文档，再同步双端实现，并在文档中记录变更原因与兼容处理。
- 接口实现与协议文档不一致时，以文档为准；确实要偏离，先更新文档。
- 联调阶段发现的协议缺陷，回写文档后再改代码，不允许“代码先行、文档落后”。

## 4. 禁止事项

- 不在 `everything/` 中复制 `quant` 的业务逻辑（行情计算、预警与筛选等），只消费接口结果。
- 不在 `quant/` 中复制 `everything/` 的账户与交易领域逻辑。
- 不使用共享 SQLite、共享文件目录、进程内调用等方式替代 API。
- 不在未约定协议的情况下新增跨项目请求、字段或事件。

## 5. 提交与文档管理

- 协议文档与双端实现按逻辑单元分别提交，提交信息说明涉及哪一侧。

### 5.1 文档归属：按作用域分层

文档按**作用范围**决定存放位置，同一类文档只在一个层级出现：

| 作用域 | 位置 | 放什么 |
|---|---|---|
| 全仓库 | 根 `GLOSSARY.md`、根 `docs/` | 术语表、ADR、跨项目协议、Agent 协作约定、会话日志与归档 |
| 单项目 | 各项目自己的 `docs/` | 只对该项目成立的产品规划、spec、计划、执行记录、验收与性能报告 |
| 过程态 | `.scratch/<feature>/` | 决策地图、ticket、research；纳入 git，但不进 `docs/` |

判定顺序：是否同时约束 `everything/` 与 `quant/` → 是则放根目录；否则是否只服务一个项目 → 是则放该项目 `docs/`；否则说明还在讨论或拆分 → 放 `.scratch/`。

- **根目录 `docs/`** 只保留 `adr/`、`protocols/`、`agents/`、`agent-log/`、`conversation-archive/`。ADR 全仓库连续编号，即使只影响单个项目也不按项目拆分；协议文档必须跨项目；`GLOSSARY.md` 是全仓库唯一词汇表。
- **项目 `docs/`**：规划与执行放 `docs/plans/`、`docs/execution/`，命名 `YYYY-MM-DD-<主题>.md` 且规划与执行同名成对；规格、验收报告和截图按项目需要放 `docs/specs/`、`docs/reports/` 或 `docs/product/`。新增项目按同样结构自建，不把项目文档堆到根目录。
- **`.scratch/<feature>/`** 是过程产物；ticket 关闭后定稿的口径必须进入对应项目的 spec 或 ADR，`docs/` 里不再放第二套待办列表。

### 5.2 移动与引用

- 一份文档只有一个家：调整归属时用移动，不复制副本。
- 移动时同步更新引用（`AGENTS.md`、`README.md`、`docs/agents/issue-tracker.md` 以及相关 ticket），并检查相对路径与链接是否仍成立。
- 不把定稿文档散落在源码目录，也不把过程文档混进 `docs/`。

## 6. Git 执行准则（全仓库强制）

本节对 `everything/` 与 `quant/` 同时生效。子目录 `AGENTS.md` 只能在此基础上补充项目特有约束（分支名、禁止提交的文件类型等），**不得放宽或违背本节**；两处规则冲突时以本节为准。

- **禁止 reset／破坏性回退**：不得执行 `git reset`（含 `--hard`、`--soft`、`--mixed`）、`git checkout -- .`、`git restore .`、`git clean -fd` 等会丢失工作区或历史的操作。确需回退时先用文字说明原因与影响范围，取得用户明确授权后再执行。
- **按 task 小步提交**：以规划文档中的 task 为单位（`everything/` 见 `docs/plans/`，`quant/` 见 `.scratch/quant-p0/` 下的 ticket），每完成并验证一个 task 就提交一次；不把多个 task 攒成一次提交，也不把一个 task 拆成无意义的碎提交。
- **可以提交**：完成并验证一个 task 后，AI 可直接提交，不需要逐次征求同意；推送仍按下方「不擅自 push」执行。
- **提交前先看清改动**：先执行 `git status` 与 `git diff`，再按文件逐个 `git add`，避免误提交行情数据、构建产物、截图或敏感信息。
- **提交信息**：一句话说明该 task 做了什么，并与规划文档中的 task 描述对应。
- **不擅自 push**：除用户明确要求外不推送远程；禁止向 `main` 强推。
- **不跳过钩子**：不得使用 `--no-verify` 等方式绕过 hooks；钩子失败先定位并修复问题。

## Agent skills

### Issue tracker

Issues 以 local markdown 存放在 `.scratch/<feature>/`，一个 ticket 一个文件。See `docs/agents/issue-tracker.md`.

### Domain docs

single-context：根目录 `GLOSSARY.md` + `docs/adr/`。See `docs/agents/domain.md`.
