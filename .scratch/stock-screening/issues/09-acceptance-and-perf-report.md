# 09: 验收与性能报告

**Spec:** `docs/specs/2026-11-28-quant-stock-screening.md`（Testing Decisions、Further Notes）

**What to build:** 把整条链路验一遍，产出可评审的验收记录与性能报告。不新增功能。

**Blocked by:** 01–08

**Status:** ready-for-agent

- [ ] `pytest -q` 全绿；纯函数与 API 测试覆盖 spec 列出的边界、错误码、缓存
- [ ] 页面按 09 状态矩阵人工验收：0 / 1–10 / 11–100 / >100 / 无数据 / 请求失败 / 参数非法 / 已在自选 / 加入成功 / 加入失败；截图留档
- [ ] 真实数据冒烟：最新交易日跑四套方案，记录命中数、耗时、数据日期
- [ ] 性能报告：机器/环境、数据规模、四套单跑与一起跑的冷/热耗时；不以通过/失败为门槛
- [ ] 确认未改动规则预警行为：现有规则/预警测试全绿，`alert_rule` / `rule_state_event` 无迁移
- [ ] 把验收结果与性能报告写进本 ticket 的备注，供 spec 评审引用
