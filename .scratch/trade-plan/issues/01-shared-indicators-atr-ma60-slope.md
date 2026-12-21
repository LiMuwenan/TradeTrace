# 01: 共享指标预置：ATR(14) 与 MA60 斜率

**What to build:** 后端指标层新增 ATR(14) 与 MA60 斜率两个共享指标，作为离线回测与交易计划求值的唯一实现（后续任何模块不得另写一份）。ATR(14) 用真实波幅的 14 日 Wilder 平滑，MA60 斜率用「今日 MA60 对比 N 日前 MA60」（N 作为参数，默认值由模板参数决定）；两者都只使用当日及之前的数据、不复权口径不混用，按后复权序列计算，停牌与窗口不足按现有信号内核口径返回空值。

规格依据：`quant/docs/specs/2026-12-21-quant-trade-plan.md`（Implementation Decisions → 模块边界与复用、交易计划模板与默认参数、离线回测与校准）。

**Blocked by:** None（can start immediately）

**Status:** done

- [x] ATR(14) 可用：输入后复权 OHLC 序列，输出逐日 ATR；窗口不足返回空值，不抛异常
- [x] ATR(14) 数值有单测锁定：构造已知波幅序列，断言前 13 日不足、第 14 日起取值正确；停牌行不参与窗口
- [x] MA60 斜率可用：给定 N 日回看，返回今日 MA60 相对 N 日前的变化（方向与幅度可判定走平/上行/下行），窗口不足返回空值
- [x] 斜率单测覆盖上行、走平、下行三种走势，以及不足 60+N 根 K 线时的空值
- [x] 无未来函数：只读取当前索引及之前的数据（用只给到当前日的数据与完整序列对比断言一致）
- [x] 与既有均线、量比、突破、回撤、到线等指标口径互不复制；新指标只有一份实现，回测与计划求值都从这里取用
- [x] 全量后端测试保持通过

## 备注（2026-12-21）

- 实现位于 `quant/backend/app/services/indicators.py`，与既有展示指标同层；下游（04 / 06 / 08 / 11）统一从这里 import，不得另写。
- `atr(bars, window=14)`：返回与输入等长的 `list[float | None]`；只用 `adjHigh` / `adjLow` / `adjClose`；停牌与缺价行不计入窗口且对应位置为 `None`；首值取前 14 个 TR 的简单平均，之后 Wilder 平滑；结果保留 4 位小数。
- `ma_slope(bars, window=60, lookback=5, field="adjClose", *, flat_pct=0.0)`：返回与输入等长的 `list[MaSlope | None]`，`MaSlope(change, change_pct, direction)`；`direction` 为 `up` / `flat` / `down`（`MA_SLOPE_UP` 等常量）。均线直接复用 `moving_average`，停牌行不参与窗口，至少需要 `window + lookback` 个有效交易日；`flat_pct` 为「走平」的相对变化阈值，默认 0 只把完全不变判为走平，业务阈值由 04 号票模板参数传入。
- 全量后端测试：547 passed。
