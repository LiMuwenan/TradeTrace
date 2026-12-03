# 07: 说明元数据完整性断言

**Spec:** `quant/docs/specs/2026-12-01-quant-rule-explainability.md`（FR-11）

**What to build:** 用 pytest 把「说明不许腐化」变成机器可查的约束。以后任何一次加规则类型、调筛选方案、改硬过滤阈值，只要说明没跟上，测试就红——而不是等用户在页面上读到一句与判定不符的话。

这是整个 feature 的唯一防腐层：说明文案与判定代码分处两个文件，人一定会忘，只能靠断言。

**Blocked by:** 02 — 规则类型说明接口、04 — 筛选方案说明元数据

**Status:** done

- [x] 遍历 `GET /api/v1/rules/types` 的 5 条记录，断言 `what / how / windowRole / dataNeeded / notFor / example.text` 非空，`notFor` 不是空串，`caveats` 长度 1–3
- [x] 遍历 `GET /api/v1/screenings` 的 5 套方案，断言 `explain.conditions`（2–5 条）与 `explain.filters`（≥ 1 条）非空，`explain.notFor` 非空，`explain.caveats` 长度 1–3
- [x] 长度约束：`what` ≤ 24 字、`how` ≤ 60 字、单条 `caveats` ≤ 120 字、术语 `definition` ≤ 120 字；超长时失败并指出字段与类型/方案 id
- [x] 禁用词断言：说明文本（规则、方案、术语三处的全部字段）不含「最强」「第一」「稳赚」「必涨」「保底」「无风险」「高胜率」；失败时返回命中的词与字段路径
- [x] 常量一致性断言：说明文本中出现的硬过滤数值必须等于常量格式化后的值——60 根 K 线、5000 万、2 元、100 条、前 5 日均量；常量改动而文案未改时失败并提示常量来源
- [x] 判定式方向断言：突破与均线穿越的 `thresholdRole` 为 `null`；放量说明含「≥」、缩量含「≤」；超跌说明含回撤百分比口径
- [x] 术语引用可解析：说明文本中出现的术语条目（量比、回撤、后复权价、边沿触发等）都能在 `/glossary` 的 `anchor` 集合里找到对应项
- [x] 断言失败信息指明具体类型/方案 id 与缺失字段，不输出泛化的 `assert False`
- [x] 断言不依赖真实行情数据，纯读元数据；不覆盖埋点（本期不做埋点）

**备注**

- 断言放在 `backend/tests/` 下，与现有 `test_rules_api.py` / `test_screenings_api.py` 同一层，通过 `TestClient` 读接口，不直接 import 常量后再自证。
- 明确不做的事：不测 CSS 像素、不测文案用词风格、不对真实行情做断言。

## 实施记录

- **落点**：`backend/tests/test_metadata_integrity.py`，9 个用例；全部经 `TestClient` 读 `/rules/types`、`/screenings`、`/glossary`，不写行情、不联网（名称字典用假 provider 占位）。
- **失败信息**：每个用例把违规收集成列表后一次性 `assert not issues`，路径统一写成 `rules/types[breakout].how`、`screenings[volume].explain.caveats[0]`、`glossary[量比].definition`，带 id 不带下标，能直接定位。空文案按 `conditions / filters / caveats` 分组报，不写「第 N 条」。
- **常量一致性分两类**：固定门槛（60 根 K 线 / 5000 万 / 2 元 / 100 条）用「文案必须包含常量格式化后的串」；数量窗口（前 5 日均量）用「从文案里正则读出 N，再与常量比对」——后者能报出「文案写 7、常量是 5」这种分叉。两类都用变异验证过确实会红。
- **新增常量 `screening.VOLUME_AVG_WINDOW = 5`**：原先「前 5 日均量」在 4 处文案、2 处切片、`_VolumeRule.window` 里各写一遍；抽成常量后文案与判定同源，断言拦的是「有人再写死一个新数字」。
- **超跌口径拆开断言**：「`how` 含 `× 100`」「`how` 含 `阈值`」「`thresholdRole` 含 `%`」三条分开，合并成一段会被彼此兜住——review 指出过这一点。
- **术语校验的方向**：正向查「说明里用到的、术语表认得的词，都必须有 anchor」，并钉住票面点名的 4 个词（量比 / 回撤 / 后复权价 / 边沿触发）既在说明里出现、也在术语表里有条目。局限写在用例 docstring 里：机器认不出「说明里出现但术语表没有的新词」，新增领域词要登记进 `TERMS_MUST_BE_DEFINED`。
- **删掉两份重复的禁用词清单**：`test_rule_types_api.py` / `test_glossary_api.py` 各自维护过一份（都缺「第一」），与本文件的 7 词清单必然分叉；删掉那两处循环，在两个文件 docstring 里注明统一由本文件负责。字段完整性、锚点固定等各接口自身的断言保持原样。
- **比票面多做的两项**（判定为同一条铁律）：「`thresholdRole` 有无」与求值侧 `THRESHOLD_RULE_TYPES` 集合相等（不只查 null，还查反向），以及「规则示例里的前 5 日均量」与 `params[window].default` 交叉核对——前者防「类型声明有阈值、后端悄悄丢掉」，后者防「改默认窗口后示例留在旧数字」。
- **验证**：`pytest` 432 passed；三条变异（截断条数写死 150、示例窗口写死 7、超跌判定式丢 `× 100`）均按预期变红并给出字段路径与常量来源。
