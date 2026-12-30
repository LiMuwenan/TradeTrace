# 04: 策略存储、内置基准种子与目标持仓生成器（含只读接口）

**Spec:** `quant/docs/specs/2026-12-30-quant-backtest-kernel.md`（Implementation Decisions §5 配置结构与目标持仓表、§6 调仓信号日锚定、§9 表结构 strategy/strategy_version、§10 策略只读 API）

**What to build:** 把声明式策略配置持久化为不可变版本快照，预置一个内置基准策略版本，并提供「策略配置 + 窗口行情/指标数据 → 调仓日目标持仓表」的目标生成器及只读查询接口。本票尚不提供策略的新建/编辑/保存接口，也不开放「设为启用」。

**Blocked by:** 03: 技术指标与因子计算内核（含横截面预处理得分）

**Status:** ready-for-agent

- [ ] `meta.db` 新增 `strategy` 与 `strategy_version` 两表（`CREATE TABLE IF NOT EXISTS`）：`strategy` 含 `id` PK、`name`、`builtin`（默认 0）、`status`（默认 `'draft'`）、`active_version_id`（可空）、`enabled`（默认 0）、`notify_enabled`（默认 0）、`created_at`、`updated_at`；`strategy_version` 含 `id` PK、`strategy_id`（外键引用 strategy.id）、`version_no`、`config_json`、`note`、`created_at` 与 `UNIQUE(strategy_id, version_no)`，并对 `strategy_id` 建普通索引。
- [ ] 应用启动（或现有 schema/服务初始化入口）幂等写入内置基准种子：不存在时插入 `strategy(name="内置基准：反转动量价值", builtin=1, status='draft')` 与 `version_no=1` 的 `strategy_version`（`config_json` 完整可解析、`schemaVersion=1`、`universe` 默认全市场硬过滤开启 `minAmount=50000000, minClose=2, minBars=60, excludeST=true`、`factors` 三项各 `weight=1`：`reversal_20`(direction −1, window 20)、`momentum_60`(direction +1, window 60)、`ep`(direction +1)、`filters=[]`、`rebalance={freq:"everyNDays", n:20}`、`portfolio={topN:20, weightMethod:"equal", maxWeight:null}`）；已存在时绝不覆盖、不重复插入新版本（重启两次仍只有 1 个内置策略和 v1）。
- [ ] 提供策略配置校验纯函数：拒绝非法 `schemaVersion`、未知因子 `id`、权重 `<0` 或权重全 0、direction=0 未指定 ±1 方向但 `weight>0`、越界 `topN`（5~100）/`rebalance.n`（1~120）、非法 `rebalance.freq`/`weightMethod`、`maxWeight` 不在 `(0,1]` 或 null、`filters` 字段不在白名单；过滤条件字段白名单只含指标/行情/估值字段，**硬排除任何行业归属字段**（即使传入行业字段名也报错）。
- [ ] 目标生成器纯函数输入「窗口行情（已含对齐复权序列）+ 过滤/指标输入 + 策略配置」，输出目标持仓表 `{信号日: {主代码: 目标权重}}`（本模块只按日期序列和给定 DataFrame 工作，不自己连库读 Parquet）：
  - 调仓信号日锚定：`everyNDays` 以回测/目标起始交易日 `D[0]` 收盘为首个信号日，之后每 N 个库内交易日一次（索引 `0, N, 2N...`）；`weekly` / `monthly` 分别取每个自然周/自然月最后一个落在交易日序列内的日期，且 `D[0]` 必作为初始建仓信号日；
  - 信号日只用 `≤t` 数据：先应用 universe（`type` 为 `"all"` 或 `"watchlist"`，后者只作用于调用方传入的自选代码集合）与硬过滤开关（非停牌强制、`excludeST`、`minAmount`/`minClose`/`minBars` 阈值）→ 过滤条件 AND（算子 `gt` 严格大于、`lt` 严格小于、`gte`/`lte` 含等号、`between` 闭区间）→ 因子得分与综合得分 `S`；
  - 按 `S` 降序取 Top N，并列 tie-break 固定为 **20 日均成交额（与 `amount_mean_20` 相同的窗口口径）降序 → 主代码字典序升序**；
  - 权重分配：`equal` 等权；`score` 按综合得分占比（有非正值时平移最小值到 0.01 保底）；两种均支持 `maxWeight` 封顶迭代再分配给未封顶标的，若全部封顶且权重和 <1 则保留剩余权重和（留现金），输出同一调仓日权重之和 ≤1.0（正常满仓 = 1.0，浮点误差 <1e−9）。
- [ ] 只读 HTTP API（挂 `/api/v1` 前缀，沿用项目 `{code:0, message:"ok", data}` 包格式）：
  - `GET /api/v1/strategies` → `data.items` 每项含 `{id, name, builtin, status, latestVersionId, versions:[{id, versionNo, createdAt}]}`（versions 按 `versionNo` 降序）；
  - `GET /api/v1/strategy-versions/{versionId}` → `data` 含 `{id, strategyId, versionNo, name, config（对象而非 JSON 字符串）, createdAt}`；不存在返回 HTTP 404 且错误体符合仓库约定。
- [ ] 测试覆盖接缝 1 的目标生成部分（信号日锚定边界、首周/首月建仓、硬过滤各开关、5 种算子边界与行业字段拒绝、并列 tie-break、等权/得分加权/maxWeight 封顶与留现金、权重和 ≤1）以及只读 API 正常响应与 404（TestClient + 临时目录 settings）；不开放任何写策略配置的接口（返回 404/405）。
- [ ] 路由已在应用工厂注册；新增表不破坏现有 `meta.db` 初始化；相关测试通过。
