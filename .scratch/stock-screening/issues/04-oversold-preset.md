# 04: 超跌反弹预设

**Spec:** `quant/docs/specs/2026-11-28-quant-stock-screening.md`

**What to build:** 在 03 的页面上新增「超跌反弹」方案，端到端可用：用户切换 Tab、调整 N 与回撤阈值，看到按回撤幅度排序的候选。

**Blocked by:** 03（趋势突破前端页）

**Status:** done

- [x] `GET /api/v1/screenings` 元数据新增 `oversold`；`GET /api/v1/screenings/oversold?n=20|60&threshold=10..30` 可用
- [x] 条件：回撤 `(max(前 N 日 adjClose) − adjClose) / max(...) ≥ threshold`；当日 `pctChg > 0` 且 `close > open`
- [x] 默认 N=20、threshold=15；N 只允许 20/60；threshold 允许 10–30
- [x] 排序：回撤幅度降序；同分成交额降序、代码升序；最多 100 条
- [x] `evidence` 形如“20 日回撤 18%，今日 +2.1%”
- [x] 参数越界 400；不静默 clamp
- [x] 前端新增「超跌反弹」Tab 与 N/阈值控件；运行、空态、截断沿用 03
- [x] 边界测试：回撤 14.99% / 15% / 15.01%；`pctChg = 0` 不命中；`close = open` 不命中
- [x] 不改变趋势突破的行为与排序

## 实施记录（2026-11-29）

- 后端 `PRESETS` 新增 `oversold`：默认 N=20、threshold=15；N 只允许 20/60，threshold 接受 10–30；参数校验从方案元数据生成，错误文案不再硬编码。
- 条件：共享硬过滤后，`(max(前 N 日 adjClose) − adjClose) / max(...) ≥ threshold`，且当日 `pctChg > 0`、`close > open`；排序按回撤幅度降序，同分成交额降序、代码升序。
- 为避免急跌日上千只命中拖慢页面，预过滤只收集候选；仅对排序前 100 做 `signal_at` 最终确认并组装 evidence。真实全市场 2026-11-27：命中 1,341、返回 100、**0.531s**。
- 前端新增「超跌反弹」Tab、N 与回撤阈值控件；切 Tab 自动跑一次，改参数仍需点「开始筛选」；空态按方案提示“降低回撤阈值”或“缩短时间窗”。
- 测试：筛选 service + API 22 passed；筛选/规则/详情/数据/健康/静态回归 76 passed；`npm run build` 通过。
- Review 修正：参数默认/边界统一从 `PRESETS` 取；补 oversold tie-break 用例；空态按方案分支；预过滤与共享内核确认分离。
- 暂留给 08/09：URL query、粘性表头、窄屏隐藏次要列、404 无数据分支、>100 调参提示。
