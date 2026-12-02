# 04: 筛选方案说明元数据与「这套条件在找什么」面板

**Spec:** `quant/docs/specs/2026-12-01-quant-rule-explainability.md`（FR-02、FR-06、FR-07）、`quant/docs/specs/2026-11-28-quant-stock-screening.md`（共享硬过滤、四套预置方案、文案与免责声明）

**What to build:** `/screen` 页面头部可展开「这套条件在找什么」，把当前方案摊开：一句话定义、判定条件、前置硬过滤（带具体数值）、排序与截断、不适合什么场景、注意事项。用户在切换方案时就能判断「这套条件是不是我要的」，不必先跑一遍再猜。

同时把「筛选 ≠ 预警」讲清楚，并且只讲一次：页面固定一行说明——筛选只做当日条件过滤、不推送、不保存历史；加入自选后由「全部自选」规则持续跟踪并在触发时推送预警。

方案说明由后端随 `GET /api/v1/screenings` 一起下发，前端不硬编码；硬过滤里的数值（60 根 K 线、5000 万、2 元、100 条）必须引用现有常量 `MIN_BARS` / `MIN_AMOUNT` / `MIN_CLOSE` / `MAX_ITEMS`，不在文案里另写字面量。

**Blocked by:** 01 — 术语表接口与「术语表」页（说明里的「量比」「后复权价」等要能链到锚点）

**Status:** done

- [x] `GET /api/v1/screenings` 每个方案的元数据新增 `explain`：`conditions[]`（2–5 条，每条可独立成立）、`filters[]`（前置硬过滤明细，含数值）、`ranking`（排序与截断说明）、`notFor`（不得为空串）、`caveats[]`（1–3 条）
- [x] 5 套方案（`trend` / `oversold` / `volume` / `value` / `ma_touch`）都有 `explain`，且条件描述与实际判定一致，包括：趋势突破只用收盘价、量比 ≥ 1.0 只排除无量突破；超跌的止跌确认是筛选专属条件；放量异动的价格位置取 N 日区间下 30%、剔除涨跌停与除权日；低估值的 PE ≥ 3、剔除最小 30% 市值、E/P 取前 20%；均线到线不设阈值
- [x] `explain.filters` 的五项硬过滤写全并带数值：非 ST、非停牌、库内 ≥ 60 根 K 线、成交额 ≥ 5000 万、收盘 ≥ 2 元
- [x] `/screen` 头部面板默认收起，标题「这套条件在找什么」；展开后按「一句话定义 → 判定条件 → 前置过滤 → 排序与截断 → 不适合 → 注意」顺序渲染
- [x] 通过 URL 直接进入 `?preset=oversold` 时，面板内容为超跌方案，不出现默认方案文案
- [x] 切换方案时面板自动收起并替换内容，避免读到上一个方案的说明
- [x] 面板收起不影响任何筛选请求与结果；展开不触发额外网络请求（数据随元数据一次下发）
- [x] 「筛选 ≠ 预警」说明在 `/screen` 固定可见且不可关闭，文案来自统一常量或元数据，不在页面内联书写
- [x] 低估值方案说明包含「无行业分类，结果可能偏向金融/地产/建筑」；放量异动说明包含「这是关注度雷达，不代表看多」
- [x] 元数据接口失败：说明区降级为一行「说明加载失败」+ 重试，参数控件与筛选功能照常可用
- [x] 后端测试遍历 5 套方案断言 `explain.conditions` 与 `explain.notFor` 非空

**备注**

- 说明是静态内容，P95 < 100ms 量级，不新增行情读取、不新增表、不落库。
- 现有 `description` 一句承诺式短语保留（用于 Tab 下的短句），`explain` 是它的展开，不是替换。
- 面板是纯展示状态，不进 URL。

## 实施记录（2026-12-02）

- 后端 `services/screening.py`：五个方案的常量（`MIN_BARS` / `MIN_AMOUNT` / `MIN_CLOSE` / `MAX_ITEMS` / 放量与估值门槛 / 涨跌停限幅）上移到 `PRESETS` 之前，因为说明文案要按常量拼；`HARD_FILTERS` 五项写一处、五个方案共用 `list(HARD_FILTERS)`。`_is_limit_move` 改为引用 `LIMIT_MAIN` / `LIMIT_GROWTH` / `LIMIT_BJ`，说明里的「主板 10%、创业板与科创板 20%、北交所 30%」与判定同源。
- 每个方案新增 `explain`：`conditions` 2–5 条（趋势 2 / 超跌 3 / 放量 5 / 低估值 3 / 均线到线 4）、`filters` 5 条、`ranking` 含 `MAX_ITEMS`、`notFor` 非空、`caveats` 1–3 条。均线四态用 `TOUCH_LABELS` 拼、方向参数用 `SIDE_LABELS` 拼，不在文案里另写一套中文名。
- `notFor` 一律不重复「不适合」三字：面板里渲染成「不适合：…」，原文再写一次会读成「不适合：不适合…」。
- 前端新增 `lib/screeningPresets.js`：方案元数据会话级缓存（与 `lib/ruleTypes.js` 同一做法），失败只记 `presetsError`、不清空已有方案；`/screen` 现在复用它，`/ma` 下一票直接读同一份 `ma_touch` 说明。
- 前端新增 `lib/screeningScope.js` + `ScopeNote.vue`：「筛选 ≠ 预警」只写一处，页面只传主语（`SCOPE_SUBJECT_SCREEN` / `SCOPE_SUBJECT_MA`）。
- 前端新增 `PresetExplainPanel.vue`：`/screen` 与 `/ma` 共用，标题 `这套条件在找什么` 写在组件里；顺序固定为 一句话定义 → 判定条件 → 前置过滤 → 排序与截断 → 不适合 → 注意，缺哪段整段不渲染；`aria-expanded` + `aria-controls`，正文术语走 `GlossaryText` 链到锚点。
- `ScreeningPage.vue`：删掉页面内联的两条方案提醒（`presetId === 'volume'` / `'value'` 的硬编码段落）与「最多展示 100 只」的页内文案，两处口径都改由 `explain` 出；`footerText` 的「展示前 100」改为用响应里的 `returned`；Tab 切换与 URL 换方案都把面板收起；「刷新」`force` 重新取元数据，普通进入吃缓存。
- 与票面的一处偏差：Tab 下原有的 `description` 短句不再单独占一行，改由面板头部（收起时右侧）与展开后的「一句话定义」两处共用同一条 `description`——两个状态都只出现一次，避免同一句话上下重复。字段仍是同一份，没有第二份文案。
- 验收：`pytest tests/test_screenings_api.py` 19 passed（新增 6 条说明元数据测试），后端全量 412 项全绿；`npm run build` 通过；Chrome 实测 1440 / 1000 两档：`?preset=oversold` 直进面板内容为超跌、展开新增网络请求 0 个、切换方案面板自动收起、低估值含「无行业分类」与「PE(TTM) > 0 且 ≥ 3」、放量含「关注度雷达」与「30%」、固定说明可见且无关闭入口、1000px 横向溢出 0、收起前后结果条数一致；拦截 `/api/v1/screenings` 返回 500 时说明区降级为「说明加载失败，重试」，点「开始筛选」仍出 40 只结果，解除拦截后点重试说明恢复。
- 已知限制：冷启动时元数据就失败的话，方案 Tab 与参数控件没有第二份来源可以渲染（说明与参数都来自同一个接口），此时只剩「开始筛选」按后端默认参数跑；拿到过一次元数据后再失败则由缓存保住控件，与票面「参数控件照常可用」按这个口径成立。

## Review 修正（2026-12-02）

- 面板小标题改为「前置硬过滤」：票面与 `GLOSSARY.md` 的术语是「硬过滤」，`HARD_FILTERS` 也是这个名字，同一概念不再有「前置过滤 / 硬过滤」两种叫法。
- 硬过滤第 3 条改口径：「库内至少 60 根 K 线（数据不足的不参与，不等于上市天数）」。上游筛选 spec 明确 60 根是「够算」的近似，写成「上市不足」会被读成上市天数门槛。
- 放量位置公式写全三项都是后复权：`（当日后复权收盘 − 区间最低）÷（区间最高 − 区间最低）`，与同句「区间取后复权最高与最低」自洽。
- 低估值排序说明补上两级截断：「先取前 20% 再截到 100 只」。实际是 `ceil(池 × pct)` 后再 `min(total, MAX_ITEMS)`，只写 100 会漏掉分位这一层。
- 分位选项收敛成 `VALUE_PCT_OPTIONS = (20, 30)`：`params.options`、`params.default`、`defaults.pct` 与说明里的「可放宽到 30%」全部取自它，新增一条测试钉住同源。
- 术语表拉取下沉到 `lib/glossary.js`（与 `lib/ruleTypes.js`、`lib/screeningPresets.js` 同一套会话缓存），本页不再自己写第三份 `fetchGlossary` + try/catch。
- 删掉本票用不到的 `presetById`（Middle Man）与 `SCOPE_SUBJECT_MA`（等 05 号票接 `/ma` 时再加），避免留空壳 API。
- `initialize()` 与元数据重试共用 `startFromQuery()`，不再复制「applyQueryState → syncUrl → run」三行。
- 未采纳的两条：`explain` 仍用无类型 dict（与 `RULE_TYPE_METADATA` 的项目惯例一致）；元数据 5xx 时保留上一次成功的说明而非清空降级——与 03 号票 `loadRuleTypes` 的「失败保留上一份」同一口径，清空反而会让已有内容变成错误行。
