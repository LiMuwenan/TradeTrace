# 05: 均线位置页说明面板

**Spec:** `quant/docs/specs/2026-12-01-quant-rule-explainability.md`（FR-06、FR-07）、`quant/docs/specs/2026-12-01-quant-ma-position-snapshot.md`（触及判定唯一口径）

**What to build:** `/ma` 页面头部复用筛选页那套说明面板，说清「均线到线」在找什么：当日最高最低覆盖所选均线即算到线、方向按开盘价所在侧判定、四态名称各自的含义、不设阈值、以及「这个页面是状态读数，不是预警」。

关键是**不复制一份文案**：面板组件与「筛选 ≠ 预警」的句式与 `/screen` 共用，只有主语用词不同（均线位置 / 筛选）。均线到线方案的 `explain` 与 `/screen` 里选同一方案时看到的完全相同——两处都来自 `PRESETS` 的同一份元数据。

**Blocked by:** 04 — 筛选方案说明元数据与「这套条件在找什么」面板

**Status:** done

- [x] `/ma` 头部有同一套可折叠面板，默认收起，标题与 `/screen` 一致
- [x] 面板内容明确写清：到线 = 当日振幅覆盖该均线（`adjLow ≤ ma ≤ adjHigh`）；方向锚点是当日后复权开盘价；振幅整段落在一侧时回退到「昨收 vs 昨日均线」判跳空；不设阈值，不是「偏离达到某个百分比」
- [x] 四态用词与 `GLOSSARY.md` 一致：上穿 / 下穿 / 上探未过 / 下探回升；不出现「越线」「碰线」这类旧词
- [x] 「筛选 ≠ 预警」说明在 `/ma` 可见且不可关闭，与 `/screen` 共用同一常量或元数据，只替换主语用词（代码检索确认不存在第二份文案）
- [x] `/ma` 与 `/screen?preset=ma_touch` 展示均线到线方案时，`conditions` / `notFor` 完全一致（同一份 `explain` 数据，不各写一份）
- [x] 面板展开不影响快照请求与结果；元数据失败时降级为一行提示 + 重试，表格照常可用
- [x] 1000px 窄屏面板单列、条件列表换行、无横向滚动

**备注**

- 均线位置是状态读数，不落库、不产生未读数；说明面板不得暗示它会产生预警。
- 不新增接口：`/ma` 复用 `GET /api/v1/screenings` 元数据里的 `ma_touch` 方案说明。

## 实施记录（2026-12-03）

- 后端零新增接口：`/ma` 直接读 `GET /api/v1/screenings` 里 `ma_touch` 的 `explain`（`lib/screeningPresets.js` 的会话缓存，与 `/screen` 同一份对象），两处文案不会分叉。
- `lib/screeningScope.js` 补回 `SCOPE_SUBJECT_MA = '均线位置'`：句式仍是同一个 `scopeNote(subject)`，05 票只加主语常量，没动文案。
- `MaPositionsPage.vue`：头部在「刷新」下方插入 `ScopeNote`（不可关闭）与 `PresetExplainPanel`（`v-model:open`，默认收起）；说明元数据与术语表走 `loadExplain(force)`，与快照 `load()` 完全解耦，失败只影响面板。`explainFailed` 用「拿不到 `ma_touch.explain`」判定，拿到过一次后刷新失败保留旧内容（与 `/screen` 同口径）。
- 面板正文里「均线到线」写成术语原名（原为「到线 = …」），前端 `GlossaryText` 才能把它链到 `/glossary#ma-touch`；同句其余判定口径未改，`test_screenings_api.py` 加了一条断言钉住这个原名。
- 与 `/screen` 的一致性验证方式是逐字比对：两边展开后的面板正文 `innerText` 完全相同（同一份 `explain`，无第二份文案）。
- 验收：`npm run build` 通过；`pytest` 相关三文件 39 passed，后端全量全绿（末尾 pytest 临时目录清理被本地 safe-delete 策略拦截，用例本身全部通过）；Chrome 实测 1440 / 1000 两档：`/ma` 面板默认收起、标题一致、展开新增请求 0 个、四态用词齐全、写明「后复权最低 ≤ 均线 ≤ 后复权最高」「昨收 vs 昨日均线」「不设阈值」「不是偏离达到某个百分比」、无「越线/碰线」旧词；1000px 横向溢出 0、面板内溢出 0；拦截 `/screenings` 500 时面板降级为「说明加载失败，重试」，快照接口仍 200、空态卡片照常渲染，解除拦截点重试后展开入口恢复。

## Review 修正（2026-12-03）

- **`/ma` 不再显示前置硬过滤与排序截断**：`/ma` 的快照不过硬过滤（只剔停牌）、不截断 100 只、排序按本地偏离绝对值，把筛选方案的 `filters` / `ranking` 搬过去等于告诉用户一件不成立的事。`PresetExplainPanel` 加 `showFilters` / `showRanking`（默认 `true`），`/ma` 传 `false`，只共用判定条件与边界说明——票面本来就只要求 `conditions` / `notFor` 一致。验收从「整段逐字相同」改为「conditions + notFor 两页一致，`/screen` 多出 filters/ranking」。
- **固定说明不再是「只换主语」**：`/ma` 是状态读数、不产生预警（本票备注），照搬「只做当日条件过滤」会把它说成一次筛选并暗示它会推送。`screeningScope.js` 改成按页给「主语 + 谓词」：筛选「只做当日条件过滤」、均线位置「是当日读数」，后半句仍完全共用。这是对票面「只替换主语用词」的有意偏离，理由是本票备注与 FR-07 的语义优先级更高。
- **两页的说明状态收敛到 `presetExplainState(presetId)`**（`lib/screeningPresets.js`）：`/screen` 与 `/ma` 不再各写一份 `failed` / `loading` 推导，加载态口径统一为「还没有可渲染说明时才算加载中/失败」。
- `ma_touch` 的方向条件改成「按方向收窄时：……」，不再假设读者当前就在用方向控件（`/ma` 没有这个控件）。
- 未采纳：FR-12 埋点仍未实现——这是 01 号 map 的既定决定（本期不做，M-01~M-04 改人工走查），由 08 号票回写 PRD。
