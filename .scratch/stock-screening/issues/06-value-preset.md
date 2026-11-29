# 06: 低估值预设

**Spec:** `docs/specs/2026-11-28-quant-stock-screening.md`

**What to build:** 新增「低估值」方案，端到端可用：用户调整分位 20/30，看到按 E/P 排序、盈利为正且排除壳价值的候选，并看到行业偏斜提示。

**Blocked by:** 05（放量异动预设）

**Status:** ready-for-agent

- [ ] `GET /api/v1/screenings` 元数据新增 `value`；`GET /api/v1/screenings/value?pct=20|30` 可用
- [ ] 条件：`peTTM > 0`、`pbMRQ > 0`、`pcfNcfTTM > 0`、`peTTM ≥ 3`
- [ ] 剔除全市场最小 30% 市值：用 `close × volume / (turn/100)` 近似流通市值；`turn` 为 0 或缺失的标的不参与
- [ ] E/P = `1 / peTTM`；在有效股票池内取前 20%（可选 30%）
- [ ] 默认 `pct=20`；排序 E/P 降序；同分成交额降序、代码升序；最多 100 条
- [ ] `evidence` 形如“E/P 9.1%，PE 11.0”
- [ ] 参数越界 400；不静默 clamp
- [ ] 前端新增「低估值」Tab 与分位控件；页面明示“无行业分类，结果可能偏向金融/地产/建筑”
- [ ] 边界测试：PE ≤0、0<PE<3、PB≤0、PCF≤0、最小 30% 市值、E/P 20% 分位边界、`turn=0`
- [ ] 不改变前三个方案的行为与排序
