# 07: 说明元数据完整性断言

**Spec:** `quant/docs/specs/2026-12-01-quant-rule-explainability.md`（FR-11）

**What to build:** 用 pytest 把「说明不许腐化」变成机器可查的约束。以后任何一次加规则类型、调筛选方案、改硬过滤阈值，只要说明没跟上，测试就红——而不是等用户在页面上读到一句与判定不符的话。

这是整个 feature 的唯一防腐层：说明文案与判定代码分处两个文件，人一定会忘，只能靠断言。

**Blocked by:** 02 — 规则类型说明接口、04 — 筛选方案说明元数据

**Status:** ready-for-agent

- [ ] 遍历 `GET /api/v1/rules/types` 的 5 条记录，断言 `what / how / windowRole / dataNeeded / notFor / example.text` 非空，`notFor` 不是空串，`caveats` 长度 1–3
- [ ] 遍历 `GET /api/v1/screenings` 的 5 套方案，断言 `explain.conditions`（2–5 条）与 `explain.filters`（≥ 1 条）非空，`explain.notFor` 非空，`explain.caveats` 长度 1–3
- [ ] 长度约束：`what` ≤ 24 字、`how` ≤ 60 字、单条 `caveats` ≤ 120 字、术语 `definition` ≤ 120 字；超长时失败并指出字段与类型/方案 id
- [ ] 禁用词断言：说明文本（规则、方案、术语三处的全部字段）不含「最强」「第一」「稳赚」「必涨」「保底」「无风险」「高胜率」；失败时返回命中的词与字段路径
- [ ] 常量一致性断言：说明文本中出现的硬过滤数值必须等于常量格式化后的值——60 根 K 线、5000 万、2 元、100 条、前 5 日均量；常量改动而文案未改时失败并提示常量来源
- [ ] 判定式方向断言：突破与均线穿越的 `thresholdRole` 为 `null`；放量说明含「≥」、缩量含「≤」；超跌说明含回撤百分比口径
- [ ] 术语引用可解析：说明文本中出现的术语条目（量比、回撤、后复权价、边沿触发等）都能在 `/glossary` 的 `anchor` 集合里找到对应项
- [ ] 断言失败信息指明具体类型/方案 id 与缺失字段，不输出泛化的 `assert False`
- [ ] 断言不依赖真实行情数据，纯读元数据；不覆盖埋点（本期不做埋点）

**备注**

- 断言放在 `backend/tests/` 下，与现有 `test_rules_api.py` / `test_screenings_api.py` 同一层，通过 `TestClient` 读接口，不直接 import 常量后再自证。
- 明确不做的事：不测 CSS 像素、不测文案用词风格、不对真实行情做断言。
