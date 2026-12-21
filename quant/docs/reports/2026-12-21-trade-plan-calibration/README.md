# 校准回写与校准状态呈现：页面取证（13 号票）

2026-12-21。生产构建（`npm run build` + FastAPI 托管 `web/dist`），1440×900 视口，
CDP 驱动真实 Chrome 截图并读取 DOM（`shoot.mjs`）；隔离临时 `parquet` 与 `meta`
副本，未改动真实用户数据。

数据：本地小份 Parquet（2025–2026，最新交易日 2026-06-15），五个筛选方案与四套交易
计划模板当前校准元数据均为 `uncalibrated`（未校准，数据截至 2026-12-01 未补全）。
复现：临时目录放 `config.toml`（端口 8150）→ 以 `QUANT_CONFIG` 启动后端 →
`node shoot.mjs`（脚本自动拉起 Chrome 调试端口 9350）。

## 验收结论（`measurements.json`）

| 验收项 | 实测 |
|---|---|
| 筛选页方案处校准标注 | `/screen?preset=trend` 当前方案旁显示「未校准」；`trend` / `oversold` / `volume` / `value` / `ma_touch` 五个方案均显示「未校准」 |
| 建计划选模板处校准标注 | `/stocks/sh.601398` 点「加入计划」打开弹窗；四套可选模板（趋势突破 / 均线到线回踩 / 超跌反弹 / 网格）均带「阈值未校准」标注，未通过模板不出现 |
| 控制台错误 | `Runtime.exceptionThrown` 为空（`measurements.json` 的 `errors: []`） |

## 截图

| 文件 | 内容 |
|---|---|
| `01-screening-uncalibrated.png` | 股票筛选页：方案 Tab 右侧「未校准」标注 |
| `02-add-plan-template-uncalibrated.png` | 加入交易计划弹窗：四套模板均标「阈值未校准」 |

## 实现口径备注

- 校准判定与元数据集中在 `app/services/calibration.py`；筛选方案元数据每项返回
  `calibration: { status, calibratedOn, reason }`，交易计划模板接口继续只返回可选模板。
- 前端 `calibrationText` 统一文案：筛选页显示「已校准 · 日期 / 未校准 /
  未通过回测验证（原因）」；交易计划模板处显示「已校准 · 日期 / 阈值未校准」
  （`failed` 模板由后端过滤不出现）。
- 当前数据未补全，统一保持 `uncalibrated`；首份带日期校准状态报告见
  `quant/docs/backtest/2026-12-21-calibration-status.md`，README 与对应 spec
  默认值表已链接报告与校准日期（为空表示尚未校准）。
