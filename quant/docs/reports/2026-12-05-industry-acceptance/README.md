# 行业维度端到端验收（10 号票）取证

2026-12-05。用仓库随带的真实工作簿 `docs/data/申万行业分类2021.xlsx`（5216 行）把整条线走了一遍，
行情用 `G:\各种资料\量化数据\data\market` 的真实数据（最新交易日 2026-12-01）。
页面证据用生产构建（`npm run build`）+ `python -m app` 托管 `web/dist` 截取。

## 场景数据

- 正常态 / 下钻 / 骨架：`quant/data/e2e-acceptance/meta`（真实 meta.db 副本 + 真实工作簿导入）。
- 未导入：`noclass/meta`（真实 meta.db 副本，行业三表为空）。
- 样本不足：`sparse/`（真实 meta.db 副本 + 导入分类，行情只留 1990/1991 两年，最新交易日 1991-12-31 仅 13 只）。
- 无当日行情：`nomarket/`（有分类，行情目录为空）。
- 请求失败保留旧表：交互态，取证在 `../2026-12-05-industry-heat-page/10-request-failed-keeps-old-table.png`（02 号票验收时掐接口实测）。

## 截图

| 文件 | 内容 |
|---|---|
| `01-main-1440x900.png` | 主视图：31 行 × 当日/5日/20日，当日降序，数据日期 2026-12-01、覆盖 5216 只 |
| `02-drill-electronics-1440.png` | 二级下钻 `/industry/270000`：电子 6 个二级行业，父行与一级页同源 |
| `03-main-narrow-1000.png` | 1000px 窄视口，布局可读 |
| `04-not-imported.png` | 五态之「未导入」：整页空态 + 去数据导入 |
| `05-insufficient-sample.png` | 五态之「样本不足」：31 行全部样本不足，破折号占位 |
| `06-no-market-data.png` | 五态之「无当日行情」：分类就绪、行情未入库 |
| `07-loading-skeleton.png` | 五态之「加载骨架」（CDP 导航后 120ms 截帧，`shoot-skeleton.mjs`） |

`shoot-skeleton.mjs` 用 CDP 驱动真实 Chrome 抓加载早期帧，无第三方依赖。

## 配套证据脚本

过程脚本与原始输出在 `.scratch/industry/e2e/`：

- `step1_import.py` → `step1-out.json`：CLI 与 Web 上传双通道导入真实工作簿，快照逐行 digest 相同；
- `step2_consistency.py` → `step2-out.json`：温度页 / 筛选 / 日报三处口径一致（电子，当日 +4.60%、上涨 425/484）；
- `step3_messages.py` → `step3-out.json`：满量日报三条消息字节数与超长兜底续发；
- `step4_failures.py` → `step4-out.json`：缺表拒绝（E1）与覆盖数下降（W4）；
- `step5-terms-out.json`：说明文案 ↔ 术语表链接审计。
