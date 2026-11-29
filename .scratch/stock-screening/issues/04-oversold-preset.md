# 04: 超跌反弹预设

**Spec:** `docs/specs/2026-11-28-quant-stock-screening.md`

**What to build:** 在 03 的页面上新增「超跌反弹」方案，端到端可用：用户切换 Tab、调整 N 与回撤阈值，看到按回撤幅度排序的候选。

**Blocked by:** 03（趋势突破前端页）

**Status:** ready-for-agent

- [ ] `GET /api/v1/screenings` 元数据新增 `oversold`；`GET /api/v1/screenings/oversold?n=20|60&threshold=10..30` 可用
- [ ] 条件：回撤 `(max(前 N 日 adjClose) − adjClose) / max(...) ≥ threshold`；当日 `pctChg > 0` 且 `close > open`
- [ ] 默认 N=20、threshold=15；N 只允许 20/60；threshold 允许 10–30
- [ ] 排序：回撤幅度降序；同分成交额降序、代码升序；最多 100 条
- [ ] `evidence` 形如“20 日回撤 18%，今日 +2.1%”
- [ ] 参数越界 400；不静默 clamp
- [ ] 前端新增「超跌反弹」Tab 与 N/阈值控件；运行、空态、截断沿用 03
- [ ] 边界测试：回撤 14.99% / 15% / 15.01%；`pctChg = 0` 不命中；`close = open` 不命中
- [ ] 不改变趋势突破的行为与排序
