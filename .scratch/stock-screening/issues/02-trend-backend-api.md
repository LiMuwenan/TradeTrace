# 02: 趋势突破后端 API

**Spec:** `docs/specs/2026-11-28-quant-stock-screening.md`

**What to build:** 打通“全市场横截面读取 → 筛选 service → HTTP API”的后端链路。只实现趋势突破方案，但共享硬过滤、排序、100 条截断、命中依据、缓存和错误码一次到位。完成后可用 curl 独立验证，但还没有用户可见页面。

**Blocked by:** 01（提取共享信号内核）

**Status:** ready-for-agent

- [ ] `ParquetStore` 提供横截面/窗口读取方法，DuckDB SQL 只留在 storage 层；筛选不逐只调用 `series()`
- [ ] 共享硬过滤：非 ST、非停牌、库内 ≥60 根 K 线、当日成交额 ≥5000 万、收盘价 ≥2 元
- [ ] 趋势条件：后复权收盘 > 前 N 日最高后复权收盘；量比 ≥1.0（当日量 ÷ 前 5 日均量）；N 支持 20/60，默认 60
- [ ] 排序：突破幅度升序；同分成交额降序、代码升序；最多 100 条；返回 `total` / `returned` / `truncated` / `universeCount`
- [ ] `GET /api/v1/screenings` 返回趋势方案元数据：id、label、description、defaults、params schema
- [ ] `GET /api/v1/screenings/trend?n=20|60` 返回 `tradeDate`、`preset`、`params`、`ranking`、`universeCount`、`total`、`returned`、`truncated`、`items`
- [ ] `items` 字段：`code`、`name`、`close`（不复权）、`pctChg`、`amount`、`turn`、`evidence`；名称缺失返回空串，不编造
- [ ] 0 命中返回 200 + 空 `items`；参数越界 400；未知方案 404；当日无行情 404；行情不可读 503；不静默 clamp
- [ ] 进程内 LRU(128)，key 为 `(parquet_dir, trade_date, preset, params)`；同参数第二次不重算；异常不写缓存
- [ ] 不新增表、不改 `alert_rule` / `rule_state_event`、不代理“加入自选”
- [ ] 测试覆盖：共享过滤、趋势条件边界、排序与 tie-break、100 条截断、错误码、缓存命中/不命中
