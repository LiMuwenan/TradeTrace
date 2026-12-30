# -*- coding: utf-8 -*-
"""术语表元数据（01 号票）：术语正文的唯一事实源。

规则页、筛选页、均线页的说明面板最终都要把「量比」「回撤」这类词链到这里，
所以正文只放在本模块，前端不存第二份文案。

两条纪律：
- **每条都保留「不是…」的反例**。只说「是什么」时，用户会按字面猜（量比当成换手率、
  到线当成偏离百分比），反例比定义更能拦住误读。
- **`anchor` 一旦发布就是外部链接的一部分**：中文术语名可改，锚点不可改。

正文口径以仓库根 `GLOSSARY.md` 与 PRD 第三节为准；硬过滤里的数值直接引用
`screening.py` 的常量，避免说明与判定各写一份数字。
"""
from __future__ import annotations

from app.services.screening import MIN_AMOUNT, MIN_BARS, MIN_CLOSE

# 分组是展示顺序，也是前端分区渲染的依据（后端给顺序，前端不写死组名逻辑）
GROUP_JUDGE = "判定类"
GROUP_MEASURE = "数据口径类"
GROUP_FLOW = "流程类"
GROUPS = (GROUP_JUDGE, GROUP_MEASURE, GROUP_FLOW)

_MIN_AMOUNT_WAN = int(MIN_AMOUNT / 10_000)

# 条目顺序即页面渲染顺序；改动正文时同步检查 `related` 是否仍指向存在的术语
GLOSSARY_ITEMS: tuple[dict, ...] = (
    {
        "term": "规则",
        "anchor": "rule",
        "group": GROUP_JUDGE,
        "definition": "自选范围内按交易日持续求值的条件，由「标的范围 + 指标 + 时间窗 + 阈值」构成。"
        "不是策略，不产出买卖建议，也不是回测单元。",
        "related": ("预警", "边沿触发"),
    },
    {
        "term": "预警",
        "anchor": "alert",
        "group": GROUP_JUDGE,
        "definition": "规则从「不满足」变为「满足」的那一天产生的一条记录，同一标的同一规则只在该时刻产生一次。"
        "不是买卖信号，也不是日报。",
        "related": ("规则", "边沿触发", "静默回放"),
    },
    {
        "term": "边沿触发",
        "anchor": "edge-trigger",
        "group": GROUP_JUDGE,
        "definition": "只在状态跃变的那一刻产生事件，持续满足不重复产生。"
        "不是「满足」这个状态本身，也不是按天重复提醒。",
        "related": ("预警", "规则"),
    },
    {
        "term": "命中",
        "anchor": "hit",
        "group": GROUP_JUDGE,
        "definition": "某只股票在某交易日收盘满足某筛选方案的全部条件，是当日状态。"
        "不是触发——触发专指规则预警的边沿事件，也不是买入信号。",
        "related": ("筛选", "候选列表"),
    },
    {
        "term": "筛选",
        "anchor": "screening",
        "group": GROUP_JUDGE,
        "definition": "对全市场当日横截面做一次性条件过滤，不推送、不保存历史、不产生预警；"
        "产品页也叫「股票筛选」。不是规则，不是预警，也不是策略。",
        "related": ("命中", "硬过滤", "候选列表"),
    },
    {
        "term": "硬过滤",
        "anchor": "hard-filter",
        "group": GROUP_JUDGE,
        "definition": f"所有筛选方案共用的前置门槛：上市满 {MIN_BARS} 个交易日、"
        f"成交额 ≥ {_MIN_AMOUNT_WAN} 万、收盘 ≥ {MIN_CLOSE:g} 元、剔除 ST 与停牌。"
        "不是某个方案独有的条件，也不是排序依据。",
        "related": ("筛选",),
    },
    {
        "term": "均线到线",
        "anchor": "ma-touch",
        "group": GROUP_JUDGE,
        "definition": "当日最高价与最低价覆盖某条均线（盘中触线），方向按开盘价所在侧判定，不设阈值。"
        "不是「偏离达到某个百分比」，也不写「越线」「碰线」。",
        "related": ("筛选", "后复权价"),
    },
    {
        "term": "量比",
        "anchor": "volume-ratio",
        "group": GROUP_MEASURE,
        "definition": "当日成交量 ÷ 前 N 日均成交量，均值不含当日，N 默认 5；放量与缩量都用量比表达。"
        "不是换手率——换手率的分母是流通股本，不是自身历史成交量。",
        "related": ("换手率",),
    },
    {
        "term": "换手率",
        "anchor": "turnover-rate",
        "group": GROUP_MEASURE,
        "definition": "当日成交量 ÷ 流通股本，单位 %，衡量当天换手了多少比例的流通盘。"
        "不是量比——量比的分母是自身历史成交量，不是流通股本。",
        "related": ("量比",),
    },
    {
        "term": "回撤",
        "anchor": "drawdown",
        "group": GROUP_MEASURE,
        "definition": "（前 N 日最高后复权收盘 − 当日后复权收盘）÷ 前 N 日最高后复权收盘 × 100%。"
        "不是从历史最高点回撤，也不是亏损比例。",
        "related": ("后复权价",),
    },
    {
        "term": "E/P",
        "anchor": "earnings-yield",
        "group": GROUP_MEASURE,
        "definition": "每股收益 ÷ 价格，取 1 ÷ peTTM；数值越大表示相对价格越便宜。"
        "不是市盈率（PE 正好是它的倒数），也不是股息率。",
        "related": ("分位",),
    },
    {
        "term": "后复权价",
        "anchor": "back-adjusted-price",
        "group": GROUP_MEASURE,
        "definition": "原始价 × 后复权因子，跨日比较（均线、突破、超跌、均线穿越）一律用它，"
        "避免除权跳空造成假跌破。不是落盘字段，也不是前复权价。",
        "related": ("回撤", "均线到线"),
    },
    {
        "term": "分位",
        "anchor": "quantile",
        "group": GROUP_MEASURE,
        "definition": "把候选按某个指标排序后取前若干比例，如 20% 表示取最靠前的两成。"
        "不是百分位排名，也不是固定条数。",
        "related": ("筛选", "E/P", "百分位"),
    },
    {
        "term": "百分位",
        "anchor": "percentile",
        "group": GROUP_MEASURE,
        "definition": "把一组样本按某指标从小到大排队后当前值所处的位置：0 最小、100 最大，取整，只看当前快照。"
        "不是「分位」（截断线，取前若干比例）、不是历史分位、不是全市场排名。",
        "related": ("分位", "行业 PE 百分位", "E/P"),
    },
    {
        "term": "行业 PE 百分位",
        "anchor": "industry-pe-percentile",
        "group": GROUP_MEASURE,
        "definition": "在一个一级行业的估值样本里按 PE 排队时这只票的位置，0–100 取整；样本不足 20 只不出数。"
        "不是全市场排名、不是历史分位，也不是「取最便宜的两成」。",
        "related": ("百分位", "分位", "亏损股"),
    },
    {
        "term": "亏损股",
        "anchor": "loss-making-stock",
        "group": GROUP_MEASURE,
        "definition": "最近一期 peTTM ≤ 0 的股票：PE 显示「亏损」，PE 百分位留空且不进排名分母；PB 仍参与排名。"
        "不是 ST 股，也不是缺数据。",
        "related": ("百分位", "行业 PE 百分位"),
    },
    {
        "term": "行业等权涨跌",
        "anchor": "industry-equal-weight-move",
        "group": GROUP_MEASURE,
        "definition": "一个行业在给定窗口内的涨跌：先算每只有效样本的区间收益，再取简单平均，不按市值加权。"
        "不是申万行业指数的涨跌幅（本仓库没有接行业指数行情），也不是成交额加权。",
        "related": ("有效样本", "样本不足"),
    },
    {
        "term": "有效样本",
        "anchor": "effective-sample",
        "group": GROUP_MEASURE,
        "definition": "参与某次行业聚合的股票：当日有交易、非 ST、成交额大于 0，且库内至少有 60 根 K 线。"
        "不是全部成分股（ST、停牌、新股被剔除），也不是「上市满 60 个交易日」的同义词。",
        "related": ("行业等权涨跌", "样本不足", "估值样本"),
    },
    {
        "term": "样本不足",
        "anchor": "insufficient-sample",
        "group": GROUP_MEASURE,
        "definition": "一个行业的有效样本少于 5 只：不输出涨跌幅（返回 null），页面显示「样本不足」，行业仍留在列表里。"
        "不是数据缺失（成分股存在，只是太少），也不是空行业（空行业连成分股都没有）。",
        "related": ("有效样本", "行业等权涨跌"),
    },
    {
        "term": "估值样本",
        "anchor": "valuation-sample",
        "group": GROUP_MEASURE,
        "definition": "参与行业内估值百分位排名的股票：当日有交易（tradestatus = 1）且该指标为正；不剔 ST、不限成交额。"
        "不是行业聚合用的「有效样本」——两套分母刻意不同，同一个行业在两个页面会看到不同的样本数。",
        "related": ("有效样本", "行业 PE 百分位"),
    },
    {
        "term": "静默回放",
        "anchor": "silent-replay",
        "group": GROUP_FLOW,
        "definition": "新规则启用时用库内历史数据逐日求值到启用前一日，只写触发态变更记录、不推送。"
        "不是补发历史预警，回放产生的进入不算预警。",
        "related": ("触发态变更记录", "预警"),
    },
    {
        "term": "触发态变更记录",
        "anchor": "state-transition",
        "group": GROUP_FLOW,
        "definition": "某标的某规则在某交易日「进入」或「解除」了触发态的一条记录。"
        "不是预警——只有「进入」且非回放产生的记录才是预警。",
        "related": ("预警", "静默回放"),
    },
    {
        "term": "候选列表",
        "anchor": "candidate-list",
        "group": GROUP_FLOW,
        "definition": "某筛选方案在某个交易日命中的股票集合，只存在于当次结果，不落库、不留历史。"
        "不是自选，不是持仓，也不是历史结果库。",
        "related": ("命中", "筛选"),
    },
    {
        "term": "因子",
        "anchor": "factor",
        "group": GROUP_MEASURE,
        "definition": "某一天全市场每只票一个可横向比较并排序的数值，用于多因子选股打分。"
        "不是技术指标（单只票自身的时序读数），也不是筛选方案（阈值条件集合）。",
        "related": ("技术指标", "因子库", "因子得分"),
    },
    {
        "term": "技术指标",
        "anchor": "technical-indicator",
        "group": GROUP_MEASURE,
        "definition": "在单只股票自身的日线序列上计算的读数，如均线、MACD、KDJ、布林带，用于看这只票的状态与构造条件。"
        "不是因子——未做横截面归一化的指标不能直接跨股票比较打分。",
        "related": ("因子", "量比", "因子库"),
    },
    {
        "term": "因子库",
        "anchor": "factor-library",
        "group": GROUP_MEASURE,
        "definition": "系统内置的因子清单：按统一口径计算的基础因子与指标衍生因子，定义在代码常量里、查询时现算。"
        "不是自定义表达式编辑器，也不是筛选方案列表。",
        "related": ("因子", "技术指标"),
    },
    {
        "term": "因子方向",
        "anchor": "factor-direction",
        "group": GROUP_MEASURE,
        "definition": "因子值与选股优先级的对应：+1 表示值越大越优先，−1 表示值越小越优先；"
        "技术指标类因子的方向由单因子检验的 IC 符号给出观察方向。不是买卖信号，也不代表收益承诺。",
        "related": ("因子", "因子得分", "RankIC"),
    },
    {
        "term": "因子得分",
        "anchor": "factor-score",
        "group": GROUP_MEASURE,
        "definition": "把因子原始值放到当日全市场横截面转成 0~1 的位次，乘方向后用于多因子合成。"
        "不是分位（取前若干比例的截断线），也不是百分位（0–100 整数位次）。",
        "related": ("因子", "分位", "百分位"),
    },
    {
        "term": "RankIC",
        "anchor": "rank-ic",
        "group": GROUP_MEASURE,
        "definition": "某日全市场因子秩与未来 N 个交易日收益秩的相关系数（Spearman），衡量因子横向区分收益的能力，"
        "检验时看其均值与稳定性。不是胜率，也不是回测收益率。",
        "related": ("因子", "因子方向"),
    },
    {
        "term": "策略",
        "anchor": "strategy",
        "group": GROUP_JUDGE,
        "definition": "一份声明式配置（股票池、因子打分权重、过滤条件、持仓数量、调仓规则、持仓权重），"
        "用于选股与定期调仓，可回测。不是筛选方案（阈值条件集合），不是规则（自选边沿预警），不是单票交易计划。",
        "related": ("因子", "过滤条件", "目标持仓"),
    },
    {
        "term": "过滤条件",
        "anchor": "strategy-filter",
        "group": GROUP_JUDGE,
        "definition": "策略里的布尔门槛：对指标或估值字段设阈值（大于、小于、区间），多条之间是「与」，全部满足才进入打分排序。"
        "不是打分因子（决定分值与权重），也不是硬过滤（筛选方案共用的前置门槛）。",
        "related": ("策略", "因子", "硬过滤"),
    },
    {
        "term": "目标持仓",
        "anchor": "target-positions",
        "group": GROUP_FLOW,
        "definition": "策略在某调仓信号日产出的「代码与目标权重」对照表，是策略交给回测或每日求值执行的结果。"
        "不是真实持仓（账户里实际持有的股票），也不是买卖成交记录。",
        "related": ("策略", "策略版本"),
    },
    {
        "term": "策略版本",
        "anchor": "strategy-version",
        "group": GROUP_FLOW,
        "definition": "策略每次「保存为新版本」生成的不可变配置快照（递增版本号 + 完整配置），回测与启用都指向具体版本。"
        "不是草稿（未保存的表单修改），也不是回测记录。",
        "related": ("策略", "目标持仓"),
    },
    {
        "term": "回测",
        "anchor": "backtest",
        "group": GROUP_FLOW,
        "definition": "用历史日线按固定的交易模拟口径（成交时点与价格、费用、滑点、涨跌停、停牌、T+1）模拟某个策略版本的历史表现。"
        "不是未来收益预测，不是实盘交易，也不构成投资建议。",
        "related": ("策略版本", "可成交性", "样本外区间"),
    },
    {
        "term": "可成交性",
        "anchor": "tradability",
        "group": GROUP_MEASURE,
        "definition": "一笔委托在当日能否成交及能成交多少的约束：停牌不可成交、开盘涨跌停不可反向成交、T+1 当日买入不可卖、成交量参与率上限。"
        "不是选股过滤条件，也不保证发出委托就一定成交。",
        "related": ("回测", "过滤条件"),
    },
    {
        "term": "样本外区间",
        "anchor": "out-of-sample-period",
        "group": GROUP_MEASURE,
        "definition": "按时间顺序把回测区间切开、不参与调参观察的那段（默认后 30%），与样本内区间并列展示以检验策略是否过拟合。"
        "不是随机抽样的切分，也不是未来实盘表现。",
        "related": ("回测", "策略版本"),
    },
    {
        "term": "交易模拟口径",
        "anchor": "trade-simulation-policy",
        "group": GROUP_MEASURE,
        "definition": "回测里模拟成交的一组规则与参数（成交时点与价格、费用、滑点、涨跌停、停牌、T+1、参与率上限），与策略选股配置分离、随回测保存快照。"
        "不是策略配置的一部分，也不是实盘券商的真实成交结果。",
        "related": ("回测", "可成交性", "策略"),
    },
    {
        "term": "复权收益链",
        "anchor": "preclose-return-chain",
        "group": GROUP_MEASURE,
        "definition": "按每个交易日收盘价 ÷ 除权参考昨收价（preclose）− 1 逐日连乘得到的复权序列，停牌日不变，不受换码段复权因子拼接误差影响。"
        "不是直接拿原始价乘复权因子列相乘，也不是前复权序列。",
        "related": ("回测", "可成交性", "因子"),
    },
    {
        "term": "换码合并",
        "anchor": "code-alias-merge",
        "group": GROUP_FLOW,
        "definition": "同一家公司因历史换码或吸收合并出现多个代码平行行情时，归入同一簇并映射到一个当前主代码，历史行情合并成一条连续序列。"
        "不是新上市了另一只股票，也不是不同公司之间的合并。",
        "related": ("回测", "策略"),
    },
)


def list_items() -> dict:
    """按分组顺序返回条目；每次返回新对象，调用方改不到模块常量。"""
    return {
        "items": [
            {
                "term": item["term"],
                "definition": item["definition"],
                "related": list(item["related"]),
                "anchor": item["anchor"],
                "group": item["group"],
            }
            for item in GLOSSARY_ITEMS
        ],
        "groups": list(GROUPS),
    }
