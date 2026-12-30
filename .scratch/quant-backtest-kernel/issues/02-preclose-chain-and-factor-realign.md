# 02: preclose 收益链与 back_factor 对齐重算工具

**Spec:** `quant/docs/specs/2026-12-30-quant-backtest-kernel.md`（Implementation Decisions §3 `preclose` 收益链与 `back_factor` 对齐重算；Further Notes 真实数据保护；Testing Decisions 接缝 1 链连续性、接缝 3 重算工具）

**What to build:** 提供统一的跨日收益链计算口径（消除 `close × back_factor` 拼接假收益），并交付一个安全可重跑的 Parquet `back_factor` 对齐重算工具：默认只出 dry-run 对账报告，写入前先完整备份，只有显式确认才原子替换文件，使重算后任意行都满足 `close × back_factor == 收益链复权价`。

**Blocked by:** None（can start immediately）

**Status:** ready-for-agent

- [ ] 提供纯计算函数「按收益链计算连续复权序列」：输入按日期升序的单一标的序列（含 `date, close, preclose, tradestatus, back_factor`），有效日定义为 `tradestatus == 1` 且 `close`、`preclose` 非空且 `>0`；有效日乘数 `m_t = close_t/preclose_t`，否则 `m_t=1`；`adjClose` 首日锚点 = 首个有效交易日 `close`（或首日原始 `back_factor` 对应的等价值，选定后在函数 docstring 固定，保证与重算公式自洽）× 原始首日因子基准，后续 `adjClose_t = adjClose_{t−1} × m_t`（无效日平盘延续）；返回含派生 `adjClose` 列的结果。
- [ ] 派生重算函数计算新因子 `back_factor_aligned_t = adjClose_t / close_t`（`close_t` 非空且 >0 时），保证对每一有效价格行严格满足 `close_t × back_factor_aligned_t == adjClose_t`（数值误差 <1e−9）；`close` 为空的异常行沿用前一行有效因子并计入异常计数返回给调用方。
- [ ] 用 10 送 10（`preclose` 减半、`back_factor` 跳变）与现金分红除权样本验证：`adjClose` 当日涨幅等于 `close/preclose − 1`（无假暴跌、无假暴涨）；混入因子在 1.0 与 5.97 两套基准间跳变的换码拼接序列（模拟 `302132`）重算后日收益严格等于 `preclose` 链收益，不再出现 +462% 类假收益；停牌行（`tradestatus != 1`）因子不变。
- [ ] 提供数据重算工具（服务函数 + CLI 入口，支持全部年份或指定年份范围与行情目录路径参数）：
  - 默认 **dry-run**：不写 Parquet、不改原文件字节，只生成对账报告（各年行数、日期范围、改前/改后因子比值极值、重算前 `close×bf` 日收益与 `pctChg` 偏差 >0.5pp 的行数 vs 重算后行数、异常跳变 Top 20 样本）；
  - 显式传入 `--apply` 时才写盘：**写盘前**先在指定备份根目录下按时间戳子目录整年复制所有目标年份 Parquet，逐文件核对备份 SHA-256 与原文件一致（哈希不一致则中止、不写任何原文件）；
  - 写盘采用临时文件 + 原子替换（参照现有存储原子写模式），保持年份文件命名、行数、`date`/`code`/价格量额等非因子列完全不变；写后重读抽查恒等式，任何失败立即报错并保留备份位置信息；
  - 重算工具执行完成后可接收一个回调或参数触发刷新代码映射（接口预留，避免与存储模块循环 import；在后续集成票里接上 01 的刷新函数）。
- [ ] 测试只在 `tmp_path` 临时目录构造合成年度 Parquet（含拼接跳变、停牌、10 送 10 样本）：断言 dry-run 前后文件 SHA-256 不变且不产生替换写入、备份目录文件哈希与原件一致、`--apply` 后行数与非因子列完全不变且恒等式成立、二次重跑幂等（重算结果稳定）。
- [ ] 测试与代码不触碰真实 `G:\` 行情目录；现有存储与指标测试全部通过。
