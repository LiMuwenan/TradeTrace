# 03: 技术指标与因子计算内核（含横截面预处理得分）

**Spec:** `quant/docs/specs/2026-12-30-quant-backtest-kernel.md`（Implementation Decisions §4 技术指标计算、§5 因子计算与预处理；Testing Decisions 接缝 1）

**What to build:** 提供纯计算的 11 个技术指标函数与 16 个因子的计算、预处理及得分合成内核，供后续目标生成与策略回测使用。计算只消费调用方传入的行情序列/DataFrame，不读 Parquet、不拼 SQL、不做页面。

**Blocked by:** None（can start immediately）

**Status:** ready-for-agent

- [ ] 技术指标纯函数覆盖 11 项（沿用现有指标服务模块纪律：价格字段由调用方传入、MACD 柱 `hist = 2×(DIF−DEA)`、窗口不足暖机期返回 `None` 不填 0）：
  - `ma`（默认 window=20）、`ema`（默认 span=26）复用/对齐现有实现；
  - `macd`（12,26,9）返回 `dif/dea/hist`（暖机 `slow+signal-1` 根 None，沿用现有实现）；
  - `dmi`（n=14）返回 `pdi/mdi/adx`（Wilder 平滑，基于 high/low/close）；
  - `boll`（20,2）返回 `upper/mid/lower`（标准差取总体标准差 `ddof=0`）；
  - `kdj`（9,3,3）返回 `k/d/j`（RSV 分母为 0 时取 50；K、D 初值 50，`K=(2/3)prevK+(1/3)RSV`，`J=3K−2D`）；
  - `rsi`（n=14）Wilder 平滑（avgDown=0 且 avgUp>0 取 100，均 0 取 50）；
  - `volume_ratio`（默认 5）当日原始成交量 ÷ 前 N 日均量（均值不含当日）；
  - `obv` 用 `close` 相对当日 `preclose` 判方向（除权日方向不被跳空扭曲）；
  - `mfi`（14）基于典型价 `(high+low+close)/3` 与成交量（负向资金流 0 取 100，双向均 0 取 50）；
  - `atr`（14）TR 用 `max(high−low, |high−preclose|, |low−preclose|)`（使用当日 `preclose`，不用前一日 close），Wilder 平滑。
- [ ] 因子注册表代码常量包含全部 16 个 `id` 与元数据（中文名、默认窗口参数 schema、`lookback`、默认 `direction`，其中 7 个指标衍生因子默认 `direction=0` 观察方向）：`reversal_20`、`momentum_60`、`volatility_20`、`turnover_mean_20`、`amount_mean_20`、`float_mktcap`、`ep`、`bp`、`sp`、`boll_pct_b`、`boll_bandwidth`、`rsi_14`、`macd_hist_ratio`、`kdj_k`、`ma_pos`、`range_pos_60`。
- [ ] 16 个因子的公式与窗口严格按 spec §5 表：跨日价格序列用输入的复权价序列（`adjClose`），区间高低点的 `adjHigh/adjLow` 用同一复权比例换算保证同口径；20/60 日收益窗口 w；波动率用窗口内有效日收益样本标准差（ddof=1）；流通市值 `close×volume/(turn/100)`（`turn` 为 0/缺失置空）；EP/BP/SP 对估值 ≤0 置空；布林 `%B` 与带宽分母为 0 置空；MACD 柱/close 用原始 close 归一（close>0）。
- [ ] 统一股票池与窗口缺失规则：计算当日须 `tradestatus==1`、非 ST（`isST=0`）且库内 ≥60 根 K 线才产出因子；窗口按交易日序列取前 w 个交易日，窗口内停牌/无效日不计入分母，波动率/换手/成交额要求至少 15 个有效日（收益类按复权价序列有效点数）；**不剔除涨跌停**；所有无效/缺失一律为 `None`/NaN，绝不填 0。
- [ ] 横截面预处理纯函数（每个信号日独立执行）：① 剔除本因子空值；② 样本数 ≥20 时按 1%/99% 分位缩尾（<20 跳过分位缩尾）；③ 从小到大排名，并列取平均名次，计算 `pct = (平均名次 − 1) / max(N−1, 1)`（全同值或单样本时得分统一 0.5）；④ `direction=+1` 得分 `s=pct`，`direction=−1` 得分 `s=1−pct`（得分范围 `[0,1]`）。
- [ ] 提供批量计算入口：给定「按信号日筛选后的横截面/窗口 DataFrame + 策略因子配置列表」，输出各标的各因子原始值与得分及综合得分 `S(code) = Σ(wᵢ·sᵢ)/Σw_eff`（仅对权重 >0 且该标的得分非空的项归一；全空则 `S` 为空；`direction=0` 的因子若未指定 ±1 方向且权重>0 则报错）。
- [ ] 接缝 1 因子测试（纯手算小样本）覆盖全部 16 因子代表值与边界（PE≤0、turn=0、有效日 14 个不足门槛、并列平均名次、全同值 0.5、1%/99% 缩尾截断点与 <20 不截尾、10 送 10 当日动量不受假跳空影响、部分因子缺失按有效权重和归一）；11 项指标测试含与已知公式/常见行情软件口径一致的基准序列（BOLL ddof=0、KDJ 初值 50、MACD 柱 ×2、OBV 用 preclose）。
- [ ] 全部纯函数测试通过，现有指标与规则测试不受影响。
