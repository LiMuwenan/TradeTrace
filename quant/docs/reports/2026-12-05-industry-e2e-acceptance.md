# 行业维度端到端验收报告（10 号票）

- 日期：2026-12-05
- 票：`.scratch/industry/issues/10-end-to-end-acceptance.md`
- 范围：用真实工作簿把「导入 → 快照 → 温度页 / 下钻 / 筛选 / 日报 / 推送」整条线走一遍，留下证据；这一票不补功能。
- 数据：真实工作簿 `docs/data/申万行业分类2021.xlsx`（sha256 `044446…2331`，5216 行个股归属；31 一级 / 134 二级 / 346 三级）；真实行情 `G:\各种资料\量化数据\data\market`（最新交易日 2026-12-01）。页面取证用生产构建托管（`npm run build` + `python -m app`），截图落 `quant/docs/reports/2026-12-05-industry-acceptance/`。

## 验收结论

**通过。** 八条验收标准逐项核对如下；过程中发现并修复了一个术语链路缺口（见「发现与处理」）。

### 1. 真实工作簿双通道导入，快照逐行相同 ✅

CLI（`python -m app.import_industry <工作簿> -y`）与 Web 上传（`POST /api/v1/industries/import/preview` + `/industries/import`）各导入到独立 meta 目录，两张快照逐行 digest 相同（`8c4535…ef2c29`）：

- 节点 511（一级 31 / 二级 134 / 三级 346），个股归属 5216；
- 覆盖数 5216，审计行 `result=ok`，来源分别为 `cli` / `web`，sha256 与文件一致；
- 警告 1 条：`[W2] 行情库中有 350 只本期无行业`（退市老票，预期内）。
- 原始输出：`.scratch/industry/e2e/step1-out.json`。

### 2. 同一只票同一天，三处数值一致 ✅

交易日 2026-12-01，行业「电子」（270000）：

| 处所 | 当日涨幅 | 上涨家数 | 样本 |
|---|---|---|---|
| 温度页 `/industry`（一级全景） | +4.6038% | 425 | 484 |
| 二级下钻 `/industry/270000` 父行 | 与一级页逐字相等；6 个二级的样本加总 484 = 父行 | — | 484 |
| 日报 `industryMoves`（前十之一） | +4.6038%（相等） | 425（相等） | 484 |
| 筛选 `value&scope=industry`（11 只命中） | 行业字段 `{code,name}` 与温度页一致 | — | — |

- 独立复核：不经 app 代码，直接用 DuckDB 读 Parquet 按 05 号票口径（同行 peTTM > 0、`bisect_left` 取整）重算这 11 只的行业内 PE 百分位，与接口返回的 `pePercentile` 全部相等（如 `sz.001309` / `sz.301308` = 0、`sh.688525` = 1）。
- 原始输出：`.scratch/industry/e2e/step2-out.json`（`allConsistent: true`）。

### 3. 满量日报实测与超长兜底 ✅

三段各满 20 行（触发 20 / 接近 20 / 均线到线 20 / 行业异动 10）：

| 消息 | 字节数（UTF-8） | 阈值 3800 |
|---|---|---|
| 行动条 | 2911 | ✅ |
| 观察条 | 2226 | ✅ |
| 市场条 | 441 | ✅ |

超长行文（一条 6002 字 / 18006 字节的接近阈值行）切成 8 条消息，全部 ≤ 3798 字节；首尾标记都在、`_char_chunks` 任意预算下拼回逐字相同（不切出半个汉字）。原始输出：`.scratch/industry/e2e/step3-out.json`。

真发不再重演：真实 `data/meta/meta.db` 的日报快照里，2026-11-27 与 2026-12-01 均有 `pushed_at` 与 ntfy 通道记录——08 号票上线后的每日投递已经在真实通道上发生过；本票验收不向真实 ntfy 主题重发，发送组装与字节边界由 `notify` 纯函数（本节实测）与 `tests/test_report_messages.py` 覆盖。实测字节与 spec 08 号票时的估算（2520 / 1960 / 650）量级一致、均低于阈值，估算数字是旧文案形状下的记录，以本次实测为准。

### 4. 失败场景留证 ✅

- **缺表**：删掉「个股归属」表的工作簿 → CLI 拒绝 `[E1] 缺少必需工作表「个股归属」`，旧快照保持可读，失败审计落库（`result=failed`，detail 含错误码）。
- **覆盖数下降**：先导全量（5216）再导裁剪版（4500 行）→ CLI 输出 `[W4] 覆盖数较上次减少 716 只（上次 5216，本次 4500），快照仍会替换`，审计里 coverage 4500、W4 写进 detail，库内 `stock_industry` 实际 4500 行。
- 另一发现：裁到 2600 行会先被 `[E6] 有效个股行 2600 少于 4000` 拒掉——覆盖数下降要触发 W4，裁剪行数必须 ≥ 4000，这个行为与 spec E6 一致。
- 原始输出：`.scratch/industry/e2e/step4-out.json`。

### 5. 五态与下钻截图 ✅

`quant/docs/reports/2026-12-05-industry-acceptance/`（组织方式同均线位置页那次）：

- 正常表（1440×900）、二级下钻（电子）、1000px 窄视口；
- 五态：加载骨架（CDP 120ms 截帧）/ 未导入 / 样本不足（1991-12-31 仅 13 只行情）/ 无当日行情 / 请求失败保留旧表——最后一种是交互态，沿用 02 号票验收时掐接口的取证 `2026-12-05-industry-heat-page/10-request-failed-keeps-old-table.png`，本轮未重演。
- 票面写的目录名是 `2026-12-04-industry-*`，实际落 `2026-12-05-industry-acceptance`（与同 feature 已有的 `2026-12-05-industry-heat-page` 等目录保持同日期系），属命名偏差，不影响内容。

### 6. 术语链路复核与完整性断言 ✅（发现一处缺口，已修复）

- **修复**：`/api/v1/glossary` 只有 19 条，日报「行业异动」不可用说明里的「有效样本」、温度页口径说明用到的「行业等权涨跌」「样本不足」「估值样本」都链不出去（这些词根 `GLOSSARY.md` 里都有，是 05 号票定名后没同步进术语接口）。已按根词条给 `app/services/glossary.py` 补四条（锚点 `industry-equal-weight-move` / `effective-sample` / `insufficient-sample` / `valuation-sample`；正文**改写自**根 `GLOSSARY.md` 同名条目、口径一致，压缩到接口 120 字上限内，保留「不是…」反例），并把日报详情页的不可用说明改用 `GlossaryText` 渲染——说明里的术语现在真的能链到 `/glossary`。
- 复核结果：筛选五套方案说明链到 12 个术语；日报说明链到「有效样本」。原始输出：`.scratch/industry/e2e/step5-terms-out.json`。
- `tests/test_metadata_integrity.py`（说明长度上限、必查术语、方向与常量一致性）+ `tests/test_glossary_api.py` 17 条全绿。

### 7. spec / ADR 偏差回写 ✅

- `quant/docs/specs/2026-12-04-行业维度.md`「术语接口新增三条」处补录：端到端验收再补四条术语 + 日报页说明改 `GlossaryText` 渲染（本报告第 6 条的修复）。
- 截图目录命名偏差已在第 5 条说明，票面文字不改（过程文档，以本报告为准）。
- ADR 0018 无偏差：行业数据全程只走 `meta.db` 三表与 `industry_import` 单一写入口，未触碰 Parquet / `Ingestor`。

### 8. typecheck / 测试 / 构建 ✅

- 后端 `pytest -q`：**533 passed**（修复后全量回归，1 个无关 deprecation warning）；
- 前端 `npm run build`：成功（chunk > 500kB 提示为既有状况，echarts 懒加载约定内）；
- 无新增依赖，锁文件无变化。

## 过程与环境

- 验收用的服务以 `QUANT_META_DIR` / `QUANT_PARQUET_DIR` 指到 `quant/data/e2e-acceptance/` 下的工作副本，**未改动**真实 `data/meta/meta.db`（其中行业快照仍为空，首次使用时按 04 号票的「数据状态 → 上传工作簿」导入一次即可）。
- 过程脚本与原始输出全部在 `.scratch/industry/e2e/`（step1–step5 及对应 `*-out.json` / `*-err.log`）。
