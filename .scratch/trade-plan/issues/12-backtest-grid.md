# 12: 网格离线回测与破网变体对比

**What to build:** 在既有离线回测基础上补齐网格计划的单标的资金模拟：不做事件研究，直接按网格模板规则（上下沿、ATR 格距、格数、计划资金等分与 100 股整手、空仓起步、逐格配对卖、满格只卖、触上沿清空）在同一份日线数据上模拟资金曲线，并把三种破网变体（停止加仓 / 停止加仓再跌 X% 清仓 / 破下沿清仓）同口径对比，输出对比表并选出推荐默认。

规格依据：`quant/docs/specs/2026-12-21-quant-trade-plan.md`（离线回测与校准 → 网格；User Stories 56）与 `.scratch/trade-plan/01-backtest-baseline.md`、`03-grid-scope-and-metrics.md`、`09-grid-levels-and-capital.md`。

**Blocked by:** 08（网格计划：档位、资金与建档预览）、11（波段离线回测与报告）

**Status:** done

- [x] 网格模拟入口复用 11 的最高层离线服务入口与成交 / 费用 / 滑点 / 后复权判定 / 复权撮合 / 基准口径，不另写第二套费用与成交逻辑
- [x] 单标的资金模拟按网格规则推进：建仓日按近 60 日高低定上下沿、ATR(14) 定格距、格数限 4–12；计划资金等分、每档股数向下取整到 100 股（模拟按与计划一致的整手口径）；空仓起步、首次触档买入；配对卖出后档位回待买；满格只留卖出；上沿触及清空；不模拟盘中
- [x] 破网三变体同口径对比：破下沿只停止加仓 / 停止加仓并在再跌 X% 清仓 / 破下沿清仓止损；每种变体输出收益、最大回撤、胜率、交易次数、资金占用等可比较指标，并给出推荐默认变体与理由
- [x] 输出网格参数扫描结果（格距系数 k、ATR% 下限等由回测校准的阈值）与报告章节；报告头部沿用 11 的口径字段，文件名带日期且不覆盖旧报告
- [x] 测试：用可手算的小 fixture 行情覆盖至少三段场景——区间内往返（买入→卖出→再买）、单边下跌触发三种破网变体各自行为、向上突破上沿清空并结束；断言资金曲线与关键指标、对比表与推荐结论
- [x] 全量后端测试保持通过

## 备注（2026-12-21）

- 实现：新增 `quant/backend/app/services/backtest_grid.py`（网格单标的资金模拟、三种破网变体同口径对比与推荐、网格参数扫描）、`quant/backend/app/backtest_grid.py`（CLI `python -m app.backtest_grid`）；`backtest_report.py` 新增 `render_grid_report`；`backtest.py` 导出 `run_grid_backtest`；`quant/docs/backtest/README.md` 补充网格口径、默认值矩阵与报告索引。
- 复用 11 的费用/滑点常量、涨跌停与停牌判定、复权撮合、组合指标、等权基准与报告写入（不覆盖旧报告）；复用 09 的 `grid.py` 破网变体常量与参数命名（`stop_add` / `stop_and_clear` / `clear_on_break`，默认 `breakoutDropPct=5.0`）。
- 测试：新增 `quant/backend/tests/test_backtest_grid.py`；`test_backtest_grid.py tests/test_backtest_swing.py` 18 passed；全量后端测试 `734 passed`。
- 未做：未跑真实全市场/真实标的定稿回测（本机行情止于 2026-12-01）；补数后运行 CLI 生成带日期报告，推荐默认变体回写归 13 号票。
