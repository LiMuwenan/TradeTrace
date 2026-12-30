# -*- coding: utf-8 -*-
"""回测分析统计与无成本对照（纯计算，不读库、不触网、不认识因子与策略）。

口径（spec §7 无成本对照、§8 统计指标公式，06 号票）：

- 输入逐日收盘快照 :class:`DailySnapshot`、订单明细 :class:`OrderRecord`、初始本金 ``C0``、
  基准序列与样本切分比例，输出不可变 :class:`BacktestSummary`，含 ``full``（全区间）、
  ``in_sample``（样本内）、``out_of_sample``（样本外）三个分段 :class:`SegmentStats`，
  以及供页面绘图的基准净值序列 ``benchmark_nav``、回撤序列 ``drawdown_series`` 与
  无成本净值序列 ``gross_nav``。
- 分段：``cut = floor(n × splitRatio)``（``splitRatio`` 默认 0.7，合法范围 0.1~0.9，
  越界抛 ``ValueError``；按十进制精确取整），样本内为前 ``cut`` 个交易日，样本外为剩余
  ``n − cut`` 个交易日；每段用自身区间起点重新归一为 1 计算收益、回撤、波动率、夏普与卡玛；
  段内交易日少于 2 天时年化类指标为 ``None``（不抛异常），空段全部指标为 ``None``。
  交易类指标（换手、胜率、盈亏比、持有天数等）只使用 ``executed_date`` 落在该段内的订单。
- 全区间 ``nav_t = E_t / C0``（分母固定初始本金）；样本内以段首日权益 ``E_0`` 为基、
  样本外以 ``E_cut`` 为基，故分段 ``total_return = E_end / E_base − 1``、
  ``cagr = (E_end / E_base) ** (244 / m) − 1``（``m`` 为段内交易日数，``m < 2`` 为 ``None``）。
- 最大回撤 ``max_t (1 − nav_t / max_{u≤t} nav_u)``（非负小数）；取最早达到最大回撤的
  峰/谷日；整段无回撤（单调不降）时回撤为 0，峰谷日均记段首日。
- 年化波动率 = 日收益样本标准差（ddof=1）× ``sqrt(244)``（日收益不足 2 个为 ``None``）；
  夏普 = ``(mean(r) − riskFreeRate / 244) / std(r) × sqrt(244)``（``std == 0`` 为 ``None``）；
  卡玛 = ``CAGR / maxDrawdown``（回撤为 0 或 CAGR 为 ``None`` 时为 ``None``）。
- 组合单边换手：调仓执行日 = 段内出现过订单（任意状态）的 ``executed_date`` 去重日期，
  ST 强制清仓续挂卖单的日期同样算执行日；每日只计 ``filled`` / ``partial`` 且有实际成交的
  订单成交额，拒单不计；``单边成交额 = (当日买入成交额 + 当日卖出成交额) / 2``；
  **当日调仓前总权益** = 该执行日在快照序列中的前一日收盘总权益 ``E_{t−1}``，
  执行日为全区间首日时取初始本金 ``C0``；``年换手率 = Σ(单边成交额 / 调仓前总权益) × 244 / max(m, 1)``，
  平均每次调仓换手率 = 上述比值之和 / 调仓执行次数（无执行日时为 ``None``）。
- 胜率、盈亏比、平均持有天数：按标的把段内买入成交建成 FIFO 批次，卖出成交按 FIFO
  与买入批次配对；**只有买入批次被全部卖完（全部闭合）时才记一个已平仓片段**，卖出只
  部分匹配时减少该批次剩余股数并累计净回款、不单独记片段；买入费用随批次全额计入成本，
  卖出费用按配对股数占比（等价于按成交额比例）从回款扣减；片段收益率 =
  ``(该批次累计卖出净回款 − 买入批次总成本) / 买入批次总成本``；持有天数 = 闭合该批次的
  卖出执行日与对应买入执行日之间的库内交易日序号差（即快照索引差）。胜率 = 盈利片段数
  （利润 > 0）/ 已平仓片段数；盈亏比 = 平均盈利片段收益率 / |平均亏损片段收益率|
  （无盈利或无亏损片段为 ``None``）；平均持有天数 = 已平仓片段持有天数均值；无已平仓片段时
  胜率、盈亏比、平均持有天数均为 ``None``。
  未平仓持仓数 ``open_position_count`` = 段末仍有未配对/未闭合买入批次的标的数量；
  段内卖出的股数超过段内买入批次的部分（对应段前持仓）不参与配对。
- 平均现金占比 = ``mean(cash_t / E_t)``（小数）；``cash_residual_events`` = 段内
  ``status='rejected'`` 且原因为 ``lot_rounding`` 或 ``insufficient_cash`` 的订单数；
  ``low_sample_warning`` = 段内交易日数 ``< 250`` 或调仓执行次数 ``< 10``。
- 基准：``benchmark`` 接受两种输入，分析器不关心其来源（指数收盘点位或等权基准净值均可）：
  1. ``Mapping[日期字符串, 数值 | None]``，值为指数收盘点位（或净值）；快照日缺失时取
     不晚于该日的最近一个有效值前值填充（可用区间前日期作起点缓冲）；
  2. ``Sequence[数值 | None]``，与快照逐日对齐，缺失项用前值填充；
  ``None`` 表示无基准。统一按全区间首日有效值归一为 1（区间首日无有效值则整段基准缺失）。
  基准缺失时 ``benchmark_nav``、各段 ``benchmark_return`` 与 ``excess_return`` 为 ``None``，
  策略自身指标照常完整输出。超额收益 = 段总收益率 − 段基准收益率。
- 无成本对照：:func:`zero_cost_params` 把佣金、最低佣金、过户费、印花税、滑点置 0
  （保留初始资金、成交基准价、成交量参与率上限），:func:`run_gross_backtest` 用同一
  :func:`app.backtest.engine.run_backtest` 执行核心重跑；:func:`run_with_analysis`
  在 ``include_gross`` 开启时一并产出 ``gross``（含 ``full`` / ``in_sample`` /
  ``out_of_sample`` 三段，结构与净结果一致）与 ``gross_nav``，关闭时二者均为 ``None``。

序列化：:func:`summary_to_dict` 是唯一显式 camelCase 映射，输出可直接
``json.dumps(..., allow_nan=False)`` 的字典（Decimal 统一转 float），供 DB
``summary_json`` 与 API 直接使用；字段名映射见该函数。
"""
from __future__ import annotations

import math
from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from decimal import Decimal, InvalidOperation, ROUND_FLOOR
from typing import Any

from app.backtest.engine import (
    REASON_INSUFFICIENT_CASH,
    REASON_LOT_ROUNDING,
    SIDE_BUY,
    SIDE_SELL,
    STATUS_FILLED,
    STATUS_PARTIAL,
    STATUS_REJECTED,
    BacktestResult,
    DailyBar,
    DailySnapshot,
    OrderRecord,
    TradingParams,
    run_backtest,
)

_ZERO = Decimal("0")
_ONE = Decimal("1")
_TWO = Decimal("2")
_TRADING_DAYS_PER_YEAR = Decimal("244")
_SQRT_TRADING_DAYS = _TRADING_DAYS_PER_YEAR.sqrt()
_SPLIT_MIN = Decimal("0.1")
_SPLIT_MAX = Decimal("0.9")
_LOW_SAMPLE_DAYS = 250
_LOW_SAMPLE_REBALANCES = 10
_CASH_RESIDUAL_REASONS = (REASON_LOT_ROUNDING, REASON_INSUFFICIENT_CASH)
_FILLED_STATUSES = (STATUS_FILLED, STATUS_PARTIAL)

# 基准输入：日期 -> 点位/净值 的映射，或与快照逐日对齐的数值序列，或 None
BenchmarkInput = Mapping[str, Any] | Sequence[Any] | None


# ---------------------------------------------------------------------------
# 数值归一
# ---------------------------------------------------------------------------


def _dec(value: Any, *, name: str) -> Decimal:
    """把 int / float / str / Decimal 归一成有限 Decimal；非法值抛 ValueError。"""
    if isinstance(value, bool):
        raise ValueError(f"{name} 不能是布尔值: {value!r}")
    if isinstance(value, Decimal):
        result = value
    else:
        try:
            result = Decimal(str(value))
        except (InvalidOperation, ValueError) as exc:
            raise ValueError(f"{name} 无法解析为数值: {value!r}") from exc
    if not result.is_finite():
        raise ValueError(f"{name} 必须为有限数值: {value!r}")
    return result


def _positive_dec_opt(value: Any) -> Decimal | None:
    """基准点位/净值：None、非数值、非有限或 ≤0 一律视为缺失。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str) and not value.strip():
        return None
    try:
        result = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    if not result.is_finite() or result <= 0:
        return None
    return result


# ---------------------------------------------------------------------------
# 输出结构
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SegmentStats:
    """单个区间的统计指标（全区间 / 样本内 / 样本外 / 无成本对照各段通用）。

    字段为 snake_case；camelCase 序列化映射见 :func:`summary_to_dict`。
    比率为小数（0.23 表示 23%），无法计算时为 ``None``。
    """

    start_date: str | None
    end_date: str | None
    trading_days: int
    total_return: float | None
    cagr: float | None
    benchmark_return: float | None
    excess_return: float | None
    max_drawdown: float | None
    max_drawdown_peak_date: str | None
    max_drawdown_trough_date: str | None
    annualized_volatility: float | None
    sharpe_ratio: float | None
    calmar_ratio: float | None
    annual_turnover: float | None
    avg_turnover_per_rebalance: float | None
    rebalance_executions: int
    filled_orders: int
    partial_orders: int
    rejected_orders: int
    cash_residual_events: int
    win_rate: float | None
    profit_loss_ratio: float | None
    avg_holding_days: float | None
    closed_lot_count: int
    open_position_count: int
    avg_cash_ratio: float | None
    low_sample_warning: bool


@dataclass(frozen=True)
class SegmentSet:
    """一组三段统计（无成本对照 ``gross`` 的结构）。"""

    full: SegmentStats
    in_sample: SegmentStats
    out_of_sample: SegmentStats


@dataclass(frozen=True)
class BacktestSummary:
    """回测统计摘要（不可变）；使用 :func:`summary_to_dict` 转 camelCase JSON 字典。"""

    initial_capital: Decimal
    risk_free_rate: float
    split_ratio: float
    trading_days: int
    full: SegmentStats
    in_sample: SegmentStats
    out_of_sample: SegmentStats
    gross: SegmentSet | None
    benchmark_nav: tuple[float, ...] | None
    drawdown_series: tuple[float, ...]
    gross_nav: tuple[float, ...] | None


_EMPTY_SEGMENT = SegmentStats(
    start_date=None,
    end_date=None,
    trading_days=0,
    total_return=None,
    cagr=None,
    benchmark_return=None,
    excess_return=None,
    max_drawdown=None,
    max_drawdown_peak_date=None,
    max_drawdown_trough_date=None,
    annualized_volatility=None,
    sharpe_ratio=None,
    calmar_ratio=None,
    annual_turnover=None,
    avg_turnover_per_rebalance=None,
    rebalance_executions=0,
    filled_orders=0,
    partial_orders=0,
    rejected_orders=0,
    cash_residual_events=0,
    win_rate=None,
    profit_loss_ratio=None,
    avg_holding_days=None,
    closed_lot_count=0,
    open_position_count=0,
    avg_cash_ratio=None,
    low_sample_warning=True,
)


@dataclass
class _BuyLot:
    """FIFO 买入批次：原始股数、含买入费用的总成本、买入执行日序号与累计卖出净回款。"""

    filled_shares: Decimal
    total_cost: Decimal
    buy_index: int
    remaining: Decimal
    net_proceeds: Decimal = _ZERO


@dataclass(frozen=True)
class _Fragment:
    """一个已平仓片段：FIFO 买入批次被全部卖完后的整段盈亏。"""

    profit: Decimal
    return_rate: Decimal
    holding_days: int


# ---------------------------------------------------------------------------
# 基准归一
# ---------------------------------------------------------------------------


def _normalize_benchmark(benchmark: BenchmarkInput, dates: Sequence[str]) -> list[Decimal] | None:
    """把基准输入归一为按快照日对齐、首日为 1 的净值序列；整段缺失返回 None。"""
    if benchmark is None:
        return None
    raw: list[Decimal] = []
    if isinstance(benchmark, Mapping):
        valid: list[tuple[str, Decimal]] = []
        for key, value in benchmark.items():
            dec = _positive_dec_opt(value)
            if dec is not None:
                valid.append((str(key), dec))
        valid.sort(key=lambda item: item[0])
        cursor = 0
        last: Decimal | None = None
        for day in dates:
            while cursor < len(valid) and valid[cursor][0] <= day:
                last = valid[cursor][1]
                cursor += 1
            if last is None:
                return None  # 区间起点无点位 → 基准整体缺失
            raw.append(last)
    elif isinstance(benchmark, Sequence) and not isinstance(benchmark, (str, bytes, bytearray)):
        values = list(benchmark)
        if len(values) != len(dates):
            raise ValueError(f"基准序列长度必须与交易日快照一致: {len(values)} != {len(dates)}")
        last = None
        for value in values:
            dec = _positive_dec_opt(value)
            if dec is not None:
                last = dec
            if last is None:
                return None  # 区间起点无点位 → 基准整体缺失
            raw.append(last)
    else:
        raise ValueError("基准输入必须是 {日期: 点位} 映射、与交易日等长的数值序列或 None")
    base = raw[0]
    return [value / base for value in raw]


# ---------------------------------------------------------------------------
# 分段统计
# ---------------------------------------------------------------------------


def _drawdown_series(equities: Sequence[Decimal], base: Decimal) -> tuple[float, ...]:
    """全区间逐日回撤序列 ``1 − nav_t / max_{u≤t} nav_u``（非负小数）。"""
    peak: Decimal | None = None
    series: list[float] = []
    for equity in equities:
        nav = equity / base
        if peak is None or nav > peak:
            peak = nav
        series.append(float(_ONE - nav / peak))
    return tuple(series)


def _fragment_metrics(
    seg_orders: Sequence[tuple[int, OrderRecord]],
) -> tuple[list[_Fragment], int]:
    """按 FIFO 配对段内成交，返回 (已平仓片段列表, 未平仓标的数)。"""
    lots_by_code: dict[str, deque[_BuyLot]] = {}
    fragments: list[_Fragment] = []
    for exec_index, order in seg_orders:
        if order.status not in _FILLED_STATUSES:
            continue
        quantity = order.filled_shares
        if quantity <= 0:
            continue
        fees = order.commission + order.stamp_duty + order.transfer_fee
        if order.side == SIDE_BUY:
            lots_by_code.setdefault(order.code, deque()).append(
                _BuyLot(
                    filled_shares=quantity,
                    total_cost=order.gross_amount + fees,
                    buy_index=exec_index,
                    remaining=quantity,
                )
            )
        elif order.side == SIDE_SELL:
            queue = lots_by_code.get(order.code)
            if not queue:
                continue  # 对应段前持仓，不参与段内配对
            remaining = quantity
            net_total = order.gross_amount - fees
            while remaining > 0 and queue:
                lot = queue[0]
                matched = remaining if remaining < lot.remaining else lot.remaining
                # 费用按配对股数占比分摊（单笔卖单同一成交价，等价于按成交额比例分摊）
                lot.net_proceeds += net_total * matched / quantity
                lot.remaining -= matched
                remaining -= matched
                if lot.remaining <= 0:
                    # 只有买入批次被全部卖完（闭合）才记为已平仓片段
                    profit = lot.net_proceeds - lot.total_cost
                    rate = profit / lot.total_cost if lot.total_cost > 0 else _ZERO
                    fragments.append(
                        _Fragment(
                            profit=profit,
                            return_rate=rate,
                            holding_days=exec_index - lot.buy_index,
                        )
                    )
                    queue.popleft()
    open_positions = sum(1 for queue in lots_by_code.values() if queue)
    return fragments, open_positions


def _segment_stats(
    *,
    snapshots: Sequence[DailySnapshot],
    equities: Sequence[Decimal],
    dates: Sequence[str],
    orders_indexed: Sequence[tuple[int, OrderRecord]],
    start: int,
    end: int,
    base_equity: Decimal | None,
    bench_nav: Sequence[Decimal] | None,
    risk_free_rate: Decimal,
    initial_capital: Decimal,
) -> SegmentStats:
    """计算快照切片 ``[start, end)`` 的统计指标。"""
    days = end - start
    if days <= 0 or base_equity is None:
        return _EMPTY_SEGMENT

    seg_snapshots = snapshots[start:end]
    seg_equities = equities[start:end]
    seg_dates = dates[start:end]
    seg_bench = bench_nav[start:end] if bench_nav is not None else None

    nav = [value / base_equity for value in seg_equities]
    total_return_dec = nav[-1] - _ONE

    cagr: float | None = None
    if days >= 2 and nav[-1] > 0:
        cagr = math.pow(float(nav[-1]), 244.0 / days) - 1.0

    # 最大回撤：取最早达到最大回撤的峰/谷；无回撤时峰谷日均记段首日
    peak_value = nav[0]
    peak_date = seg_dates[0]
    max_drawdown = _ZERO
    peak_at_max = seg_dates[0]
    trough_at_max = seg_dates[0]
    for offset in range(1, days):
        value = nav[offset]
        if value > peak_value:
            peak_value = value
            peak_date = seg_dates[offset]
        drawdown = _ONE - value / peak_value
        if drawdown > max_drawdown:
            max_drawdown = drawdown
            peak_at_max = peak_date
            trough_at_max = seg_dates[offset]

    returns = [seg_equities[index] / seg_equities[index - 1] - _ONE for index in range(1, days)]
    annualized_volatility: float | None = None
    sharpe_ratio: float | None = None
    if len(returns) >= 2:
        count = Decimal(len(returns))
        mean_return = sum(returns, _ZERO) / count
        variance = sum(((item - mean_return) ** 2 for item in returns), _ZERO) / (count - _ONE)
        std = variance.sqrt()
        annualized_volatility = float(std * _SQRT_TRADING_DAYS)
        if std > 0:
            daily_risk_free = risk_free_rate / _TRADING_DAYS_PER_YEAR
            sharpe_ratio = float((mean_return - daily_risk_free) * _SQRT_TRADING_DAYS / std)

    calmar_ratio: float | None = None
    if cagr is not None and max_drawdown > 0:
        calmar_ratio = cagr / float(max_drawdown)

    benchmark_return: float | None = None
    excess_return: float | None = None
    if seg_bench is not None:
        benchmark_return_dec = seg_bench[-1] / seg_bench[0] - _ONE
        benchmark_return = float(benchmark_return_dec)
        excess_return = float(total_return_dec - benchmark_return_dec)

    cash_ratios = [
        item.cash / item.total_value for item in seg_snapshots if item.total_value > 0
    ]
    avg_cash_ratio = (
        float(sum(cash_ratios, _ZERO) / Decimal(len(cash_ratios))) if cash_ratios else None
    )

    seg_orders = [(index, order) for index, order in orders_indexed if start <= index < end]
    filled_orders = sum(1 for _, order in seg_orders if order.status == STATUS_FILLED)
    partial_orders = sum(1 for _, order in seg_orders if order.status == STATUS_PARTIAL)
    rejected_orders = sum(1 for _, order in seg_orders if order.status == STATUS_REJECTED)
    cash_residual_events = sum(
        1
        for _, order in seg_orders
        if order.status == STATUS_REJECTED and order.reason in _CASH_RESIDUAL_REASONS
    )

    # 组合单边换手：按执行日归组，只计有实际成交的 filled/partial 订单成交额
    orders_by_day: dict[int, list[OrderRecord]] = {}
    for exec_index, order in seg_orders:
        orders_by_day.setdefault(exec_index, []).append(order)
    turnover_ratios: list[Decimal] = []
    for exec_index in sorted(orders_by_day):
        buy_turnover = _ZERO
        sell_turnover = _ZERO
        for order in orders_by_day[exec_index]:
            if order.status not in _FILLED_STATUSES:
                continue
            if order.filled_shares <= 0 or order.gross_amount <= 0:
                continue
            if order.side == SIDE_BUY:
                buy_turnover += order.gross_amount
            elif order.side == SIDE_SELL:
                sell_turnover += order.gross_amount
        one_side = (buy_turnover + sell_turnover) / _TWO
        pre_rebalance_equity = equities[exec_index - 1] if exec_index > 0 else initial_capital
        if pre_rebalance_equity > 0:
            turnover_ratios.append(one_side / pre_rebalance_equity)
    rebalance_executions = len(orders_by_day)
    turnover_ratio_sum = sum(turnover_ratios, _ZERO)
    annual_turnover = float(
        turnover_ratio_sum * _TRADING_DAYS_PER_YEAR / Decimal(max(days, 1))
    )
    avg_turnover_per_rebalance = (
        float(turnover_ratio_sum / Decimal(rebalance_executions))
        if rebalance_executions > 0
        else None
    )

    fragments, open_position_count = _fragment_metrics(seg_orders)
    closed_lot_count = len(fragments)
    win_rate: float | None = None
    profit_loss_ratio: float | None = None
    avg_holding_days: float | None = None
    if fragments:
        winning = [item.return_rate for item in fragments if item.profit > 0]
        losing = [item.return_rate for item in fragments if item.profit < 0]
        win_rate = len(winning) / closed_lot_count
        avg_holding_days = sum(item.holding_days for item in fragments) / closed_lot_count
        if winning and losing:
            avg_win = sum(winning, _ZERO) / Decimal(len(winning))
            avg_loss = sum(losing, _ZERO) / Decimal(len(losing))
            if avg_loss != 0:
                profit_loss_ratio = float(avg_win / abs(avg_loss))

    return SegmentStats(
        start_date=seg_dates[0],
        end_date=seg_dates[-1],
        trading_days=days,
        total_return=float(total_return_dec),
        cagr=cagr,
        benchmark_return=benchmark_return,
        excess_return=excess_return,
        max_drawdown=float(max_drawdown),
        max_drawdown_peak_date=peak_at_max,
        max_drawdown_trough_date=trough_at_max,
        annualized_volatility=annualized_volatility,
        sharpe_ratio=sharpe_ratio,
        calmar_ratio=calmar_ratio,
        annual_turnover=annual_turnover,
        avg_turnover_per_rebalance=avg_turnover_per_rebalance,
        rebalance_executions=rebalance_executions,
        filled_orders=filled_orders,
        partial_orders=partial_orders,
        rejected_orders=rejected_orders,
        cash_residual_events=cash_residual_events,
        win_rate=win_rate,
        profit_loss_ratio=profit_loss_ratio,
        avg_holding_days=avg_holding_days,
        closed_lot_count=closed_lot_count,
        open_position_count=open_position_count,
        avg_cash_ratio=avg_cash_ratio,
        low_sample_warning=days < _LOW_SAMPLE_DAYS
        or rebalance_executions < _LOW_SAMPLE_REBALANCES,
    )


def _index_orders(
    orders: Sequence[OrderRecord], date_index: Mapping[str, int]
) -> list[tuple[int, OrderRecord]]:
    """给订单标上执行日在快照序列中的序号，按 (执行日序号, 原输入顺序) 稳定排序。

    ``executed_date`` 不在快照日期内的订单不参与交易类统计。
    """
    indexed: list[tuple[int, int, OrderRecord]] = []
    for position, order in enumerate(orders):
        exec_index = date_index.get(order.executed_date)
        if exec_index is None:
            continue
        indexed.append((exec_index, position, order))
    indexed.sort(key=lambda item: (item[0], item[1]))
    return [(exec_index, order) for exec_index, _, order in indexed]


def _compute_segments(
    snapshots: Sequence[DailySnapshot],
    orders: Sequence[OrderRecord],
    dates: Sequence[str],
    *,
    cut: int,
    initial_capital: Decimal,
    risk_free_rate: Decimal,
    bench_nav: Sequence[Decimal] | None,
) -> tuple[SegmentStats, SegmentStats, SegmentStats]:
    """计算 (全区间, 样本内, 样本外) 三段统计。"""
    equities = [item.total_value for item in snapshots]
    date_index = {day: index for index, day in enumerate(dates)}
    orders_indexed = _index_orders(orders, date_index)
    total = len(dates)
    common = dict(
        snapshots=snapshots,
        equities=equities,
        dates=dates,
        orders_indexed=orders_indexed,
        bench_nav=bench_nav,
        risk_free_rate=risk_free_rate,
        initial_capital=initial_capital,
    )
    full = _segment_stats(
        start=0, end=total, base_equity=initial_capital, **common
    )
    in_sample = _segment_stats(
        start=0,
        end=cut,
        base_equity=equities[0] if cut > 0 else None,
        **common,
    )
    out_of_sample = _segment_stats(
        start=cut,
        end=total,
        base_equity=equities[cut] if cut < total else None,
        **common,
    )
    return full, in_sample, out_of_sample


# ---------------------------------------------------------------------------
# 公共入口
# ---------------------------------------------------------------------------


def analyze_backtest(
    snapshots: Sequence[DailySnapshot],
    orders: Sequence[OrderRecord],
    benchmark: BenchmarkInput = None,
    *,
    initial_capital: Any = Decimal("100000"),
    risk_free_rate: Any = 0.0,
    split_ratio: Any = 0.7,
    gross_result: BacktestResult | None = None,
) -> BacktestSummary:
    """纯函数分析入口：逐日快照 + 订单 + 基准 + 初始本金 → 回测统计摘要。

    参数：
        snapshots: 按日期严格升序的逐日收盘快照（引擎输出）。
        orders: 订单明细（引擎输出）；交易类指标按 ``executed_date`` 归入各段。
        benchmark: 基准输入，见模块文档（``{日期: 点位}`` 映射、与快照等长的数值序列或 ``None``）。
        initial_capital: 初始本金 ``C0``（默认 100000），必须大于 0。
        risk_free_rate: 年化无风险利率小数（默认 0，如 0.02 表示 2%）。
        split_ratio: 样本内占比，默认 0.7，合法范围 0.1~0.9，越界抛 ``ValueError``。
        gross_result: 无成本对照回测结果（:func:`run_gross_backtest` 产出）；提供时计算
            ``gross`` 三段统计与 ``gross_nav``，为 ``None`` 时二者均为 ``None``。

    返回：
        :class:`BacktestSummary`（snake_case 字段）；用 :func:`summary_to_dict` 转 camelCase 字典。
    """
    snapshot_list = list(snapshots)
    if not snapshot_list:
        raise ValueError("回测快照序列不能为空")
    dates = [item.date for item in snapshot_list]
    for index in range(1, len(dates)):
        if dates[index] <= dates[index - 1]:
            raise ValueError("回测快照日期必须严格升序且不重复")

    capital = _dec(initial_capital, name="initial_capital")
    if capital <= 0:
        raise ValueError("initial_capital 必须大于 0")
    risk_free = _dec(risk_free_rate, name="risk_free_rate")
    ratio = _dec(split_ratio, name="split_ratio")
    if ratio < _SPLIT_MIN or ratio > _SPLIT_MAX:
        raise ValueError(f"split_ratio 必须在 {_SPLIT_MIN}~{_SPLIT_MAX} 之间: {split_ratio!r}")

    total = len(dates)
    cut = int((Decimal(total) * ratio).to_integral_value(rounding=ROUND_FLOOR))
    cut = max(0, min(total, cut))

    bench_nav = _normalize_benchmark(benchmark, dates)
    full, in_sample, out_of_sample = _compute_segments(
        snapshot_list,
        list(orders),
        dates,
        cut=cut,
        initial_capital=capital,
        risk_free_rate=risk_free,
        bench_nav=bench_nav,
    )
    equities = [item.total_value for item in snapshot_list]
    drawdown_series = _drawdown_series(equities, capital)

    gross: SegmentSet | None = None
    gross_nav: tuple[float, ...] | None = None
    if gross_result is not None:
        gross_snapshots = list(gross_result.snapshots)
        gross_dates = [item.date for item in gross_snapshots]
        if gross_dates != dates:
            raise ValueError("无成本对照回测的交易日序列必须与含成本回测完全一致")
        gross_full, gross_in, gross_out = _compute_segments(
            gross_snapshots,
            list(gross_result.orders),
            dates,
            cut=cut,
            initial_capital=capital,
            risk_free_rate=risk_free,
            bench_nav=bench_nav,
        )
        gross = SegmentSet(full=gross_full, in_sample=gross_in, out_of_sample=gross_out)
        gross_nav = tuple(float(item.total_value / capital) for item in gross_snapshots)

    return BacktestSummary(
        initial_capital=capital,
        risk_free_rate=float(risk_free),
        split_ratio=float(ratio),
        trading_days=total,
        full=full,
        in_sample=in_sample,
        out_of_sample=out_of_sample,
        gross=gross,
        benchmark_nav=None if bench_nav is None else tuple(float(value) for value in bench_nav),
        drawdown_series=drawdown_series,
        gross_nav=gross_nav,
    )


# ---------------------------------------------------------------------------
# 无成本对照
# ---------------------------------------------------------------------------


def zero_cost_params(params: TradingParams | None = None) -> TradingParams:
    """返回零成本交易参数：佣金、最低佣金、过户费、印花税、滑点全为 0。

    保留初始资金、成交基准价（``execution_price``）与成交量参与率上限不变。
    不修改传入的 ``params``。
    """
    base = TradingParams() if params is None else params
    return replace(
        base,
        commission_bp=_ZERO,
        min_commission=_ZERO,
        transfer_fee_bp=_ZERO,
        stamp_duty_sell_bp=_ZERO,
        slippage_bp=_ZERO,
    )


def run_gross_backtest(
    trading_dates: Sequence[str],
    bars: Mapping[str, Mapping[str, DailyBar]],
    targets: Mapping[str, Mapping[str, Any]],
    params: TradingParams | None = None,
) -> BacktestResult:
    """用零成本参数重跑同一回测执行核心 :func:`run_backtest`，用于「无成本对照」。

    初始资金、成交基准价、成交量参与率上限与 ``params`` 相同，仅把费用与滑点置 0。
    """
    return run_backtest(trading_dates, bars, targets, zero_cost_params(params))


def run_with_analysis(
    trading_dates: Sequence[str],
    bars: Mapping[str, Mapping[str, DailyBar]],
    targets: Mapping[str, Mapping[str, Any]],
    *,
    params: TradingParams | None = None,
    benchmark: BenchmarkInput = None,
    risk_free_rate: Any = 0.0,
    split_ratio: Any = 0.7,
    include_gross: bool = False,
) -> tuple[BacktestResult, BacktestSummary]:
    """跑一次含成本回测并按需追加无成本对照，返回 ``(含成本回测结果, 统计摘要)``。

    ``include_gross`` 为 True 时用 :func:`run_gross_backtest` 再跑一遍同一执行核心，
    摘要里带 ``gross`` 与 ``gross_nav``；为 False 时二者均为 ``None``。
    """
    trading_params = TradingParams() if params is None else params
    result = run_backtest(trading_dates, bars, targets, trading_params)
    gross_result = (
        run_gross_backtest(trading_dates, bars, targets, trading_params) if include_gross else None
    )
    summary = analyze_backtest(
        result.snapshots,
        result.orders,
        benchmark,
        initial_capital=trading_params.initial_capital,
        risk_free_rate=risk_free_rate,
        split_ratio=split_ratio,
        gross_result=gross_result,
    )
    return result, summary


# ---------------------------------------------------------------------------
# camelCase 序列化映射
# ---------------------------------------------------------------------------


def _segment_to_dict(segment: SegmentStats) -> dict[str, Any]:
    """分段对象 snake_case → camelCase 显式映射（JSON 基础类型）。"""
    return {
        "startDate": segment.start_date,
        "endDate": segment.end_date,
        "tradingDays": segment.trading_days,
        "totalReturn": segment.total_return,
        "cagr": segment.cagr,
        "benchmarkReturn": segment.benchmark_return,
        "excessReturn": segment.excess_return,
        "maxDrawdown": segment.max_drawdown,
        "maxDrawdownPeakDate": segment.max_drawdown_peak_date,
        "maxDrawdownTroughDate": segment.max_drawdown_trough_date,
        "annualizedVolatility": segment.annualized_volatility,
        "sharpeRatio": segment.sharpe_ratio,
        "calmarRatio": segment.calmar_ratio,
        "annualTurnover": segment.annual_turnover,
        "avgTurnoverPerRebalance": segment.avg_turnover_per_rebalance,
        "rebalanceExecutions": segment.rebalance_executions,
        "filledOrders": segment.filled_orders,
        "partialOrders": segment.partial_orders,
        "rejectedOrders": segment.rejected_orders,
        "cashResidualEvents": segment.cash_residual_events,
        "winRate": segment.win_rate,
        "profitLossRatio": segment.profit_loss_ratio,
        "avgHoldingDays": segment.avg_holding_days,
        "closedLotCount": segment.closed_lot_count,
        "openPositionCount": segment.open_position_count,
        "avgCashRatio": segment.avg_cash_ratio,
        "lowSampleWarning": segment.low_sample_warning,
    }


def summary_to_dict(summary: BacktestSummary) -> dict[str, Any]:
    """把 :class:`BacktestSummary` 显式映射为 camelCase 的可 JSON 序列化字典。

    顶层键：``initialCapital, riskFreeRate, splitRatio, tradingDays, full, inSample,
    outOfSample, gross, benchmarkNav, drawdownSeries, grossNav``。
    ``gross`` 为 ``{full, inSample, outOfSample}`` 或 ``None``；
    ``benchmarkNav`` / ``grossNav`` 为与交易日逐日对齐的净值数组或 ``None``；
    ``drawdownSeries`` 为全区间逐日回撤数组。分段键见 :func:`_segment_to_dict`。
    Decimal 统一转 float，None 原样保留，可直接 ``json.dumps(..., allow_nan=False)``。
    """
    gross: dict[str, Any] | None = None
    if summary.gross is not None:
        gross = {
            "full": _segment_to_dict(summary.gross.full),
            "inSample": _segment_to_dict(summary.gross.in_sample),
            "outOfSample": _segment_to_dict(summary.gross.out_of_sample),
        }
    return {
        "initialCapital": float(summary.initial_capital),
        "riskFreeRate": summary.risk_free_rate,
        "splitRatio": summary.split_ratio,
        "tradingDays": summary.trading_days,
        "full": _segment_to_dict(summary.full),
        "inSample": _segment_to_dict(summary.in_sample),
        "outOfSample": _segment_to_dict(summary.out_of_sample),
        "gross": gross,
        "benchmarkNav": None if summary.benchmark_nav is None else list(summary.benchmark_nav),
        "drawdownSeries": list(summary.drawdown_series),
        "grossNav": None if summary.gross_nav is None else list(summary.gross_nav),
    }
