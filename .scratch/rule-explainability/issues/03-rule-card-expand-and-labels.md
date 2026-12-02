# 03: 规则卡片展开「怎么判定」与类型标签单一来源

**Spec:** `quant/docs/specs/2026-12-01-quant-rule-explainability.md`（FR-05、FR-10）

**What to build:** 已建立的规则在列表里可以就地展开「怎么判定」：判定式、当前这条规则的参数取值、不适用场景、注意事项、一个带数字的示例。用户在预警落地后回来复核时，能确认「这条规则当时到底在比什么」，而不是只能看到一个两字标签。

同一票把规则类型的「标签」收敛到接口：现在 `web/src/lib/alertFormat.js` 里有一份 `RULE_TYPE_LABELS` 副本，与后端 `services/rules.py` 并存，新增类型必然文案漂移。规则页的类型下拉与预警列表页的类型筛选都改为消费 `GET /api/v1/rules/types`。

**Blocked by:** 02 — 规则类型说明接口与规则页现场说明

**Status:** done

- [x] 规则列表每条卡片有「怎么判定」入口，点击就地展开、再次点击收起；展开态互不影响（展开 A 再展开 B，A 保持展开）
- [x] 展开内容按固定顺序：判定式 → 本规则的参数取值（时间窗 N、阈值，含单位）→ 不适用场景 → 注意事项 → 示例（标注「示例数据」）
- [x] 参数取值展示的是**这条规则**的实际值，不是类型的默认值；阈值为 `null` 的类型不显示空的阈值行，也不显示「—」占位
- [x] 前端删除 `lib/alertFormat.js` 中的 `RULE_TYPE_LABELS`；`RulesPage.vue` 与 `AlertsPage.vue` 的类型标签与下拉选项均来自 `/rules/types`
- [x] 元数据未加载成功时，规则列表仍能显示每条规则（标签降级为 `type` 原始值），不出现空白行或报错
- [x] 接口新增一种规则类型时，前端不重新构建文案也能在下拉中出现该类型（受后端求值能力限制的部分除外）
- [x] 展开内容里超长文本在卡片内滚动，不撑破布局；1000px 窄屏无横向溢出
- [x] 代码检索 `RULE_TYPE_LABELS` 在前端源码中无结果

**备注**

- 只做展示，展开不影响规则启停、不影响求值；不引入新的写接口。
- 示例中的价格、成交量、代码均为虚构，且不与真实标的对应。

## 实施记录（2026-12-02）

- 新增 `web/src/lib/ruleTypes.js`：会话级共享缓存，`loadRuleTypes(force)` 只取一次 `/rules/types`，失败保留上一次成功结果；`ruleTypeLabel(type)` 只认接口标签，取不到退回 `type` 原始值。规则页、预警列表、预警详情共用同一份。
- `RulesPage.vue`：卡片摘要的类型标签改由 `ruleTypeLabel(rule.type)` 出（不再用响应里的 `typeLabel`）；类型下拉 = 接口类型 + 列表里已有类型（接口失败时的兜底），保证降级下仍可选。
- 卡片新增「怎么判定 / 收起说明」：展开态用 id 集合记录，互不影响；内容顺序固定为判定式 → 本条规则参数实际值（`paramLines` 读 `rule.window` / `rule.threshold` 与接口 `params` 的单位，无值不出现该行）→ 不适用 → 注意事项 → 示例；说明里的术语仍走 `GlossaryText` 链到锚点。
- 展开区 `max-h-72 overflow-auto break-words`，长文案在卡片内滚动；1000px 下实测横向溢出 0。
- 删除 `lib/alertFormat.js` 的 `RULE_TYPE_LABELS` 与 `ruleLabel`；`AlertsPage.vue` 的筛选下拉改为遍历 `/rules/types`，列表徽标用 `ruleTypeLabel`；`AlertDetailPage.vue` 同理并在挂载时触发一次加载。
- 验收：`npm run build` 通过；浏览器实测两条规则独立展开/收起、突破只显示「时间窗 60 交易日」不显示阈值占位、放量显示「时间窗 5 交易日 · 阈值 1.5 倍」、元数据失败时列表仍显示且标签退回 `breakout`、展开给「说明加载失败，可重试」、降级下类型下拉仍有选项、预警筛选出现 5 个接口类型；`grep RULE_TYPE_LABELS quant/web/src` 无结果。

## Review 修正（2026-12-02）

- 展开区示例不再重复标注：后端 `example.text` 已以「示例数据：」开头，去掉模板里额外的「示例：」前缀（实测只出现一次）。
- 元数据失败时的类型下拉不再借用规则列表接口的 `typeLabel`，直接用 `type` 原始值，与「标签降级为 type 原始值」保持一致。
- `ruleParamLines(rule)` 从页面下沉到 `lib/ruleTypes.js`，规则页不再自己索引元数据：删掉本地 `metaByType`，统一用导出的 `ruleTypeByType`，少一份重复的 `Object.fromEntries`。
- 说明：规则摘要里的 `paramText()` 仍按类型分支拼「60 日最高 / 量比 ≥ 1.5」，属既有展示文案，未在本票范围内改造（与展开区的参数行是两种粒度）。
- 验证：`npm run build` 通过；浏览器复验展开/收起互不影响、示例只标一次、降级标签为 `breakout`、1000px 无横向溢出。后端本票无改动，全套用例仍为 406 passed。
