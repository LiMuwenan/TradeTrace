---
id: 08
title: 选股 API 与持久化
status: done
type: grilling
blocked_by: [03, 05, 06, 07]
---

## Question

选股 API 的形状、参数、错误与缓存/持久化怎么定？

## 前置（07 已关闭）

- 请求时算 + 进程内缓存；不预计算、不建结果表；单方案 P95 ≤1s。
- 缓存键为（交易日 + 方案 + 参数），数据最大日期变化或进程重启即失效；具体实现由本票定。

## Resolution（2026-11-28，用户确认）

### 路由

- `GET /api/v1/screenings`：返回四套方案的元数据（id、中文名、说明、默认参数、参数 schema）。
- `GET /api/v1/screenings/{preset}`：跑**最新交易日**；参数走 query；v1 **不接受 `date`**。
- 方案 id：`trend` / `oversold` / `volume` / `value`；query 参数：`n`、`threshold`、`k`、`pct`。
- “加入自选”仍走现有 `POST /api/v1/watchlist`，筛选 API 不代理写自选。

方案元数据形状：

```json
{
  "items": [
    {
      "id": "trend",
      "label": "趋势突破",
      "description": "收盘创 N 日新高，仍有资金承接",
      "defaults": { "n": 60 },
      "params": [
        { "name": "n", "label": "时间窗", "type": "enum", "options": [20, 60], "default": 60 }
      ]
    }
  ]
}
```

超跌方案的 `params` 为 `n`（enum 20/60，默认 20）与 `threshold`（number，min 10、max 30、step 5、默认 15）；放量为 `k`（enum 2/2.5/3/5，默认 2.5）；低估值为 `pct`（enum 20/30，默认 20）。

### 运行响应

```json
{
  "code": 0,
  "message": "ok",
  "data": {
    "tradeDate": "2026-11-27",
    "preset": { "id": "trend", "label": "趋势突破" },
    "params": { "n": 60 },
    "ranking": { "metric": "breakoutPct", "direction": "asc", "label": "突破幅度" },
    "universeCount": 3996,
    "total": 51,
    "returned": 51,
    "truncated": false,
    "items": [
      {
        "code": "sh.600000",
        "name": "示例名称",
        "close": 12.34,
        "pctChg": 1.23,
        "amount": 123456789.0,
        "turn": 1.23,
        "evidence": "60 日新高 +0.8%，量比 1.3"
      }
    ]
  }
}
```

- `total`：命中总数；`returned`：实际返回条数（≤100）；`truncated = total > returned`。
- `universeCount`：共享硬过滤后的股票数，用于“从 N 只中筛出 M 只”。
- `params`：服务端归一化后实际使用的参数，不是用户原始输入。
- `ranking`：06 定的默认排序，前端据此显示排序说明。
- `close` 为不复权价；`pctChg` / `turn` 为百分数；`amount` 为元；`evidence` 为 06 定的一句字符串。

### 错误

| 场景 | HTTP | message 示例 |
|---|---|---|
| 参数越界/类型错 | 400 | `N 应为 20 或 60` |
| 未知方案 | 404 | `未知筛选方案：xxx` |
| 当日无行情 | 404 | `该交易日没有行情数据` |
| 行情目录不可读 | 503 | `行情数据暂不可读，请稍后重试` |
| 0 命中 | 200 | `items: []`、`total: 0` |
| 未预期异常 | 500 | 统一错误体，不泄露堆栈 |

- **不静默 clamp**：越界就报 400，避免用户以为自己设的值生效了。
- 0 命中是正常结果，不是错误；页面走空态。

### 缓存

- 进程内 LRU，`maxsize=128`，key 为 `(parquet_dir, trade_date, preset, params_tuple)`。
- 缓存的是已序列化的响应 dict，不是 DataFrame；只缓存成功结果，不缓存异常。
- 不设 TTL：交易日进 key，新数据自然换 key；进程重启清空；多 worker 各自一份，可接受。
- 每次请求先取库内最大日期作为 `trade_date`，再查缓存；取最大日期是元数据查询，成本远低于筛选本身。

### 持久化

- **不建表**：不保存自定义方案、不保存选股结果历史。
- 方案定义在代码常量；参数随请求传入；`meta.db` 不新增表。
- “加入自选”复用 `/watchlist`，保持自选唯一写入口。

## 需要决定

- 路由：`GET /api/v1/screenings/{preset}` 还是 `POST /api/v1/screenings/run`？是否需要 `date` 参数？
- 请求参数：方案 id、可调参数、股票池开关；非法参数如何报错。
- 响应结构：沿用 `{code, message, data}`；`data` 里放 `items`、`total`、`tradeDate`、`preset`、`params`、`ranking`。
- 错误：未知方案、参数越界、当日无数据、数据目录不可读；哪些是 400，哪些是 503。
- 缓存/持久化：只缓存计算结果，还是保存“用户自定义方案”？v1 是否需要选股历史？
- 加入自选复用现有 watchlist API，还是选股 API 内提供动作？避免两套写入口。

## 交付

- 接口清单（路径、方法、参数、响应、错误码）+ 持久化结论；可直接进 spec。
- 如果决定新增表，写清表结构与唯一键；如果不落库，写清缓存生命周期。
