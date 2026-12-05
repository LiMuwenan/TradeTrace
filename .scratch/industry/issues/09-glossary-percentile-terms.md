# 09: 术语表补「百分位 / 行业 PE 百分位 / 亏损股」

**What to build:** 页面上出现「行业 PE 百分位 12」这种数，我得能点进术语表知道它是什么意思、以及它**不是**什么意思。同时把仓库里两个被混用的词分开：现有「分位」是截断线（取前两成），新词「百分位」是位次（排在 12% 的位置）。

**Blocked by:** None（can start immediately）——口径已在 05 的决策与根 `GLOSSARY.md` 里定稿，不依赖代码

**Status:** done

- [x] 术语表出现「百分位」「行业 PE 百分位」「亏损股」三条，定义与根 `GLOSSARY.md` 一致
- [x] 「百分位」写清：不是「分位」（那是截断线）、不是历史分位、不是全市场排名
- [x] 「亏损股」写清：不是 ST 股、不是缺数据；PE 无意义但 PB 仍可用
- [x] 「分位」条目与「百分位」互相指向，读任一条都能看到另一条
- [x] 术语表页能把三条新词按锚点直接打开（深链接可用），分组与搜索行为与既有条目一致
- [x] 说明长度上限断言不被新词撑破（`MAX_DEFINITION` 等既有边界）
- [x] 术语表按现有分组归位（数据口径类），锚点符合既有命名规则

## 实施记录（2026-12-05）

- 三条写进 `app/services/glossary.py` 的 `GLOSSARY_ITEMS`，落在 `GROUP_MEASURE`（数据口径类）、紧随「分位」，
  锚点 `percentile` / `industry-pe-percentile` / `loss-making-stock`。
- 长度：百分位 81 字、行业 PE 百分位 78 字、亏损股 69 字，都在 `MAX_DEFINITION = 120` 以内；
  评审后补了两处与根词条对齐的细节：「百分位」加「只看当前快照」，「行业 PE 百分位」点明用的是「估值样本」（不是聚合用的有效样本）；
  每条都带「不是…」反例（`test_every_item_has_renderable_fields` 守着）。
- 「分位」的 `related` 补上「百分位」，反向也指向「分位」——`test_quantile_and_percentile_point_at_each_other` 守着互指。
- 术语页不新增交互：锚点是卡片 `id`，直链、页内互跳、浏览器前进后退都走既有 `focusHash`；
  三条新词在 `/glossary#percentile` 等地址下实测可打开并高亮（`quant/docs/reports/2026-12-05-industry-heat-page/04..06-*.png`）。
- 页面无搜索框，故「搜索行为与既有条目一致」自然成立；分组渲染来自接口的 `groups`，前端不写死组名。
- 测试：`test_glossary_api.py` 的 `REQUIRED_TERMS` / `PINNED_ANCHORS` 各加三条，另加两条内容断言
  （互指、三个词各自说清「不是什么」）。

## 备注

- 「估值样本」只在根 `GLOSSARY.md` 有词条、还没进接口术语表；05 号票把百分位真正露在页面上时，
  若说明面板需要链到它，再补一条（本轮票面只点了三个词）。
