# 01: 术语表接口与「术语表」页

**Spec:** `quant/docs/specs/2026-12-01-quant-rule-explainability.md`（FR-03、FR-09、第三节名词定义）

**What to build:** 新增 `GET /api/v1/glossary` 与 `/glossary` 页面：用户从侧栏「资源」组点进术语表，看到按「判定类 / 数据口径类 / 流程类」分组的条目；带锚点的链接（如 `/glossary#volume-ratio`）能直接定位并高亮对应条目。这一步先落地，后续规则与筛选的说明面板才能把「量比」「回撤」这类词链到唯一解释处，避免先写一遍死文案再返工。

条目正文的口径以根 `GLOSSARY.md` 为准，**每条都要保留「不是…」的反例**——现有 glossary 的价值就在这半句（例如「量比」不是换手率、「到线」不是「偏离达到某个百分比」）。

**Blocked by:** None（can start immediately）

**Status:** done

- [x] `GET /api/v1/glossary` 返回 `items: [{ term, definition, related, anchor }]`，条目数 ≥ 10，每条 `definition` 非空且 ≤ 120 字，`related` 是相关术语的 `term` 列表（可为空数组）
- [x] 至少覆盖 PRD 第三节的 12 个术语：规则、预警、边沿触发、筛选、硬过滤、量比、回撤、E/P、后复权价、分位、均线到线、命中；其余从 `GLOSSARY.md` 现有条目里挑，不新造未定名的词
- [x] `anchor` 是稳定的英文 slug（如 `volume-ratio`、`hard-filter`），中文术语名改动时锚点不变
- [x] 前端新增 `/glossary` 路由页，按三组分区渲染；条目之间用 `related` 互相跳转，不出现死链（跳到不存在的锚点要有兜底）
- [x] 访问 `/glossary#volume-ratio` 自动滚动到「量比」并高亮；浏览器返回能回到来源页的原始滚动位置
- [x] 锚点不存在时落在页面顶部并提示「未找到该术语」，不白屏、不报错
- [x] 侧栏「资源」组（`web/src/lib/nav.js`）在「返回首页」之前新增「术语表」入口，路由页高亮规则与现有条目一致
- [x] 1000px 窄屏下条目单列排列、无横向溢出
- [x] 术语正文不含买卖指引、收益承诺或胜率宣传；不出现「最强」「稳赚」「必涨」一类措辞

**备注**

- 术语内容放后端常量（与规则/筛选说明同源），不写在前端模板里；接口只读、无鉴权变更。
- 本期不做术语搜索、不做多语言、不做移动端（Expo/RN）同步。
- `definition` 里的数字（如「前 5 日均量」「最多 100 条」）若与代码常量相关，写成与常量一致的表述，供 07 号票断言。

## 实施记录（2026-12-02）

- 后端：新增 `app/services/glossary.py`（16 条术语，常量表；硬过滤的 60 个交易日 / 5000 万 / 2 元直接引用 `screening.py` 常量）与 `app/api/glossary.py`，`factory.py` 注册 `GET /api/v1/glossary`。响应在票面四个字段外多给 `group` 与顶层 `groups`：分组与顺序由后端给，前端不写死组名与归属。
- 前端：新增 `GlossaryPage.vue`；`router.js` 加 `/glossary` 并对该路由关闭内置 hash 滚动（条目异步加载，定位由页面在数据到齐后做）；`lib/nav.js`「资源」组在「返回首页」前加「术语表」；`AppShell` 标题表加一条；`api/client.js` 加 `fetchGlossary`。
- 返回位置：路由会在列表尚未渲染、页面还很矮时执行 `savedPosition`，结果被夹到 0。修正放在 `router.js` 的 `scrollWhenTallEnough()`（等页面高度够或 1.5s 超时再滚），对所有异步页面生效，页面里不再各写一份补偿；实测 1080 → 1080。
- Review 修正：`GLOSSARY.md` 补 4 条新术语（硬过滤 / 回撤 / E/P / 分位），并给「股票筛选 / 触发 / 到线」三条加注术语表页的别名（筛选 / 边沿触发 / 均线到线），避免同一概念两名；相关词条缺锚点时按「未找到该术语」兜底，不静默无反应。
- 测试：`tests/test_glossary_api.py` 7 条（覆盖 12 术语、字段完整性、每条含「不是…」、锚点 slug 与钉住的四个锚点、related 无死链、三组齐全、禁用词）。后端全套 394 passed；前端 `npm run build` 通过。
- 浏览器实测：16 条三组渲染、`#volume-ratio` 定位并高亮、`#no-such-term` 回顶部并提示、相关词条互跳、返回还原、1000px 单列且无横向溢出。
- 术语正文口径来自 PRD 第三节与根 `GLOSSARY.md`；`换手率` 一条为对照「量比」新增，仍取自现有 glossary 条目。
