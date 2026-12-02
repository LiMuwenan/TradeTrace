# 02: 规则类型说明接口与规则页现场说明

**Spec:** `quant/docs/specs/2026-12-01-quant-rule-explainability.md`（FR-01、FR-04、FR-10）、`quant/docs/specs/2026-11-16-quant-p0.md`（规则与触发）

**What to build:** 在 `/rules` 新建或编辑规则时，选定类型后立刻看到「这条规则怎么判定」，替换掉前端硬编码的一句 `thresholdHint()`。用户改参数前能判断阈值是什么单位、时间窗含不含当日、需要多少根 K 线、什么场景下这条规则不适用——不必去翻代码或 spec。

判定式必须与 `quant/backend/app/services/signals.py` 的 `signal_at()` 完全一致，不是重写一遍文案：

- 突破 `breakout`：当日后复权收盘 > 前 N 个交易日最高后复权收盘（**不含当日**），无阈值，需要 N+1 根 K 线
- 超跌 `oversold`：（前 N 日最高 − 当日后复权收盘）÷ 前 N 日最高 × 100 ≥ 阈值（%），时间窗不含当日
- 放量 `volume_surge`：当日成交量 ÷ 前 N 日均量 ≥ 阈值；均值**不含当日**，N 默认 5；用原始成交量，不复权
- 缩量 `volume_shrink`：同一算式 ≤ 阈值，N 默认 5
- 均线穿越 `ma_cross`：收盘上穿/下穿 N 日均线；均线为 N 个交易日（**含当日**）后复权收盘均值，无阈值

**Blocked by:** 01 — 术语表接口与「术语表」页（说明里的术语要能链到锚点）

**Status:** done

- [x] `GET /api/v1/rules/types` 返回 5 条记录，字段为 `type`、`label`、`what`（≤ 24 字）、`how`（≤ 60 字）、`windowRole`（明确说明含不含当日）、`thresholdRole`（无阈值为 `null`）、`params[]`（`name / label / help / unit / min / max / step / default`）、`dataNeeded`、`notFor`、`caveats[]`（1–3 条）、`example{ text }`
- [x] 5 条记录的 `what / how / windowRole / dataNeeded / notFor / example.text` 均非空，`notFor` 不得为空串，`caveats` 至少 1 条
- [x] 规则页选定类型后展示 `what`、`how`、各参数 `help` 与 `dataNeeded`；放量/缩量显示「均值不含当日」，均线穿越显示「含当日」，突破显示「不需要阈值」
- [x] 「突破」与「均线穿越」不显示阈值输入框（保留现有 `needsThreshold` 行为，改为由 `thresholdRole === null` 驱动，不再前端写死类型名单）
- [x] `RulesPage.vue` 的 `thresholdHint()` 函数与调用点被删除，代码检索 `thresholdHint` 无结果
- [x] 说明中的「量比」「回撤」「后复权价」「边沿触发」等词可点击跳到 `/glossary#<anchor>`，返回能回到规则页原位置
- [x] 元数据接口失败或超时：类型下拉仍可用，说明区显示「说明加载失败，可重试」并提供重试；表单可正常提交，不阻断建规则
- [x] 说明文案不出现绝对化用语；`example` 明确标注「示例数据」，数值为虚构
- [x] 后端测试断言 5 条记录字段完整性（缺字段即失败），并断言判定式与 `signals.py` 的常量/比较方向一致

**备注**

- 说明元数据与规则类型定义放同一处（`services/rules.py` 或与 `signals.py` 相邻），进程内常驻，不落库、不加缓存失效策略。
- 前端只负责排版，不拼装业务口径；`windowRole` 之类语义字段由后端给全，前端不根据 `type` 做分支判断。
- 移动端不在本期范围。

## 实施记录（2026-12-02）

- 后端：说明元数据放在 `services/rules.py` 的 `RULE_TYPE_METADATA`（与 `RULE_TYPE_LABELS` 同处），`list_rule_types()` 返回深拷贝；`api/rules.py` 新增 `GET /api/v1/rules/types`，进程内常驻、不落库。时间窗下限引用 `rule_store.validate_rule` 的 2，阈值有无与 `storage/meta_db.py` 的 `THRESHOLD_RULE_TYPES` 对齐。
- 测试：`tests/test_rule_types_api.py` 8 条——类型集合与 `RULE_TYPES` 一致；字段完整且 what ≤24 / how ≤60；`thresholdRole is null` 与 `THRESHOLD_RULE_TYPES` 一一对应（含 params 里有没有 threshold）；参数 min/step/default 可用；`windowRole` 对均线类说「含当日」、其余说「不含当日」；判定式比较方向与 `signals.signal_at` 分支一致（>/≥/≤、上穿下穿）；示例以「示例数据」开头；无禁用词。
- 前端：`client.js` 加 `fetchRuleTypes`；`RulesPage.vue` 删除 `thresholdHint()` 与 `THRESHOLD_TYPES` / `DEFAULT_WINDOW` 两份前端常量，阈值显隐改由 `thresholdRole === null` 驱动，时间窗下限、默认值与参数 help 都取自接口；类型下拉优先用接口 label，接口失败退回本地标签保证可用。
- 说明区：选定类型即显示 what / how（术语自动链到 `/glossary#anchor`）/ windowRole / thresholdRole（无阈值写「不需要阈值」）/ dataNeeded / notFor / caveats / example；术语词表来自 `/glossary`，拿不到时按纯文本渲染。
- 降级：说明接口失败显示「说明加载失败，可重试」+ 重试按钮，下拉与表单仍可用；此时阈值输入为可选，留空按「不需要阈值」提交，是否必填交给后端。
- 保表单：说明里的术语会离开本页，`onBeforeRouteLeave` 在跳 `/glossary` 时把表单暂存在普通 `<script>` 的模块作用域（`<script setup>` 顶层变量每实例重建，存不住），返回时恢复类型/名称/时间窗/阈值。
- 验收：后端全套 pytest 通过；`npm run build` 通过；浏览器实测默认均线无阈值框、放量出现阈值与「均值不含当日」、突破隐藏阈值并写「不需要阈值」、术语点击落地高亮且返回后表单不丢、接口失败降级与重试、降级下仍能成功建规则。

## Review 修正（2026-12-02）

- 均线穿越的判定式与 `signal_at` 对齐：`satisfied = close > mean`，所以写成「当日后复权价 > N 日均线（均线含当日）；跌破时解除触发态」，注意事项补「上穿当日进入触发态，下穿只解除、不产生新的预警（边沿触发）」——原文「上穿或下穿」会被读成下穿也会触发。
- 放量/缩量的 `dataNeeded` 改为「窗口内有缺失成交量时不判定」（`signal_at` 遇 None 直接返回 None，不是跳过该日）；阈值 help 用「N 日均量」，不再写死 5 日。
- 时间窗下限引用 `rule_store.MIN_WINDOW`（新增常量，校验与元数据同源）；阈值参数 min 改 0，与「必须大于 0」的校验一致，避免 0.05 这类合法值被输入框挡住。
- 前端阈值上限改用 `params.max`，删掉按 `type === 'oversold'` 的分支；说明文本分段抽成 `GlossaryText.vue`，规则页不再重复四份链接模板。
- `fetchRuleTypes` 加 6 秒超时（`AbortSignal.timeout`），避免接口挂起时说明区永远停在「加载中」而重试入口不出现。
- 表单草稿只在「从术语页返回」时恢复（`history.state.forward` 指向 `/glossary`），从控制台等其他路径进入规则页会丢弃旧草稿。
- 测试改为行为断言：直接用 `signal_at` 构造边界数据，验证突破/均线是严格大于、超跌与放量/缩量含等号、突破需要 N+1 根而均线只要 N 根；文案里的符号必须与这些行为一致。后端全套 406 passed。
