# -*- coding: utf-8 -*-
"""06 号票：回测分析统计与无成本对照（接缝 2 统计部分，全部合成内存数据手算期望）。

不读数据库、不读 Parquet 行情文件、不触网；期望值由 spec §8 公式独立手算。
"""
from __future__ import annotations

import json
import math
import statistics
from datetime import date, timedelta
from decimal import Decimal

import pytest

from app.backtest.analytics import (
    BacktestSummary,
    analyze_backtest,
    run_gross_backtest,
    run_with_analysis,
    summary_to_dict,
    zero_cost_params,
)
from app.backtest.engine import (
    BacktestResult,
    DailyBar,
    DailySnapshot,
    OrderRecord,
    TradingParams,
    run_backtest,
)

SH = "sh.600000"
SZ = "sz.000001"
SH2 = "sh.600001"
SZ2 = "sz.000002"
SZ3 = "sz.000003"


# ---------------------------------------------------------------------------
# 构造器
# ---------------------------------------------------------------------------


def make_dates(n: int, start: str = "2026-01-05") -> list[str]:
    """生成 n 个严格递增的日期字符串（自然日连续，仅用于序号与持有天数）。"""
    day = date.fromisoformat(start)
    return [(day + timedelta(days=index)).isoformat() for index in range(n)]


def snap(
    day: str,
    total,
    cash=None,
) -> DailySnapshot:
    """构造一日收盘快照；cash 缺省等于总权益（空仓）。"""
    total_value = Decimal(str(total))
    cash_value = total_value if cash is None else Decimal(str(cash))
    return DailySnapshot(
        date=day,
        total_value=total_value,
        cash=cash_value,
        market_value=total_value - cash_value,
        position_count=0,
        positions=(),
    )


def make_order(
    executed_date: str,
    code: str,
    side: str,
    *,
    filled=0,
    price=None,
    gross=None,
    commission=0,
    stamp_duty=0,
    transfer_fee=0,
    status: str = "filled",
    reason: str | None = None,
    requested=None,
    created_date: str | None = None,
    target_weight=0,
    force_sell: bool = False,
) -> OrderRecord:
    """构造一笔订单；gross 缺省按 price × filled 四舍五入到分。"""
    filled_dec = Decimal(str(filled))
    price_dec = None if price is None else Decimal(str(price))
    if gross is not None:
        gross_dec = Decimal(str(gross))
    elif price_dec is not None and filled_dec > 0:
        gross_dec = (price_dec * filled_dec).quantize(Decimal("0.01"))
    else:
        gross_dec = Decimal("0")
    return OrderRecord(
        created_date=created_date or executed_date,
        executed_date=executed_date,
        code=code,
        side=side,
        requested_shares=filled_dec if requested is None else Decimal(str(requested)),
        filled_shares=filled_dec,
        price=price_dec,
        gross_amount=gross_dec,
        commission=Decimal(str(commission)),
        stamp_duty=Decimal(str(stamp_duty)),
        transfer_fee=Decimal(str(transfer_fee)),
        status=status,
        reason=reason,
        target_weight=Decimal(str(target_weight)),
        force_sell=force_sell,
    )


# 六个交易日的已知权益路径：C0=100000，最大回撤发生在第 4 天(105000) → 第 5 天(101000)
PATH_DATES = make_dates(6)
PATH_VALUES = ["100000", "102000", "99000", "105000", "101000", "108000"]
PATH_CASHES = ["100000", "40000", "40000", "50000", "50000", "30000"]


def path_snapshots() -> list[DailySnapshot]:
    return [snap(day, value, cash) for day, value, cash in zip(PATH_DATES, PATH_VALUES, PATH_CASHES)]


# ---------------------------------------------------------------------------
# 全区间指标公式（spec §8 手算）
# ---------------------------------------------------------------------------


def test_full_interval_metrics_match_hand_calculation():
    summary = analyze_backtest(path_snapshots(), [], initial_capital=Decimal("100000"))

    full = summary.full
    assert full.start_date == PATH_DATES[0]
    assert full.end_date == PATH_DATES[-1]
    assert full.trading_days == 6
    assert full.total_return == pytest.approx(1.08 - 1, rel=1e-12)
    assert full.cagr == pytest.approx(1.08 ** (244 / 6) - 1, rel=1e-12)
    # 最大回撤：1 - 1.01/1.05；峰值日第 4 天（105000），谷底日第 5 天（101000）
    assert full.max_drawdown == pytest.approx(1 - 1.01 / 1.05, rel=1e-12)
    assert full.max_drawdown_peak_date == PATH_DATES[3]
    assert full.max_drawdown_trough_date == PATH_DATES[4]
    assert list(summary.drawdown_series) == pytest.approx(
        [0.0, 0.0, 1 - 0.99 / 1.02, 0.0, 1 - 1.01 / 1.05, 0.0], abs=1e-12
    )

    nav = [float(Decimal(value) / Decimal("100000")) for value in PATH_VALUES]
    returns = [nav[i] / nav[i - 1] - 1 for i in range(1, len(nav))]
    mean = statistics.mean(returns)
    std = statistics.stdev(returns)
    assert full.annualized_volatility == pytest.approx(std * math.sqrt(244), rel=1e-9)
    assert full.sharpe_ratio == pytest.approx(mean / std * math.sqrt(244), rel=1e-9)
    assert full.calmar_ratio == pytest.approx(full.cagr / full.max_drawdown, rel=1e-9)

    expected_cash_ratio = sum(
        float(Decimal(cash) / Decimal(value)) for cash, value in zip(PATH_CASHES, PATH_VALUES)
    ) / 6
    assert full.avg_cash_ratio == pytest.approx(expected_cash_ratio, rel=1e-12)

    assert full.annual_turnover == 0.0
    assert full.avg_turnover_per_rebalance is None
    assert full.rebalance_executions == 0
    assert full.filled_orders == 0
    assert full.partial_orders == 0
    assert full.rejected_orders == 0
    assert full.cash_residual_events == 0
    assert full.win_rate is None
    assert full.profit_loss_ratio is None
    assert full.avg_holding_days is None
    assert full.closed_lot_count == 0
    assert full.open_position_count == 0
    assert full.benchmark_return is None
    assert full.excess_return is None
    assert full.low_sample_warning is True

    assert summary.trading_days == 6
    assert summary.risk_free_rate == 0.0
    assert summary.split_ratio == 0.7
    assert summary.benchmark_nav is None
    assert summary.gross is None
    assert summary.gross_nav is None


def test_sharpe_subtracts_annual_risk_free_rate_over_244():
    snapshots = path_snapshots()
    with_rf = analyze_backtest(snapshots, [], risk_free_rate=0.02)
    baseline = analyze_backtest(snapshots, [])

    nav = [float(Decimal(value) / Decimal("100000")) for value in PATH_VALUES]
    returns = [nav[i] / nav[i - 1] - 1 for i in range(1, len(nav))]
    expected = (statistics.mean(returns) - 0.02 / 244) / statistics.stdev(returns) * math.sqrt(244)
    assert with_rf.full.sharpe_ratio == pytest.approx(expected, rel=1e-9)
    # 无风险利率为正时夏普必须低于 0 利率口径
    assert with_rf.full.sharpe_ratio < baseline.full.sharpe_ratio
    # 无风险利率不影响其它指标
    assert with_rf.full.total_return == baseline.full.total_return
    assert with_rf.full.cagr == baseline.full.cagr
    assert with_rf.full.annualized_volatility == baseline.full.annualized_volatility
    assert with_rf.risk_free_rate == 0.02
    assert baseline.risk_free_rate == 0.0


def test_flat_and_monotonic_paths_have_zero_drawdown_and_guarded_ratios():
    dates = make_dates(5)
    flat = [snap(day, "100000", "100000") for day in dates]
    flat_summary = analyze_backtest(flat, [])
    full = flat_summary.full
    assert full.total_return == 0.0
    assert full.cagr == pytest.approx(0.0, abs=1e-12)
    assert full.max_drawdown == 0.0
    assert (full.max_drawdown_peak_date, full.max_drawdown_trough_date) == (dates[0], dates[0])
    assert full.annualized_volatility == 0.0
    assert full.sharpe_ratio is None  # 标准差为 0 → None
    assert full.calmar_ratio is None  # 回撤为 0 → None
    assert full.avg_cash_ratio == pytest.approx(1.0)
    assert list(flat_summary.drawdown_series) == [0.0] * 5

    rising = [snap(day, value) for day, value in zip(dates, ["100000", "101000", "102000", "103000", "104000"])]
    up = analyze_backtest(rising, [])
    assert up.full.max_drawdown == 0.0
    assert (up.full.max_drawdown_peak_date, up.full.max_drawdown_trough_date) == (dates[0], dates[0])
    assert up.full.calmar_ratio is None
    assert up.full.total_return == pytest.approx(0.04)
    assert list(up.drawdown_series) == pytest.approx([0.0, 0.0, 0.0, 0.0, 0.0])


# ---------------------------------------------------------------------------
# 分段切分与重新归一
# ---------------------------------------------------------------------------


def test_default_split_70_30_renormalizes_each_segment_at_its_own_start():
    # 10 天 × 0.7 = 7：按十进制精确取整（不能被浮点 6.999… 带偏成 6）
    dates = make_dates(10)
    values = [str(100000 + index * 1000) for index in range(9)] + ["110000"]
    snapshots = [snap(day, value) for day, value in zip(dates, values)]
    summary = analyze_backtest(snapshots, [])

    assert summary.split_ratio == 0.7
    assert summary.full.trading_days == 10
    assert summary.in_sample.trading_days == 7
    assert summary.out_of_sample.trading_days == 3
    assert (summary.in_sample.start_date, summary.in_sample.end_date) == (dates[0], dates[6])
    assert (summary.out_of_sample.start_date, summary.out_of_sample.end_date) == (dates[7], dates[9])

    assert summary.full.total_return == pytest.approx(110000 / 100000 - 1)
    assert summary.in_sample.total_return == pytest.approx(106000 / 100000 - 1)
    # 样本外按段首日权益 107000 重新归一，而不是与全区间起点比较
    assert summary.out_of_sample.total_return == pytest.approx(110000 / 107000 - 1)

    # 各段按自身交易日数年化
    assert summary.in_sample.cagr == pytest.approx((106 / 100) ** (244 / 7) - 1)
    assert summary.out_of_sample.cagr == pytest.approx((110 / 107) ** (244 / 3) - 1)

    # 各段用各自的日收益子序列计算波动率
    in_nav = [float(Decimal(value) / Decimal("100000")) for value in values[:7]]
    in_returns = [in_nav[i] / in_nav[i - 1] - 1 for i in range(1, 7)]
    assert summary.in_sample.annualized_volatility == pytest.approx(
        statistics.stdev(in_returns) * math.sqrt(244), rel=1e-9
    )
    out_nav = [float(Decimal(value) / Decimal("107000")) for value in values[7:]]
    out_returns = [out_nav[i] / out_nav[i - 1] - 1 for i in range(1, 3)]
    assert summary.out_of_sample.annualized_volatility == pytest.approx(
        statistics.stdev(out_returns) * math.sqrt(244), rel=1e-9
    )
    assert summary.out_of_sample.max_drawdown == 0.0


def test_custom_half_split_and_full_uses_initial_capital_while_segments_rebase():
    dates = make_dates(4)
    values = ["90000", "99000", "108000", "118800"]
    snapshots = [snap(day, value) for day, value in zip(dates, values)]
    summary = analyze_backtest(snapshots, [], initial_capital=Decimal("100000"), split_ratio=0.5)

    assert summary.in_sample.trading_days == 2
    assert summary.out_of_sample.trading_days == 2
    # 全区间分母固定初始本金 C0；样本内按段首 E0 归一、样本外按 E_cut 归一
    assert summary.full.total_return == pytest.approx(118800 / 100000 - 1)
    assert summary.in_sample.total_return == pytest.approx(99000 / 90000 - 1)
    assert summary.out_of_sample.total_return == pytest.approx(118800 / 108000 - 1)
    assert summary.full.cagr == pytest.approx((118800 / 100000) ** (244 / 4) - 1)
    assert summary.in_sample.cagr == pytest.approx((99000 / 90000) ** (244 / 2) - 1)
    assert summary.out_of_sample.cagr == pytest.approx((118800 / 108000) ** (244 / 2) - 1)
    # 两段各自都是单调上涨（按段首归一后无回撤）
    assert summary.in_sample.max_drawdown == 0.0
    assert summary.out_of_sample.max_drawdown == 0.0


def test_out_of_sample_drawdown_is_measured_after_rebasing_at_cut_day():
    dates = make_dates(4)
    # 全区间最高点在样本内第 2 天 120000；样本外先跌到 90000 再回到 95000
    values = ["100000", "120000", "90000", "95000"]
    snapshots = [snap(day, value) for day, value in zip(dates, values)]
    summary = analyze_backtest(snapshots, [], split_ratio=0.5)

    assert summary.full.max_drawdown == pytest.approx(1 - 90000 / 120000)
    assert summary.full.max_drawdown_peak_date == dates[1]
    assert summary.full.max_drawdown_trough_date == dates[2]
    # 样本外从 90000 重新归一：90000 → 95000 是上涨，回撤应为 0（而不是延续全区间峰值的 25%）
    assert summary.out_of_sample.max_drawdown == 0.0
    assert summary.out_of_sample.total_return == pytest.approx(95000 / 90000 - 1)


def test_short_segments_return_none_for_annualized_metrics_without_raising():
    dates = make_dates(6)
    values = ["100000", "99000", "101000", "100000", "102000", "104000"]
    snapshots = [snap(day, value) for day, value in zip(dates, values)]
    # split 0.3 → cut = floor(1.8) = 1：样本内 1 天、样本外 5 天
    summary = analyze_backtest(snapshots, [], split_ratio=0.3)

    assert summary.in_sample.trading_days == 1
    assert summary.in_sample.total_return == 0.0
    assert summary.in_sample.cagr is None
    assert summary.in_sample.annualized_volatility is None
    assert summary.in_sample.sharpe_ratio is None
    assert summary.in_sample.max_drawdown == 0.0
    assert summary.in_sample.calmar_ratio is None
    assert summary.in_sample.low_sample_warning is True
    assert summary.out_of_sample.trading_days == 5
    assert summary.out_of_sample.cagr is not None

    # 2 天：CAGR 有值（n≥2），但只有 1 个日收益 → 波动率/夏普为 None
    two = [snap(day, value) for day, value in zip(dates[:2], ["100000", "95000"])]
    result = analyze_backtest(two, [], split_ratio=0.5)
    assert result.full.cagr == pytest.approx(0.95 ** (244 / 2) - 1)
    assert result.full.annualized_volatility is None
    assert result.full.sharpe_ratio is None
    assert result.full.max_drawdown == pytest.approx(0.05)
    assert result.full.calmar_ratio == pytest.approx(result.full.cagr / 0.05)


def test_split_ratio_out_of_range_raises_and_boundaries_are_accepted():
    snapshots = [snap(day, "100000") for day in make_dates(3)]
    for bad in (0.0, 0.05, 0.0999, 0.9001, 0.95, 1.0, -0.5, "abc"):
        with pytest.raises(ValueError):
            analyze_backtest(snapshots, [], split_ratio=bad)

    analyze_backtest(snapshots, [], split_ratio=0.1)
    analyze_backtest(snapshots, [], split_ratio=0.9)
    # 3 天 × 0.1 → cut=0：样本内为空段，不应抛异常，指标为 None
    empty = analyze_backtest(snapshots, [], split_ratio=0.1)
    assert empty.in_sample.trading_days == 0
    assert empty.in_sample.total_return is None
    assert empty.in_sample.start_date is None
    assert empty.in_sample.end_date is None
    assert empty.in_sample.low_sample_warning is True
    assert empty.out_of_sample.trading_days == 3
    assert empty.out_of_sample.total_return == 0.0


def test_invalid_inputs_raise_value_error():
    with pytest.raises(ValueError):
        analyze_backtest([], [])
    with pytest.raises(ValueError):
        analyze_backtest([snap("2026-01-02", "100000"), snap("2026-01-01", "100000")], [])
    with pytest.raises(ValueError):
        analyze_backtest([snap("2026-01-01", "100000")], [], initial_capital=0)
    with pytest.raises(ValueError):
        analyze_backtest([snap("2026-01-01", "100000")], [], risk_free_rate="abc")


# ---------------------------------------------------------------------------
# 换手率、订单计数与拒单原因
# ---------------------------------------------------------------------------


def test_turnover_and_order_counts_with_rejections_and_partial_fills():
    dates = make_dates(8)
    values = ["100000", "100000", "105000", "104000", "106000", "107000", "108000", "109000"]
    snapshots = [snap(day, value, "50000") for day, value in zip(dates, values)]
    orders = [
        # 第 1 天（idx=1）：调仓前权益 = E0 = 100000；单边成交额 = (20000 + 12000) / 2 = 16000
        make_order(dates[1], SH, "sell", filled=600, price=20, gross="12000", commission=1),
        make_order(dates[1], SZ, "buy", filled=2000, price=10, gross="20000", commission=2),
        make_order(dates[1], SH2, "buy", status="rejected", reason="limit_up", requested=100),
        # 第 3 天（idx=3）：调仓前权益 = E2 = 105000；单边成交额 = 8000 / 2 = 4000
        make_order(dates[3], SH, "buy", filled=800, price=10, gross="8000", commission=1),
        make_order(dates[3], SH2, "buy", status="rejected", reason="lot_rounding", requested=100),
        # 第 5 天（idx=5）：只有拒单，仍算一个执行日，但单边成交额为 0
        make_order(dates[5], SZ2, "buy", status="rejected", reason="insufficient_cash", requested=100),
        # 第 6 天（idx=6）：部分成交计入成交额；调仓前权益 = E5 = 107000；单边成交额 = 600
        make_order(
            dates[6], SZ, "sell", filled=100, price=12, gross="1200",
            status="partial", reason="capacity_limit", requested=200,
        ),
        # 不在快照日期内的订单被忽略
        make_order("2025-12-31", SZ, "buy", filled=100, price=10, commission=1),
    ]

    summary = analyze_backtest(snapshots, orders, split_ratio=0.5)
    full = summary.full
    ratio_1 = Decimal("16000") / Decimal("100000")
    ratio_3 = Decimal("4000") / Decimal("105000")
    ratio_6 = Decimal("600") / Decimal("107000")
    expected_sum = ratio_1 + ratio_3 + ratio_6

    # 执行日 = {idx1, idx3, idx5, idx6}，idx5 只有拒单也计入执行日（成交额为 0）
    assert full.rebalance_executions == 4
    assert full.annual_turnover == pytest.approx(float(expected_sum * 244 / 8), rel=1e-12)
    assert full.avg_turnover_per_rebalance == pytest.approx(float(expected_sum / 4), rel=1e-12)

    assert full.filled_orders == 3
    assert full.partial_orders == 1
    assert full.rejected_orders == 3
    # 只统计 lot_rounding + insufficient_cash 的拒单；limit_up 不算
    assert full.cash_residual_events == 2

    # 样本内 idx0..3（cut=4）：执行日 idx1、idx3，年化用段内 4 个交易日
    inner = summary.in_sample
    assert inner.rebalance_executions == 2
    inner_sum = ratio_1 + ratio_3
    assert inner.annual_turnover == pytest.approx(float(inner_sum * 244 / 4), rel=1e-12)
    assert inner.avg_turnover_per_rebalance == pytest.approx(float(inner_sum / 2), rel=1e-12)
    assert inner.cash_residual_events == 1
    assert (inner.filled_orders, inner.partial_orders, inner.rejected_orders) == (3, 0, 2)
    assert inner.benchmark_return is None

    # 样本外 idx4..7：执行日 idx5、idx6，调仓前权益仍取全局前一日收盘 E5=107000
    outer = summary.out_of_sample
    assert outer.rebalance_executions == 2
    assert outer.annual_turnover == pytest.approx(float(ratio_6 * 244 / 4), rel=1e-12)
    assert outer.avg_turnover_per_rebalance == pytest.approx(float(ratio_6 / 2), rel=1e-12)
    assert outer.cash_residual_events == 1
    assert (outer.filled_orders, outer.partial_orders, outer.rejected_orders) == (0, 1, 1)


def test_first_day_rebalance_uses_initial_capital_as_pre_rebalance_equity():
    dates = make_dates(3)
    # 首日收盘 E0=99000 与 C0=100000 不同：首日执行日调仓前权益按 C0 计
    snapshots = [snap(day, value) for day, value in zip(dates, ["99000", "100000", "101000"])]
    orders = [make_order(dates[0], SH, "buy", filled=1000, price=10, gross="10000")]
    summary = analyze_backtest(snapshots, orders, initial_capital=Decimal("100000"), split_ratio=0.5)
    assert summary.full.rebalance_executions == 1
    # 单边 = 10000/2 = 5000；÷ C0=100000 = 0.05；× 244/3
    assert summary.full.annual_turnover == pytest.approx(0.05 * 244 / 3, rel=1e-12)
    assert summary.full.avg_turnover_per_rebalance == pytest.approx(0.05, rel=1e-12)
    # 样本外首日 idx1 的前一日权益取 E0=99000
    orders2 = [make_order(dates[1], SH, "buy", filled=1000, price=10, gross="10000")]
    summary2 = analyze_backtest(snapshots, orders2, split_ratio=0.5)
    assert summary2.out_of_sample.rebalance_executions == 1
    assert summary2.out_of_sample.avg_turnover_per_rebalance == pytest.approx(5000 / 99000, rel=1e-12)


# ---------------------------------------------------------------------------
# FIFO 已平仓片段：胜率 / 盈亏比 / 平均持有天数 / 未平仓数
# ---------------------------------------------------------------------------


def test_fifo_closed_lots_partial_closes_fees_and_open_positions():
    dates = make_dates(10)
    snapshots = [snap(day, "100000", "50000") for day in dates]
    orders = [
        # 批次 1：A 1000 股 @10，费用 5 → 总成本 10005
        make_order(dates[1], SH, "buy", filled=1000, price=10, commission=5),
        # 批次 2：A 500 股 @12，费用 3 → 总成本 6003
        make_order(dates[2], SH, "buy", filled=500, price=12, commission=3),
        # 批次 3：B 200 股 @20，费用 2 → 总成本 4002
        make_order(dates[3], SZ, "buy", filled=200, price=20, commission=2),
        # 卖出 A 600 股 @11：成交额 6600，费用 3.30 + 3.30 = 6.60；只部分平掉批次 1
        make_order(dates[4], SH, "sell", filled=600, price=11, commission="3.30", stamp_duty="3.30"),
        # 跌停拒卖的卖单不影响配对
        make_order(dates[5], SH, "sell", status="rejected", reason="limit_down", requested=100),
        # 卖出 A 900 股 @13：成交额 11700，费用 5.85 + 5.85 = 11.70；先平完批次 1 余下 400，再平完批次 2
        make_order(dates[6], SH, "sell", filled=900, price=13, commission="5.85", stamp_duty="5.85"),
        # 批次 4：C 300 股 @5，费用 1 → 总成本 1501（跨样本内/外）
        make_order(dates[7], SZ2, "buy", filled=300, price=5, commission=1),
        # 卖出 B 200 股 @18：成交额 3600，费用 1.80 + 1.80 = 3.60 → 亏损片段
        make_order(dates[8], SZ, "sell", filled=200, price=18, commission="1.80", stamp_duty="1.80"),
        # 部分卖出 C 100 股 @6（partial）：成交额 600，费用 0.30 + 0.30 = 0.60，余 200 股未平
        make_order(
            dates[9], SZ2, "sell", filled=100, price=6, gross="600",
            commission="0.30", stamp_duty="0.30", status="partial", reason="capacity_limit",
            requested=300,
        ),
    ]

    summary = analyze_backtest(snapshots, orders, split_ratio=0.5)
    full = summary.full

    lot1 = Decimal("10000.00") + Decimal("5")
    lot2 = Decimal("6000.00") + Decimal("3")
    lot_b = Decimal("4000.00") + Decimal("2")
    net_sell1 = Decimal("6600.00") - Decimal("6.60")
    net_sell2 = Decimal("11700.00") - Decimal("11.70")
    net_b = Decimal("3600.00") - Decimal("3.60")

    # spec §8：已平仓片段只在买入批次被全部平掉时记录（一笔卖出可部分平掉买入批次，剩余留待后续）
    # 批次 1（1000 股）：d4 卖 600 未闭合，d6 再卖 400 后全部闭合 → 1 个片段，回款为两次卖单分摊之和
    f1_proceeds = net_sell1 + net_sell2 * 400 / 900
    f1 = (f1_proceeds - lot1) / lot1
    # 批次 2（500 股）：d6 卖单的其余 500 股一次闭合
    f2 = (net_sell2 * 500 / 900 - lot2) / lot2
    # B（200 股）：d8 一次闭合 → 亏损片段
    f4 = (net_b - lot_b) / lot_b

    # 3 个已平仓片段：A 批次 1（跨 d4/d6 闭合）、A 批次 2、B；C 只部分卖出 100/300 股不计片段
    assert full.closed_lot_count == 3
    assert full.win_rate == pytest.approx(2 / 3)
    avg_win = (f1 + f2) / 2
    assert full.profit_loss_ratio == pytest.approx(float(avg_win / abs(f4)), rel=1e-9)
    # 持有交易日按闭合卖单日计：6-1=5（批次 1），6-2=4（批次 2），8-3=5（B）
    assert full.avg_holding_days == pytest.approx((5 + 4 + 5) / 3)
    # C 还剩 200 股未平仓 → 1 个未平仓标的；A、B 均已清空
    assert full.open_position_count == 1
    # 执行日 = 9 个有订单的日期（含 d5 拒单）
    assert full.rebalance_executions == 9
    assert (full.filled_orders, full.partial_orders, full.rejected_orders) == (7, 1, 1)

    # 样本内 idx0..4（cut=5）：d4 只部分平掉批次 1（600/1000），没有任何批次闭合 → 0 个已平仓片段
    inner = summary.in_sample
    assert inner.closed_lot_count == 0
    assert inner.win_rate is None
    assert inner.profit_loss_ratio is None
    assert inner.avg_holding_days is None
    # A（批次1余 400 + 批次2 500）与 B 均未平仓 → 2 个标的
    assert inner.open_position_count == 2

    # 样本外 idx5..9：段内买入只有 C，d9 只部分卖出 100/300 股未闭合 → 0 个已平仓片段；
    # d6 卖 A、d8 卖 B 没有段内买入批次可配对（忽略）
    outer = summary.out_of_sample
    assert outer.closed_lot_count == 0
    assert outer.win_rate is None
    assert outer.profit_loss_ratio is None
    assert outer.avg_holding_days is None
    assert outer.open_position_count == 1


def test_partial_close_keeps_lot_open_until_fully_closed_and_aggregates_proceeds():
    dates = make_dates(4)
    snapshots = [snap(day, "100000", "50000") for day in dates]
    orders = [
        # 买入批次：300 股 @10，费用 1 → 总成本 3001
        make_order(dates[0], SH, "buy", filled=300, price=10, commission=1),
        # 第一次卖 100 股 @12（盈利）：只部分平掉批次，不产生已平仓片段
        make_order(
            dates[1],
            SH,
            "sell",
            filled=100,
            price=12,
            gross="1200",
            commission="0.30",
            stamp_duty="0.30",
            status="partial",
            requested=300,
        ),
        # 第二次卖余下 200 股 @8：批次全部闭合，按两次卖单合计净回款算整段盈亏（合计为亏损）
        make_order(dates[2], SH, "sell", filled=200, price=8, commission="0.50", stamp_duty="0.50"),
    ]

    partial_only = analyze_backtest(snapshots, orders[:2])
    assert partial_only.full.closed_lot_count == 0
    assert partial_only.full.win_rate is None
    assert partial_only.full.profit_loss_ratio is None
    assert partial_only.full.avg_holding_days is None
    assert partial_only.full.open_position_count == 1

    full = analyze_backtest(snapshots, orders).full
    # 合计净回款 = (1200 − 0.60) + (1600 − 1.00) = 2798.40 < 3001 → 整段亏损
    assert full.closed_lot_count == 1
    assert full.win_rate == 0.0
    assert full.profit_loss_ratio is None
    # 持有交易日按闭合批次的那笔卖出日（idx2）与买入日（idx0）之差计
    assert full.avg_holding_days == pytest.approx(2.0)
    assert full.open_position_count == 0


def test_all_closed_lots_losing_gives_zero_win_rate_and_no_profit_loss_ratio():
    dates = make_dates(3)
    snapshots = [snap(day, "100000", "50000") for day in dates]
    orders = [
        make_order(dates[0], SH, "buy", filled=100, price=10),
        make_order(dates[1], SH, "sell", filled=100, price=9),
    ]
    summary = analyze_backtest(snapshots, orders)
    full = summary.full
    assert full.closed_lot_count == 1
    assert full.win_rate == 0.0
    assert full.profit_loss_ratio is None
    assert full.avg_holding_days == pytest.approx(1.0)
    assert full.open_position_count == 0

    # 只有买入没有卖出：无已平仓片段，三项交易指标均为 None，未平仓 1
    only_buy = analyze_backtest(snapshots, orders[:1])
    assert only_buy.full.closed_lot_count == 0
    assert only_buy.full.win_rate is None
    assert only_buy.full.profit_loss_ratio is None
    assert only_buy.full.avg_holding_days is None
    assert only_buy.full.open_position_count == 1


# ---------------------------------------------------------------------------
# 基准处理
# ---------------------------------------------------------------------------

BENCH_DATES = make_dates(5)


def bench_snapshots() -> list[DailySnapshot]:
    values = ["100000", "102000", "103000", "101000", "105000"]
    return [snap(day, value) for day, value in zip(BENCH_DATES, values)]


def test_index_benchmark_mapping_forward_fills_and_normalizes_at_interval_start():
    closes = {
        "2025-12-31": 4000,  # 区间前缓冲：D0 缺失时取此值作为 B_D0
        BENCH_DATES[2]: 4100,
        BENCH_DATES[4]: 4200,
    }
    summary = analyze_backtest(bench_snapshots(), [], benchmark=closes)

    # D1 缺失沿用 4000；D3 缺失沿用 4100
    assert list(summary.benchmark_nav) == pytest.approx(
        [1.0, 1.0, 4100 / 4000, 4100 / 4000, 4200 / 4000], rel=1e-12
    )
    bench_return = 4200 / 4000 - 1
    total_return = 105000 / 100000 - 1
    assert summary.full.benchmark_return == pytest.approx(bench_return, rel=1e-12)
    assert summary.full.excess_return == pytest.approx(total_return - bench_return, rel=1e-12)

    # 样本内 D0..D2（5×0.7 → cut=3）：基准 4000 → 4100
    assert summary.in_sample.benchmark_return == pytest.approx(4100 / 4000 - 1, rel=1e-12)
    assert summary.in_sample.excess_return == pytest.approx(
        summary.in_sample.total_return - (4100 / 4000 - 1), rel=1e-12
    )
    # 样本外 D3..D4：基准从 D2 的 4100 续到 4200
    assert summary.out_of_sample.benchmark_return == pytest.approx(4200 / 4100 - 1, rel=1e-12)
    assert summary.out_of_sample.excess_return == pytest.approx(
        summary.out_of_sample.total_return - (4200 / 4100 - 1), rel=1e-12
    )


def test_benchmark_with_value_at_start_day_directly():
    closes = {day: 1000 + index * 10 for index, day in enumerate(BENCH_DATES)}
    summary = analyze_backtest(bench_snapshots(), [], benchmark=closes)
    assert list(summary.benchmark_nav) == pytest.approx(
        [1.0, 1010 / 1000, 1020 / 1000, 1030 / 1000, 1040 / 1000], rel=1e-12
    )
    assert summary.full.benchmark_return == pytest.approx(0.04, rel=1e-12)


def test_benchmark_missing_at_start_yields_none_but_strategy_metrics_unaffected():
    snapshots = bench_snapshots()
    with_missing = analyze_backtest(snapshots, [], benchmark={BENCH_DATES[2]: 4100, BENCH_DATES[4]: 4200})
    baseline = analyze_backtest(snapshots, [])

    assert with_missing.benchmark_nav is None
    for name in ("full", "in_sample", "out_of_sample"):
        segment = getattr(with_missing, name)
        base = getattr(baseline, name)
        assert segment.benchmark_return is None
        assert segment.excess_return is None
        assert segment.total_return == base.total_return
        assert segment.cagr == base.cagr
        assert segment.max_drawdown == base.max_drawdown
        assert segment.max_drawdown_peak_date == base.max_drawdown_peak_date
        assert segment.max_drawdown_trough_date == base.max_drawdown_trough_date
        assert segment.annualized_volatility == base.annualized_volatility
        assert segment.sharpe_ratio == base.sharpe_ratio
        assert segment.calmar_ratio == base.calmar_ratio
        assert segment.avg_cash_ratio == base.avg_cash_ratio

    # 基准值全为空 / 非正 / 非数也视为缺失
    assert analyze_backtest(snapshots, [], benchmark={day: None for day in BENCH_DATES}).benchmark_nav is None
    assert analyze_backtest(snapshots, [], benchmark={day: 0 for day in BENCH_DATES}).benchmark_nav is None
    assert analyze_backtest(snapshots, [], benchmark={day: float("nan") for day in BENCH_DATES}).benchmark_nav is None


def test_equal_weight_style_sequence_benchmark_ffill_and_renormalize():
    snapshots = bench_snapshots()
    nav_series = [1.0, None, 1.05, 1.02, 1.10]
    summary = analyze_backtest(snapshots, [], benchmark=nav_series)
    assert list(summary.benchmark_nav) == pytest.approx([1.0, 1.0, 1.05, 1.02, 1.10], rel=1e-12)
    assert summary.full.benchmark_return == pytest.approx(0.10, rel=1e-12)

    # 未归一化的点位序列按首日归一（与来源无关）
    raw = [4000, 4040, 4200, 4080, 4400]
    summary_raw = analyze_backtest(snapshots, [], benchmark=raw)
    assert list(summary_raw.benchmark_nav) == pytest.approx(
        [1.0, 4040 / 4000, 4200 / 4000, 4080 / 4000, 4400 / 4000], rel=1e-12
    )
    assert summary_raw.full.benchmark_return == pytest.approx(summary.full.benchmark_return)

    # 首日缺失 → 基准整体缺失；长度不一致 → ValueError
    assert analyze_backtest(snapshots, [], benchmark=[None, 1.0, 1.05, 1.02, 1.10]).benchmark_nav is None
    assert analyze_backtest(snapshots, [], benchmark=[float("nan")] + raw[1:]).benchmark_nav is None
    with pytest.raises(ValueError):
        analyze_backtest(snapshots, [], benchmark=[1.0, 1.01])
    with pytest.raises(ValueError):
        analyze_backtest(snapshots, [], benchmark="sh.000300")


# ---------------------------------------------------------------------------
# camelCase 序列化映射
# ---------------------------------------------------------------------------

TOP_LEVEL_KEYS = {
    "initialCapital",
    "riskFreeRate",
    "splitRatio",
    "tradingDays",
    "full",
    "inSample",
    "outOfSample",
    "gross",
    "benchmarkNav",
    "drawdownSeries",
    "grossNav",
}

SEGMENT_KEYS = {
    "startDate",
    "endDate",
    "tradingDays",
    "totalReturn",
    "cagr",
    "benchmarkReturn",
    "excessReturn",
    "maxDrawdown",
    "maxDrawdownPeakDate",
    "maxDrawdownTroughDate",
    "annualizedVolatility",
    "sharpeRatio",
    "calmarRatio",
    "annualTurnover",
    "avgTurnoverPerRebalance",
    "rebalanceExecutions",
    "filledOrders",
    "partialOrders",
    "rejectedOrders",
    "cashResidualEvents",
    "winRate",
    "profitLossRatio",
    "avgHoldingDays",
    "closedLotCount",
    "openPositionCount",
    "avgCashRatio",
    "lowSampleWarning",
}


def _assert_camel_keys(node) -> None:
    if isinstance(node, dict):
        for key, value in node.items():
            assert "_" not in key, f"非 camelCase 键: {key}"
            _assert_camel_keys(value)
    elif isinstance(node, list):
        for item in node:
            _assert_camel_keys(item)


def test_summary_to_dict_maps_camel_case_and_is_json_serializable():
    orders = [
        make_order(PATH_DATES[1], SH, "buy", filled=100, price=10, commission="0.08"),
        make_order(PATH_DATES[2], SH, "sell", filled=100, price=11, commission="0.08", stamp_duty="0.05"),
    ]
    benchmark = {day: 4000 + index * 20 for index, day in enumerate(PATH_DATES)}
    summary = analyze_backtest(path_snapshots(), orders, benchmark)
    data = summary_to_dict(summary)

    assert set(data) == TOP_LEVEL_KEYS
    for name in ("full", "inSample", "outOfSample"):
        assert set(data[name]) == SEGMENT_KEYS
    assert data["gross"] is None
    assert data["grossNav"] is None
    assert data["initialCapital"] == 100000.0
    assert data["splitRatio"] == 0.7
    assert data["riskFreeRate"] == 0.0
    assert data["tradingDays"] == 6
    assert data["full"]["startDate"] == PATH_DATES[0]
    assert data["full"]["endDate"] == PATH_DATES[-1]
    assert data["full"]["maxDrawdownPeakDate"] == PATH_DATES[3]
    assert data["full"]["maxDrawdownTroughDate"] == PATH_DATES[4]
    assert data["full"]["tradingDays"] == 6
    assert data["inSample"]["tradingDays"] == 4
    assert data["outOfSample"]["tradingDays"] == 2
    assert data["full"]["totalReturn"] == pytest.approx(summary.full.total_return)
    assert data["full"]["winRate"] == pytest.approx(1.0)
    assert data["full"]["lowSampleWarning"] is True
    assert data["benchmarkNav"] == pytest.approx([1.0, 4020 / 4000, 4040 / 4000, 4060 / 4000, 4080 / 4000, 4100 / 4000])
    assert len(data["drawdownSeries"]) == 6
    assert data["drawdownSeries"][2] == pytest.approx(1 - 0.99 / 1.02)
    _assert_camel_keys(data)
    # 严格 JSON：不允许 NaN/Infinity，Decimal 必须已转成 float
    encoded = json.dumps(data, allow_nan=False)
    assert json.loads(encoded)["full"]["totalReturn"] == pytest.approx(summary.full.total_return)


def test_summary_to_dict_includes_nested_gross_segments_when_present():
    dates = make_dates(4)
    net_snaps = [snap(day, value) for day, value in zip(dates, ["100000", "101000", "102000", "103000"])]
    gross_snaps = [snap(day, value) for day, value in zip(dates, ["100000", "101100", "102200", "103300"])]
    gross_result = BacktestResult(snapshots=tuple(gross_snaps), orders=(), unexecuted_signals_count=0)
    summary = analyze_backtest(net_snaps, [], gross_result=gross_result)
    data = summary_to_dict(summary)

    assert set(data["gross"]) == {"full", "inSample", "outOfSample"}
    for name in ("full", "inSample", "outOfSample"):
        assert set(data["gross"][name]) == SEGMENT_KEYS
    assert data["gross"]["full"]["totalReturn"] == pytest.approx(0.033)
    assert data["gross"]["inSample"]["tradingDays"] == 2  # 4 × 0.7 → cut=2
    assert data["gross"]["outOfSample"]["tradingDays"] == 2
    assert data["gross"]["full"]["maxDrawdown"] == 0.0
    assert data["gross"]["full"]["lowSampleWarning"] is True
    assert data["grossNav"] == pytest.approx([1.0, 1.011, 1.022, 1.033])
    assert data["full"]["totalReturn"] == pytest.approx(0.03)
    _assert_camel_keys(data)
    json.dumps(data, allow_nan=False)


def test_gross_result_with_mismatched_dates_raises_value_error():
    dates = make_dates(3)
    net_snaps = [snap(day, "100000") for day in dates]
    other = BacktestResult(
        snapshots=tuple(snap(day, "100000") for day in make_dates(3, start="2026-02-01")),
        orders=(),
        unexecuted_signals_count=0,
    )
    with pytest.raises(ValueError):
        analyze_backtest(net_snaps, [], gross_result=other)


# ---------------------------------------------------------------------------
# 样本量提示
# ---------------------------------------------------------------------------


def test_low_sample_warning_uses_250_trading_days_and_10_rebalances():
    dates = make_dates(260)
    snapshots = [snap(day, "100000") for day in dates]
    orders = [
        make_order(day, SH, "buy", filled=100, price=10) for day in dates[1:11]
    ]
    summary = analyze_backtest(snapshots, orders)
    assert summary.full.trading_days == 260
    assert summary.full.rebalance_executions == 10
    assert summary.full.low_sample_warning is False

    exactly_250 = analyze_backtest(snapshots[:250], orders)
    assert exactly_250.full.trading_days == 250
    assert exactly_250.full.rebalance_executions == 10
    assert exactly_250.full.low_sample_warning is False

    days_249 = analyze_backtest(snapshots[:249], orders)
    assert days_249.full.trading_days == 249
    assert days_249.full.low_sample_warning is True

    rebalances_9 = analyze_backtest(snapshots, orders[:-1])
    assert rebalances_9.full.rebalance_executions == 9
    assert rebalances_9.full.low_sample_warning is True


# ---------------------------------------------------------------------------
# 无成本对照与执行核心联调（合成 4 只票 × 120 交易日）
# ---------------------------------------------------------------------------


def _wave_prices(start: float, n: int, trend: float, amplitude: float, phase: float) -> list[float]:
    """平滑波动价格路径：日内涨跌幅始终远小于 10% 涨跌停阈值。"""
    return [
        round(start * (1 + trend * index / n) * (1 + amplitude * math.sin((index + phase) / 9.0)), 2)
        for index in range(n)
    ]


def _build_engine_bars(dates: list[str], paths: dict[str, list[float]]) -> dict[str, dict[str, DailyBar]]:
    bars: dict[str, dict[str, DailyBar]] = {}
    for code, closes in paths.items():
        series: dict[str, DailyBar] = {}
        previous_close = closes[0]
        for index, day in enumerate(dates):
            close = closes[index]
            open_price = close if index == 0 else previous_close
            series[day] = DailyBar(
                open=open_price,
                high=max(open_price, close) * 1.005,
                low=min(open_price, close) * 0.995,
                close=close,
                preclose=open_price,
                volume=Decimal("50000000"),
            )
            previous_close = close
        bars[code] = series
    return bars


def _engine_targets(dates: list[str]) -> dict[str, dict[str, float]]:
    """每 20 个交易日调仓，权重在 4 只票之间轮换（每次都有买卖）。"""
    weights = [
        {SH: 0.25, SZ: 0.25, SH2: 0.25, SZ2: 0.25},
        {SH: 0.4, SZ: 0.3, SH2: 0.3},
        {SZ: 0.4, SH2: 0.3, SZ2: 0.3},
        {SH: 0.3, SH2: 0.4, SZ2: 0.3},
        {SH: 0.3, SZ: 0.4, SZ2: 0.3},
        {SH: 0.25, SZ: 0.25, SH2: 0.25, SZ2: 0.25},
    ]
    return {dates[signal]: target for signal, target in zip(range(0, 120, 20), weights)}


def test_gross_comparison_reruns_same_engine_with_zero_costs_and_beats_net_direction():
    dates = make_dates(120)
    paths = {
        SH: _wave_prices(10.0, 120, trend=0.25, amplitude=0.08, phase=0.0),
        SZ: _wave_prices(20.0, 120, trend=-0.15, amplitude=0.10, phase=20.0),
        SH2: _wave_prices(15.0, 120, trend=0.08, amplitude=0.06, phase=40.0),
        SZ2: _wave_prices(8.0, 120, trend=-0.25, amplitude=0.12, phase=60.0),
    }
    bars = _build_engine_bars(dates, paths)
    targets = _engine_targets(dates)
    params = TradingParams(initial_capital=Decimal("100000"))

    net_result, summary = run_with_analysis(dates, bars, targets, params=params, include_gross=True)
    assert isinstance(summary, BacktestSummary)
    assert any(order.status == "filled" for order in net_result.orders)

    # 含成本回测确实产生了费用
    net_fees = sum(
        order.commission + order.stamp_duty + order.transfer_fee for order in net_result.orders
    )
    assert net_fees > 0

    # 同一执行核心的零成本重跑：所有费用为 0，且有成交
    gross_result = run_gross_backtest(dates, bars, targets, params)
    assert any(order.status == "filled" for order in gross_result.orders)
    assert all(order.commission == 0 for order in gross_result.orders)
    assert all(order.stamp_duty == 0 for order in gross_result.orders)
    assert all(order.transfer_fee == 0 for order in gross_result.orders)
    assert [snap.date for snap in gross_result.snapshots] == dates

    # run_with_analysis 内部产出的摘要与显式组装等价（同一确定输入）
    explicit = analyze_backtest(
        net_result.snapshots,
        net_result.orders,
        initial_capital=params.initial_capital,
        gross_result=gross_result,
    )
    assert summary == explicit

    full = summary.full
    gross_full = summary.gross.full
    assert summary.gross is not None
    assert summary.gross_nav is not None
    assert len(summary.gross_nav) == 120
    assert summary.gross_nav[0] == pytest.approx(1.0)
    assert summary.gross_nav[-1] == pytest.approx(
        float(gross_result.snapshots[-1].total_value / params.initial_capital)
    )

    # 累计收益与引擎快照独立对账
    assert full.total_return == pytest.approx(
        float(net_result.snapshots[-1].total_value / params.initial_capital) - 1
    )
    assert gross_full.total_return == pytest.approx(
        float(gross_result.snapshots[-1].total_value / params.initial_capital) - 1
    )
    # 有正成本交易时：无成本累计收益 ≥ 含成本累计收益（本例数据严格大于）
    assert gross_full.total_return >= full.total_return
    assert gross_full.total_return > full.total_return
    assert gross_full.trading_days == 120
    assert full.trading_days == 120
    assert summary.in_sample.trading_days == 84  # 120 × 0.7
    assert summary.out_of_sample.trading_days == 36
    assert summary.gross.in_sample.trading_days == 84
    assert summary.gross.out_of_sample.trading_days == 36

    # 调仓执行日：信号日 0/20/40/60/80/100 → 执行日 index 1/21/41/61/81/101
    assert full.rebalance_executions == 6
    assert summary.in_sample.rebalance_executions == 5  # 执行日 idx 1/21/41/61/81 均 < 84
    assert summary.out_of_sample.rebalance_executions == 1  # 执行日 idx 101
    assert full.low_sample_warning is True  # 120 < 250 且 6 < 10
    assert full.closed_lot_count > 0
    assert full.win_rate is not None

    # 回撤序列与全区间统计一致
    assert len(summary.drawdown_series) == 120
    assert summary.drawdown_series[0] == 0.0
    assert max(summary.drawdown_series) == pytest.approx(full.max_drawdown, rel=1e-9)
    assert min(summary.drawdown_series) >= 0.0
    # 基准缺口径下超额为空但策略指标照常输出
    assert summary.benchmark_nav is None
    assert full.benchmark_return is None
    assert full.excess_return is None

    # include_gross=False：gross 与 gross_nav 均为 None
    plain_result, plain_summary = run_with_analysis(dates, bars, targets, params=params)
    assert plain_result.orders == net_result.orders
    assert plain_summary.gross is None
    assert plain_summary.gross_nav is None
    assert plain_summary.full.total_return == pytest.approx(full.total_return)


def test_zero_cost_params_zeros_costs_and_keeps_capital_and_execution_settings():
    params = TradingParams(
        initial_capital=Decimal("250000"),
        execution_price="close",
        commission_bp=Decimal("0.8"),
        min_commission=Decimal("5"),
        transfer_fee_bp=Decimal("0.1"),
        stamp_duty_sell_bp=Decimal("5"),
        slippage_bp=Decimal("10"),
        volume_participation_cap=Decimal("0.2"),
    )
    zero = zero_cost_params(params)
    assert zero.commission_bp == 0
    assert zero.min_commission == 0
    assert zero.transfer_fee_bp == 0
    assert zero.stamp_duty_sell_bp == 0
    assert zero.slippage_bp == 0
    assert zero.initial_capital == Decimal("250000")
    assert zero.execution_price == "close"
    assert zero.volume_participation_cap == Decimal("0.2")
    # 不修改入参
    assert params.commission_bp == Decimal("0.8")
    assert params.slippage_bp == Decimal("10")
    default_zero = zero_cost_params()
    assert default_zero.initial_capital == Decimal("100000")
    assert default_zero.execution_price == "open"
    assert default_zero.commission_bp == 0


def test_engine_benchmark_mapping_feeds_full_and_segmented_excess_return():
    dates = make_dates(120)
    paths = {
        SH: _wave_prices(10.0, 120, trend=0.25, amplitude=0.08, phase=0.0),
        SZ: _wave_prices(20.0, 120, trend=-0.15, amplitude=0.10, phase=20.0),
        SH2: _wave_prices(15.0, 120, trend=0.08, amplitude=0.06, phase=40.0),
        SZ2: _wave_prices(8.0, 120, trend=-0.25, amplitude=0.12, phase=60.0),
    }
    bars = _build_engine_bars(dates, paths)
    targets = _engine_targets(dates)
    # 合成指数点位：首日之前的缓冲 + 区间内缺一天（应前值填充）
    index_points = {"2026-01-02": 3500.0}
    for index, day in enumerate(dates):
        if index == 30:
            continue  # 缺一天
        index_points[day] = 3500.0 * (1 + 0.0005 * index)
    result, summary = run_with_analysis(dates, bars, targets, benchmark=index_points)
    assert summary.benchmark_nav is not None
    assert len(summary.benchmark_nav) == 120
    assert summary.benchmark_nav[0] == pytest.approx(1.0)
    assert summary.benchmark_nav[30] == pytest.approx(3500.0 * (1 + 0.0005 * 29) / 3500.0)
    assert summary.benchmark_nav[-1] == pytest.approx(3500.0 * (1 + 0.0005 * 119) / 3500.0)
    assert summary.full.benchmark_return == pytest.approx(0.0005 * 119, rel=1e-12)
    assert summary.full.excess_return == pytest.approx(
        summary.full.total_return - summary.full.benchmark_return, rel=1e-12
    )
    assert summary.in_sample.benchmark_return is not None
    assert summary.out_of_sample.benchmark_return is not None
    # 基准存在不影响策略自身指标
    _, no_bench = run_with_analysis(dates, bars, targets)
    assert summary.full.total_return == no_bench.full.total_return
    assert summary.full.sharpe_ratio == no_bench.full.sharpe_ratio
