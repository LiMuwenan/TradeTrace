# 规则可解释性验收记录

- 日期：2026-12-03
- 范围：`quant/docs/specs/2026-12-01-quant-rule-explainability.md` 的 FR-01 ~ FR-11 逐条走查（FR-12 埋点本期不做，见第 6 节）
- 实现票：`.scratch/rule-explainability/issues/01` ~ `07`
- 截图目录：`quant/docs/reports/rule-explainability-2026-12-03/`（1440×900 与 1000×800 各一套，共 36 张）
- 机器可查的走查断言：同目录 `checks.json`（38 条）、`checks-degradation.json`（14 条）、`checks-edge.json`（4 条）

## 1. 环境与数据

| 项 | 值 |
|---|---|
| 后端 | FastAPI + uvicorn，`127.0.0.1:8000`，读真实行情目录 `E:/资料/证券` |
| 前端 | `npm run dev`（Vite 6，`127.0.0.1:5173`，`/api` 反向代理到 8000） |
| 行情 | 库内最近已入库交易日 **2026-12-01**；当日进入候选池的只数随方案不同（页脚分别显示「从 3703 只中筛出」「从 3692 只中筛出」），本记录未追查这 11 只的差异来源 |
| 用户数据 | `meta.db` 复制到临时目录后用 `QUANT_META_DIR` 指向副本；验收建的 4 个自选与 3 条规则只写进副本，仓库与生产库未被写入 |
| 截图 | Playwright 驱动本机 Chrome，无头模式，两档视口，整页截图 |
| 独立复算 | DuckDB 直读 `E:/资料/证券/2026.parquet`，不复用 `app/services/*`，避免「用被测代码自证」 |

验收用的 3 条规则（仅存在于临时 `meta.db`）：突破 60 日、放量 5 日均量（阈值 1.5）、均线穿越 20 日。4 个自选：`sh.600519`、`sz.002014`、`sh.600702`、`sh.600000`。

## 2. 自动化

| 项 | 结果 |
|---|---|
| 后端全量 | `pytest -q` **432 passed**（0 failed）。收尾时 pytest 清临时目录被本机安全策略拦截，属环境拦截，非用例失败 |
| 07 号票断言 | `pytest tests/test_metadata_integrity.py -q` → **9 passed**（日志：`pytest-metadata-integrity.log`） |
| 接口分模块 | `test_rule_types_api` 11 / `test_screenings_api` 20 / `test_glossary_api` 6 / `test_why_detail` 12 / `test_ma_positions_api` 12 / `test_rules_api` 16，全部通过 |
| 前端构建 | `npm run build` 通过；只有既有的 `StockDetailPage` chunk 体积警告（echarts 懒加载），未新增依赖 |
| 页面走查 | 两档宽度共 56 条断言全部通过（38 + 14 + 4），明细见 3 份 `checks*.json` |

## 3. FR 逐条走查

| FR | 验收标准 | 结论 | 证据 |
|---|---|---|---|
| FR-01 | 5 条记录字段完整；缺 `notFor` 时测试失败 | 通过：`breakout / oversold / volume_surge / volume_shrink / ma_cross` 五条齐备，`what/how/windowRole/thresholdRole/params/dataNeeded/notFor/caveats/example` 全有值 | `rules-type-volume-*.png`、`test_rule_types_api.py` 11 passed、07 断言 |
| FR-02 | 各方案 `explain` 非空，5 套都过完整性断言 | 通过：`conditions` 2–5 条、`filters` 5 条、`ranking`、`notFor`、`caveats` 1–3 条 | `screen-panel-value-*.png`、`test_screenings_api.py` 20 passed |
| FR-03 | 条目数 ≥ 10，`definition` ≤ 120 字；说明中的术语可跳锚点 | 通过：18 条，分「判定类 / 数据口径类 / 流程类」三组 | `glossary-anchor-*.png`、`glossary-back-*.png` |
| FR-04 | 选「放量」显示判定式与阈值说明；选「突破」隐藏阈值并写明不需要阈值；接口失败仍可建规则 | 通过（三档都走） | `rules-type-volume-*.png`、`rules-type-breakout-*.png`、`fallback-rules-*.png` |
| FR-05 | 点「怎么判定」就地展开、再点收起；多条展开互不影响 | 通过：展开后按钮变「收起说明」；先开 A 再开 B，两条同时保持展开 | `rules-card-expand-*.png`、`rules-two-cards-expand-*.png` |
| FR-06 | 低估值面板显示实际门槛与「不适合」；URL 直进按方案渲染；收起不改变筛选行为 | 通过（措辞差异见 5.2）：`PE(TTM) > 0 且 ≥ 3，PB(MRQ) > 0，PCF(TTM) > 0`；`?preset=oversold` 显示超跌条件；收起/展开结果同为 40 只 | `screen-panel-value-*.png`、`screen-preset-oversold-*.png` |
| FR-07 | 两页都有固定说明；文案来自统一常量 | 通过：`/screen`「筛选只做当日条件过滤…」、`/ma`「均线位置是当日读数…」，同出 `web/src/lib/screeningScope.js` | `screen-panel-*.png`、`ma-panel-open-*.png` |
| FR-08 | 趋势行显示收盘 vs 前 60 日最高；放量行显示四项；后端未给明细时显示「暂无明细」 | 通过（三档都走） | `screen-why-*.png`、`screen-why-volume-*.png`、`fallback-why-empty-*.png` |
| FR-09 | `#volume-ratio` 定位并高亮；说明里点术语可跳、可返回；1000px 单列无横向溢出 | 通过：跳转落在 `/glossary#volume-ratio`，返回回到 `/screen?preset=volume&k=2` | `glossary-anchor-*.png`、`glossary-back-*.png` |
| FR-10 | 前端检索无 `thresholdHint`、无 `RULE_TYPE_LABELS` | 通过：前端 0 命中；`RULE_TYPE_LABELS` 只在 `backend/app/services/rules.py` | 第 4 节 |
| FR-11 | 断言覆盖字段完整性、长度、禁用词、常量一致 | 通过 | `pytest-metadata-integrity.log` |
| FR-12 | 五个事件上报 | **本期不做**（决策见第 6 节） | — |

**异常与边界清单**（PRD 第十二节）

| 场景 | 结论 | 证据 |
|---|---|---|
| 规则类型元数据 5xx | 通过：说明区「说明加载失败，可重试」，类型下拉退化为「已有类型 + 当前值」，名称/范围/时间窗可用，可提交 | `fallback-rules-*.png` |
| 方案元数据 5xx | 通过：面板降级为「说明加载失败，重试」一行，「开始筛选」仍可用；但参数下拉没有第二份来源可渲染（见 5.3） | `fallback-screen-*.png` |
| 结果行缺 `why` | 通过：展开显示「暂无明细」，不报错 | `fallback-why-empty-*.png` |
| URL 带非法 preset | 通过：就地提示，不渲染说明面板 | `edge-invalid-preset-1440.png` |
| 术语锚点不存在 | 通过：回到页面顶部并提示「未找到该术语（#no-such-term）」 | `edge-missing-anchor-1440.png` |
| 窄屏 | 通过：`/screen`、`/rules`、`/ma`、`/glossary` 四页 1000px 下 `scrollWidth - clientWidth = 0` | `checks.json` |

## 4. 前端无业务口径副本

```
grep -rn "thresholdHint" quant/web/src quant/backend/app   → 0 命中
grep -rn "RULE_TYPE_LABELS" quant/web/src                  → 0 命中（只在 backend/app/services/rules.py）
grep -rn "前 5 日均量|5000 万" quant/web/src               → 0 命中
```

前端保留的按类型文案只有 `RulesPage.vue` 的 `paramText(rule)`，用于列表行的一句话摘要（「放量 · 5 日均量 · 量比 ≥ 1.5」），由规则自身参数拼出，不是判定口径的第二份副本——这是 03 号票明确保留的（说明文案仍全部来自 `/rules/types`）。`lib/screeningScope.js` 是「筛选 ≠ 预警」句式的唯一来源，PRD FR-07 允许「统一常量或元数据」。

## 5. 真实数据核对（3 条）

交易日均为 **2026-12-01**。下表「页面」列取自截图里的明细文字，「复算」列由 DuckDB 直读 Parquet 重算。

### 5.1 趋势突破 —— 一致

标的 `sz.002014` 永新股份（`/screen?preset=trend`，N=60）

| 项 | 页面明细 | 复算 | 判定 |
|---|---|---|---|
| 后复权收盘 vs 前 60 日最高 | `127.14 / > 126.82` | 11.95 × 10.63892 = **127.1351**；前 60 根（2026-08-31 ~ 2026-11-30）最高后复权收盘 **126.8159** | 一致 |
| 突破幅度 | `+0.3% / > 0.0%` | (127.1351 ÷ 126.8159 − 1) = **+0.2517%** → 一位小数 **+0.3%** | 一致 |
| 量比 | `1.21 / ≥ 1.00` | 4,307,173 ÷ mean(2,829,260 / 3,256,100 / 2,580,940 / 3,886,521 / 5,181,470) = 4,307,173 ÷ 3,546,858.2 = **1.2144** → **1.21** | 一致 |
| 成交额 | `5131 万 / ≥ 5000 万` | 51,314,996.09 元 = **5131.5 万** | 一致 |

### 5.2 放量异动 —— 一致

标的 `sh.600702` 舍得酒业（`/screen?preset=volume&k=2`；当日默认 `k=2.5` 零命中，故按 2 倍走查）

| 项 | 页面明细 | 复算 | 判定 |
|---|---|---|---|
| 量比 | `2.16 / ≥ 2.00` | 当日量 ÷ 前 5 日均量 = **2.1568** → **2.16** | 一致 |
| 当日涨跌幅 | `+0.4% / > 0.0%` | `pctChg` 0.4155 → **+0.4%** | 一致 |
| 近 20 日价格位置 | `24.3% / ≤ 30.0%` | 20 根后复权区间 最低 71.7658 / 最高 92.5011，收盘 76.7974 → **24.2656%** → **24.3%** | 一致 |
| 换手率 | `3.3% / ≥ 2.0%` | `turn` 3.3146 → **3.3%** | 一致 |

位置一项第一次复算写成 22.39% 并判为不一致，原因是复算用了收盘价区间；判定式用的是「区间最高/最低价」（`_volume_position` 取 `adj_high` / `adj_low`），按说明文字「区间取后复权最高与最低」改为高低价后与页面一致——说明文案在这点上足以让人自行复现。

### 5.3 均线到线 —— 一致

标的 `sh.600519` 贵州茅台（`/screen?preset=ma_touch`，MA20）

| 项 | 页面明细 | 复算 | 判定 |
|---|---|---|---|
| MA20 均线值 | `11137.77` | 20 根后复权收盘均值 **11137.7705** | 一致 |
| 当日最高 / 最低 | `11399.81 / 11121.19 覆盖 11137.77` | 最高 **11399.8137**、最低 **11121.1896**，最低 ≤ 均线 ≤ 最高 | 一致 |
| 触及方向 | `下探回升`（`touchType = touch_down`） | 开盘 11230.32 在均线上方 → 盘中最低 11121.19 跌破 → 收盘 11358.63 收回 | 一致 |
| 方向依据 | 同上文字 | 后复权开盘 **11230.3231**、收盘 **11358.6298** | 一致 |

## 6. 与 PRD 的偏差与已知限制

1. **FR-12 埋点不做**：本期无统一埋点通道，M-01 ~ M-04 改为上线后人工走查。已回写 PRD 变更记录与遗留问题（含恢复条件）。
2. **FR-06 文案措辞与 PRD 引文不同**：PRD 写「PE > 0 且 ≥ 3、PB > 0、PCF > 0」，实现为「PE(TTM) > 0 且 ≥ 3，PB(MRQ) > 0，PCF(TTM) > 0」；「不适合」用「金融/地产/建筑」，PRD 用「金融、地产、建筑」。语义一致，验收判通过，PRD 引文不改（以字段说明为准）。
3. **方案元数据冷启动失败时参数控件不可用**：`/screen` 与 `/ma` 的说明与参数同出一个接口，接口首次就失败时只剩「开始筛选」按后端默认参数跑，没有时间窗/阈值下拉。04、05 号票已记录该取舍（再造一份参数定义等于违反单一事实源），本次验收确认现象与记录一致，已写进 PRD 遗留问题 OP-04。
4. **`why` 契约比 PRD 多两个语义**：`tone`（涨跌着色）与 `passed: null`（该项没有判定）。PRD 已补写字段契约，见第十二节。
5. **1000px 下结果表仍需表内横向滚动**：页面本身无横向溢出（0px），但表格 `min-w` 1040 / 1080，右半列要横向滚动才可见。属 05 号票既有的表宽问题，不在本票范围。

## 7. 结论

FR-01 ~ FR-11 全部通过；FR-12 按已定决策不做并已在 PRD 与遗留问题中留痕。说明与判定在真实数据上逐项对得上（趋势 / 放量 / 均线各一条，数字与独立复算一致到显示精度），降级与异常路径均可复现。允许上线。
