# TradeTrace App

证券交易记录应用，React Native + Expo 实现，运行在 **Android** 上。属于 TradeTrace 项目（与 `lianghua` 量化平台合并后的交易记录端）。

## 技术栈

| 层 | 选型 |
|---|---|
| 框架 | Expo SDK 58 / React Native 0.88 / React 19 |
| 路由 | Expo Router（`src/app` 文件式路由） |
| 语言 | TypeScript（strict） |
| 状态 | React Context + 纯函数状态变换 |
| 本地存储 | SQLite（`expo-sqlite`） |
| 测试 | Vitest（领域统计逻辑，纯 TS 无原生依赖） |

## 启动

```bash
npm install
npm run android    # 需要 Android 模拟器或已连接设备（Expo Go / 开发构建）
```

其他命令：

```bash
npm run typecheck  # tsc --noEmit
npm run test       # vitest run
```

本机未安装 Android SDK，Android 端当前通过 **Expo Go 扫码** 验证；需要独立 APK 时使用 EAS Build。

## 打包与安装

五种方式的完整命令与注意事项见 [`docs/打包与安装说明.md`](docs/打包与安装说明.md)：

- Expo 局域网调试（`npm start` + Expo Go 扫码，改代码热更新）
- EAS 远程构建下载 APK（`preview` / `production`）
- 本地模拟器安装调试（`expo run:android`）
- 本地 JKS 签名的 release APK（本机 Gradle 出包，密钥和构建都在本地）
- USB 直连手机真机调试与 logcat 抓日志

## 已实现功能

- 账户管理（增 / 删，删除级联清理股票、交易、做T、银证转账）
- 账户下的股票管理（增 / 改 / 删）
- 股票交易流水：买入、卖出、股息；每笔直接列出成交额 / 手续费 / 应付（实收），不用心算；编辑、删除；预期价格区间按比例自动换算
- 银证转账：记录银行 ↔ 某个证券账户的转入 / 转出（金额恒为正、方向单独存），按账户筛选并查看转入 / 转出 / 净额三个数，支持编辑与删除；首页账户列表末尾有净额小卡；**不计入任何收益口径**
- 做T关联：卖出记录关联买入份额，按份额比例分摊手续费计算收益
- 收益统计：按账户 / 按个股 / 合并账户 / 按做T 四个维度
- 账户级交易费率：买入 / 卖出分别配佣金率、最低佣金、过户费与印花税（印花税仅卖出），另可标记佣金是否已含规费；新建手工交易时按费率自动算出本笔手续费，手改即锁定，也可一键「按规则重算」
- 坚果云 WebDAV 同步：把整个数据库上传到云端；下载时比对版本，由你决定是否用云端覆盖本机
- 持仓同步：按《持仓与成本同步协议 v1》把本地持仓快照推送给 quant（启动/回前台有变化才推、数据变更落库后约 2 秒防抖合并、设置页可「立即同步持仓」）；失败只记录最近错误与尝试时间，不循环重试、不清空 quant 已有快照
- 截图导入：从首页、账户管理页或账户详情页进入，选几张同花顺对账单截图，离线识别 → 逐笔校对（可改方向/股票/价格等字段）→ 一次入库；确认页可以换账户（按新账户重算股票匹配与去重），组头写清每张图「识别 N 行 · 采用 M 行 · 丢弃 K 行（原因）」，逆回购、银证转账、申购配号这类明确口径不算交易、单列跳过，结果页给出入库/跳过/合并笔数，重复导入不会重复入账，每笔都带图片哈希与批次标识
- 数据模型 v2：UUID 主键、软删除墓碑；旧版 v1 数据首次启动自动迁移进 SQLite

统计口径与旧版 Flutter 应用保持一致，见 `src/data/stats.ts`。

## 数据模型 v2

| 能力 | v1（旧） | v2（当前） |
|---|---|---|
| 主键 | 数字自增 `id` | UUID v4（`src/data/ids.ts`），旧 ID 存入 `legacyId` 用于保持同日排序 |
| 删除 | 数组物理移除 | 写 `deletedAt` 墓碑，读取与统计统一过滤 |
| 同步 | 整包覆盖本机 | 整库替换，比对 `revision` 后由用户裁决 |
| 审计 | 无 | `createdAt` / `updatedAt` / `revision` / `deviceId` |
| 去重 | 无 | `dedupeKey`（股票键+日期+类型+数量+价格；手续费不参与，见 ADR 0019）；股票键代码优先，无代码时用归一股票名兜底 |
| OCR 溯源 | 无 | `source`（manual/ocr/import）+ `sourceRef`（图片哈希、模板、行号、批次标识） |

- 数据存在 SQLite（`tradetrace.db`），每次变更只写变化的行。
- 旧版 JSON（`tradetrace/state/v2`，回退 `v1`）只在首次启动时读取一次，导入成功后改名为 `*.migrated` 保留、永不删除。
- 云端同步的覆盖记录最多 50 条，存于 `tradetrace/sync-overrides/v1`。
- 迁移与兼容入口：`src/data/migrate.ts`。

## 目录

```
src/
  app/                      # Expo Router 路由（页面）
    _layout.tsx             # 根布局 + TradeProvider
    index.tsx               # 账户总览
    accounts.tsx            # 账户管理
    transfers.tsx           # 银证转账（按账户筛选、三数汇总、编辑删除）
    summary.tsx             # 收益统计
    settings.tsx            # 应用设置（坚果云 WebDAV 同步、行情服务、持仓同步）
    account/[id].tsx        # 账户详情（股票列表）
    stock/[id].tsx          # 个股详情（交易流水 / 做T）
    import/index.tsx        # 导入入口：先选账户（从首页/账户管理页进来）
    import/[accountId].tsx  # 截图导入（从账户详情页进来，账户已定）
    import/result.tsx       # 导入结果（入库/跳过/合并、批次溯源）
  components/
    ui.tsx                  # 基础组件（卡片、按钮、弹层、表单控件）
    forms.tsx               # 交易 / 做T / 转账 表单
    account-row.tsx         # 账户行（首页、账户管理、选账户共用）
    import-flow.tsx         # 导入流程：选账户 → 选图 → 识别 → 核对 → 换账户
    import-plan-list.tsx    # 导入待确认列表（按图分组、勾选）
    import-row-editor.tsx   # 待确认笔的逐笔编辑
    trade-options.ts        # 方向选项与配色（录入与导入共用）
  data/
    ids.ts                  # UUID v4 生成（纯 TS，无依赖）
    types.ts                # 领域模型 v2（实体审计字段、dedupeKey、费用口径）
    migrate.ts              # v1 → v2 迁移与 v2 校验/归一化
    state.ts                # 纯函数状态变换（增删改 + 软删除级联 + 批量入库 ingestBatch）
    stats.ts                # 汇总与收益统计（统一过滤墓碑）
    transfer.ts             # 转账输入校验 + 浏览口径（筛选、汇总、净额）
    import/                 # 截图导入：引擎适配、解析、导入计划、识别流水线、结果口径
    legacy-storage.ts       # 旧 JSON 的只读入口（迁移完成后即不再使用）
    db/                     # SQLite 存储层：建表、行映射、差异写入、库文件读写
    repository.ts           # 加载→必要时迁移、覆盖记录
    sync-config.ts          # 坚果云同步配置（设备 ID / 账号 / 应用密码）
    holdings-snapshot.ts    # 持仓快照生成（协议 v1 §4.1 口径）
    holdings-sync.ts        # 持仓快照推送编排（防抖、状态持久化、snapshotId 复用）
    api/                    # 行情与持仓同步 HTTP 客户端
    webdav.ts               # WebDAV 目录创建与鉴权头
    remote-file.ts          # 库文件的上传 / 下载 / 读远端版本
    sync-file.ts            # 同步的纯逻辑：版本比较与提示文案
    sync.ts                 # 同步编排：上传 / 准备下载 / 应用覆盖
    trade-context.tsx       # Provider + actions
    ids.test.ts             # ID 生成测试
    types.test.ts           # 领域模型与费用口径测试
    migrate.test.ts         # v1 → v2 迁移测试
    state.test.ts           # 软删除与幂等测试
    stats.test.ts           # 领域逻辑测试
    sync.test.ts            # 同步配置 / 版本比较 / 覆盖记录测试
  theme/tokens.ts           # 颜色、间距、字号
  utils/format.ts           # 数字 / 日期格式化
```

## 与 quant 后端的对接状态

交易数据仍以本机 SQLite 为唯一真相源；目前只按《持仓与成本同步协议 v1》向 quant 推送持仓快照，
其余前端对接尚未开始。后续对接时：

1. 新增接口模块，替换 `repository.loadState` 与 `db/store.commitTradeState` 的实现。
2. 领域模型（`types.ts`）直接作为 API DTO 的基础，页面与统计逻辑不需要改动。
3. quant 后端改动在独立分支进行，本仓库不 import 或读取对方源码与数据。

## 坚果云同步

在与 lianghua 后端对接之前，用坚果云 WebDAV 替代云同步：

- 云端路径：`TradeTrace/{上传方设备ID}/tradetrace.sqlite`
- 上传：先等本地写入队列排空，再用 `db.serializeAsync()` 取**整库字节** PUT 上去；上传后回读比对字节长度与校验和，避免「服务端返回成功但文件没落地」
- 下载：先取云端字节、在内存里打开校验（是不是本应用的库、`revision` 多少），与本机比较后弹窗——**覆盖不可撤销，必须由你确认**；确认后先把现库整页备份成 `tradetrace.db.bak`，再用 `sqlite3_backup` 整库写回
- 全程按字节处理、不读写磁盘文件：Expo Go 里 `expo-file-system` 无权访问 SQLite 目录（`missing read permission`），文件级搬运在调试环境里跑不通
- 不做自动合并：两台设备都改过数据时，只能选一端覆盖另一端
- 配置（含应用密码）仅保存在本机 AsyncStorage，不随库文件上传

## 旧版库转换

旧版 App（`t_accounts` / `t_stocks` / `t_transaction_trades` / `t_trades` 那套表）的库不能直接当新版库用，需要转换一次：

```bash
npm run convert:legacy -- "G:/备份/tradetrace.sqlite"    # 输出同目录的 tradetrace.converted.sqlite
```

脚本按 `src/data/migrate.ts` 的口径映射（稳定 UUID、`legacy_id`、`dedupe_key` 与 App 内算法一致，有测试盯着），结束后报告行数、外键冲突与被跳过的行。把产物上传到云端 `TradeTrace/<设备ID>/tradetrace.sqlite`，App 里点「下载云端数据」确认覆盖即可。密码管理（`t_password_account`）不转换，新版已无该模块。

## 说明

- 应用已移除旧版 Flutter 工程中的「密码管理」；坚果云同步保留并改写为 RN 实现。
- 旧版 Flutter 库（`t_*` 表结构）不做自动迁移，需要时用 `npm run convert:legacy` 转换后经云端导入（见上一节）。
- 旧版本（v1 / v2）的 AsyncStorage 数据会在首次启动时自动导入 SQLite，无需手动处理。
