# -*- coding: utf-8 -*-
"""接缝 2（执行层）：手工目标持仓表 + 合成内存行情 → 逐日快照与订单明细。

全部用合成数据手算期望，不读库、不触网。
"""
from __future__ import annotations

from decimal import Decimal

import pytest

from app.backtest.engine import (
    DailyBar,
    Holding,
    Portfolio,
    TradingParams,
    execute_day,
    run_backtest,
)

D0 = "2026-01-05"
D1 = "2026-01-06"
D2 = "2026-01-07"
D3 = "2026-01-08"
D4 = "2026-01-09"
D5 = "2026-01-12"

SH = "sh.600000"
SZ = "sz.000001"


def bar(
    open_,
    close=None,
    *,
    high=None,
    low=None,
    preclose=None,
    volume=1_000_000,
    tradestatus=1,
    is_st=0,
    back_factor=1,
) -> DailyBar:
    close = open_ if close is None else close
    high = max(open_, close) if high is None else high
    low = min(open_, close) if low is None else low
    preclose = open_ if preclose is None else preclose
    return DailyBar(
        open=open_,
        high=high,
        low=low,
        close=close,
        preclose=preclose,
        volume=volume,
        tradestatus=tradestatus,
        is_st=is_st,
        back_factor=back_factor,
    )


def make_bars(days: dict[str, dict[str, DailyBar]]) -> dict[str, dict[str, DailyBar]]:
    """把 `{date: {code: bar}}` 转成引擎要求的 `{code: {date: bar}}`。"""
    out: dict[str, dict[str, DailyBar]] = {}
    for date, day_bars in days.items():
        for code, daily in day_bars.items():
            out.setdefault(code, {})[date] = daily
    return out


def zero_cost_params(**overrides) -> TradingParams:
    base = {
        "initial_capital": Decimal("100000"),
        "commission_bp": 0,
        "min_commission": 0,
        "transfer_fee_bp": 0,
        "stamp_duty_sell_bp": 0,
        "slippage_bp": 0,
    }
    base.update(overrides)
    return TradingParams(**base)


def test_signal_executes_next_trading_day_open_with_default_fees():
    dates = [D0, D1, D2]
    bars = make_bars(
        {
            D0: {SH: bar(10, 10, preclose=10)},
            D1: {SH: bar(10, 10.5, high=10.5, low=10, preclose=10)},
            D2: {SH: bar(10.5, 10.0, high=10.5, low=10.0, preclose=10.5)},
        }
    )

    result = run_backtest(dates, bars, {D0: {SH: 0.5}})

    assert result.unexecuted_signals_count == 0
    assert len(result.orders) == 1
    order = result.orders[0]
    assert order.created_date == D0
    assert order.executed_date == D1
    assert (order.code, order.side) == (SH, "buy")
    assert order.requested_shares == Decimal("5000")
    assert order.filled_shares == Decimal("5000")
    # 10 × (1 + 10bp) = 10.010，夹在 [10, 10.5] 内
    assert order.price == Decimal("10.010")
    assert order.gross_amount == Decimal("50050.00")
    # 50050 × 0.8 / 10000 = 4.004；佣金按笔四舍五入到分 → 4.00
    assert order.commission == Decimal("4.00")
    assert order.stamp_duty == Decimal("0")
    assert order.transfer_fee == Decimal("0")
    assert order.status == "filled"
    assert order.reason is None
    assert order.target_weight == Decimal("0.5")
    assert order.force_sell is False

    assert [s.date for s in result.snapshots] == dates
    first = result.snapshots[0]
    assert first.total_value == Decimal("100000")
    assert first.cash == Decimal("100000")
    assert first.market_value == Decimal("0")
    assert first.position_count == 0
    assert first.positions == ()

    second = result.snapshots[1]
    assert second.cash == Decimal("49946.00")
    assert second.market_value == Decimal("52500")
    assert second.total_value == Decimal("102446.00")
    assert second.position_count == 1
    pos = second.positions[0]
    assert pos.code == SH
    assert pos.shares == Decimal("5000")
    assert pos.price == Decimal("10.5")
    assert pos.market_value == Decimal("52500")
    assert pos.weight == Decimal("52500") / Decimal("102446.00")

    third = result.snapshots[2]
    assert third.total_value == Decimal("99946.00")


def test_last_signal_without_next_day_produces_no_order_and_is_counted():
    dates = [D0, D1]
    bars = make_bars(
        {
            D0: {SH: bar(10, 10, preclose=10)},
            D1: {SH: bar(10, 10, preclose=10)},
        }
    )

    result = run_backtest(dates, bars, {D0: {SH: 0.5}, D1: {SH: 1.0}})

    assert result.unexecuted_signals_count == 1
    assert len(result.orders) == 1
    assert result.orders[0].created_date == D0
    assert result.orders[0].executed_date == D1
    assert all(order.created_date != order.executed_date for order in result.orders)


def test_execution_price_close_uses_close_as_base():
    dates = [D0, D1]
    bars = make_bars(
        {
            D0: {SH: bar(10, 10, preclose=10)},
            D1: {SH: bar(10, 10.5, high=11, low=10, preclose=10)},
        }
    )
    params = zero_cost_params(execution_price="close", slippage_bp=10)

    result = run_backtest(dates, bars, {D0: {SH: 0.5}}, params)

    order = result.orders[0]
    # 收盘 10.5 × 1.001 = 10.5105；50000 / 10.5 = 4761.9 股 → 4700 股
    assert order.price == Decimal("10.5105")
    assert order.requested_shares == Decimal("4700")
    assert order.gross_amount == Decimal("49399.35")


def test_sell_before_buy_releases_cash_for_new_target():
    dates = [D0, D1, D2]
    bars = make_bars(
        {
            D0: {SH: bar(10, 10, preclose=10), SZ: bar(10, 10, preclose=10)},
            D1: {SH: bar(10, 10, preclose=10), SZ: bar(10, 10, preclose=10)},
            D2: {SH: bar(10, 10, preclose=10), SZ: bar(10, 10, preclose=10)},
        }
    )
    params = zero_cost_params(initial_capital=Decimal("10000"))

    result = run_backtest(dates, bars, {D0: {SH: 0.5}, D1: {SZ: 1.0}}, params)

    day2_orders = [o for o in result.orders if o.executed_date == D2]
    assert [(o.code, o.side) for o in day2_orders] == [(SH, "sell"), (SZ, "buy")]
    sell, buy = day2_orders
    assert sell.filled_shares == Decimal("500")
    assert sell.gross_amount == Decimal("5000")
    assert buy.requested_shares == Decimal("1000")
    assert buy.filled_shares == Decimal("1000")
    assert buy.gross_amount == Decimal("10000")
    snap = result.snapshots[2]
    assert snap.cash == Decimal("0")
    assert snap.market_value == Decimal("10000")
    assert snap.position_count == 1
    assert snap.positions[0].code == SZ


def test_scaled_buys_do_not_reallocate_cash_after_a_rejected_buy():
    dates = [D0, D1]
    bars = make_bars(
        {
            D0: {SH: bar(10, 10, preclose=10), SZ: bar(10, 10, preclose=10)},
            D1: {
                SH: bar(10, 10, preclose=10, volume=0),  # 停牌
                SZ: bar(10, 10, preclose=10),
            },
        }
    )
    params = zero_cost_params(initial_capital=Decimal("10000"))

    result = run_backtest(dates, bars, {D0: {SH: 0.6, SZ: 0.6}}, params)

    by_code = {o.code: o for o in result.orders}
    # 计划 6000 + 6000 = 12000 > 现金 10000 → 一次缩放 10000/12000 → 各 5000 → 各 500 股
    assert by_code[SH].requested_shares == Decimal("500")
    assert by_code[SH].status == "rejected"
    assert by_code[SH].reason == "suspended"
    assert by_code[SH].filled_shares == Decimal("0")
    assert by_code[SH].price is None
    assert by_code[SZ].status == "filled"
    assert by_code[SZ].filled_shares == Decimal("500")
    snap = result.snapshots[1]
    # 停牌未买成的 5000 元留在现金里，不追加给 SZ
    assert snap.cash == Decimal("5000")
    assert snap.market_value == Decimal("5000")
    assert snap.total_value == Decimal("10000")


def test_buy_target_below_one_lot_is_rejected_as_lot_rounding():
    dates = [D0, D1]
    bars = make_bars(
        {
            D0: {SH: bar(100, 100, preclose=100)},
            D1: {SH: bar(100, 100, preclose=100)},
        }
    )
    params = zero_cost_params(initial_capital=Decimal("10000"))

    result = run_backtest(dates, bars, {D0: {SH: 0.5}}, params)

    assert len(result.orders) == 1
    order = result.orders[0]
    # 计划 5000 元 / 100 元 = 50 股，不足一手 → rejected lot_rounding
    assert order.side == "buy"
    assert order.requested_shares == Decimal("50")
    assert order.filled_shares == Decimal("0")
    assert order.price is None
    assert order.status == "rejected"
    assert order.reason == "lot_rounding"
    snap = result.snapshots[1]
    assert snap.cash == Decimal("10000")
    assert snap.positions == ()


def test_odd_lot_holding_can_be_cleared_completely_on_sell():
    portfolio = Portfolio(
        cash=Decimal("0"),
        holdings={SH: Holding(shares=Decimal("150"), shares_adj=Decimal("150"))},
    )
    bars = make_bars({D1: {SH: bar(10, 10, preclose=10)}})
    params = zero_cost_params()

    orders, snap = execute_day(
        trade_date=D1,
        bars=bars,
        portfolio=portfolio,
        params=params,
        target={},
        signal_date=D0,
    )

    assert len(orders) == 1
    order = orders[0]
    assert (order.side, order.status) == ("sell", "filled")
    assert order.requested_shares == Decimal("150")
    assert order.filled_shares == Decimal("150")
    assert order.gross_amount == Decimal("1500")
    assert snap.cash == Decimal("1500")
    assert snap.positions == ()
    assert portfolio.holdings == {}


# ---------------------------------------------------------------------------
# 可成交性：涨跌停 / 停牌 / T+1 / 容量
# ---------------------------------------------------------------------------


def _one_day_bars(open_price, *, preclose=10, high=None, low=None, volume=1_000_000, tradestatus=1, is_st=0):
    return make_bars(
        {
            D0: {SH: bar(10, 10, preclose=10)},
            D1: {
                SH: bar(
                    open_price,
                    open_price,
                    preclose=preclose,
                    high=high if high is not None else open_price,
                    low=low if low is not None else open_price,
                    volume=volume,
                    tradestatus=tradestatus,
                    is_st=is_st,
                )
            },
        }
    )


def test_main_board_limit_up_boundary_rejects_995_and_996_allows_994():
    params = zero_cost_params(initial_capital=Decimal("10000"))

    # 9.95%：chg >= 10% - 0.05pp → 拒买
    rejected_boundary = run_backtest([D0, D1], _one_day_bars(10.995), {D0: {SH: 1.0}}, params)
    order = rejected_boundary.orders[0]
    assert order.status == "rejected"
    assert order.reason == "limit_up"
    assert order.requested_shares == Decimal("900")
    assert order.filled_shares == Decimal("0")
    assert rejected_boundary.snapshots[1].cash == Decimal("10000")

    # 9.96%：同样拒买
    rejected_996 = run_backtest([D0, D1], _one_day_bars(10.996), {D0: {SH: 1.0}}, params)
    assert rejected_996.orders[0].reason == "limit_up"

    # 9.94%：差 0.01pp，允许成交
    allowed = run_backtest([D0, D1], _one_day_bars(10.994), {D0: {SH: 1.0}}, params)
    order = allowed.orders[0]
    assert order.status == "filled"
    assert order.reason is None
    # 10000 / 10.994 = 909.5 → 900 股，成交价 10.994
    assert order.requested_shares == Decimal("900")
    assert order.filled_shares == Decimal("900")
    assert order.price == Decimal("10.994")
    assert order.gross_amount == Decimal("9894.60")
    assert allowed.snapshots[1].cash == Decimal("105.40")


def test_chinext_20pct_limit_up_boundary():
    params = zero_cost_params(initial_capital=Decimal("10000"))
    code = "sz.300001"
    bars_ok = make_bars(
        {
            D0: {code: bar(10, 10, preclose=10)},
            D1: {code: bar(11.99, 11.99, preclose=10)},
        }
    )
    allowed = run_backtest([D0, D1], bars_ok, {D0: {code: 1.0}}, params)
    assert allowed.orders[0].status == "filled"
    # 19.95%：达到 20% - 0.05pp → 拒买
    bars_blocked = make_bars(
        {
            D0: {code: bar(10, 10, preclose=10)},
            D1: {code: bar(11.995, 11.995, preclose=10)},
        }
    )
    blocked = run_backtest([D0, D1], bars_blocked, {D0: {code: 1.0}}, params)
    assert blocked.orders[0].status == "rejected"
    assert blocked.orders[0].reason == "limit_up"


def test_limit_down_rejects_sell_and_position_is_kept_without_next_day_retry():
    dates = [D0, D1, D2, D3, D4]
    bars = make_bars(
        {
            D0: {SH: bar(10, 10, preclose=10)},
            D1: {SH: bar(10, 10, preclose=10)},
            D2: {SH: bar(9.005, 9.005, preclose=10)},  # 开盘 -9.95% 触发跌停
            D3: {SH: bar(9.5, 9.5, preclose=9.005)},
            D4: {SH: bar(9.5, 9.5, preclose=9.5)},
        }
    )
    params = zero_cost_params(initial_capital=Decimal("10000"))

    result = run_backtest(dates, bars, {D0: {SH: 0.5}, D1: {}, D3: {}}, params)

    day2 = [o for o in result.orders if o.executed_date == D2]
    assert len(day2) == 1
    assert day2[0].side == "sell"
    assert day2[0].status == "rejected"
    assert day2[0].reason == "limit_down"
    assert day2[0].filled_shares == Decimal("0")
    # 普通未成交卖单不跨日补单：D3 无任何订单，持仓仍在
    assert [o for o in result.orders if o.executed_date == D3] == []
    snap3 = result.snapshots[3]
    assert snap3.position_count == 1
    assert snap3.positions[0].shares == Decimal("500")
    assert snap3.cash == Decimal("5000")
    # D3 产生的新信号到 D4 才重新卖出
    day4 = [o for o in result.orders if o.executed_date == D4]
    assert len(day4) == 1
    assert day4[0].side == "sell"
    assert day4[0].status == "filled"
    assert day4[0].filled_shares == Decimal("500")
    assert day4[0].gross_amount == Decimal("4750")
    assert result.snapshots[4].cash == Decimal("9750")


def test_limit_down_allows_sell_below_threshold():
    portfolio = Portfolio(cash=Decimal("0"), holdings={SH: Holding(500, 500)})
    bars = make_bars({D1: {SH: bar(9.006, 9.006, preclose=10)}})
    orders, _ = execute_day(
        trade_date=D1,
        bars=bars,
        portfolio=portfolio,
        params=zero_cost_params(),
        target={},
        signal_date=D0,
    )
    assert orders[0].status == "filled"
    assert orders[0].price == Decimal("9.006")


def test_suspended_buy_rejected_and_suspended_or_missing_sell_keeps_holding():
    # 停牌买单：tradestatus=0 拒买
    bars_suspended_buy = make_bars(
        {
            D0: {SH: bar(10, 10, preclose=10)},
            D1: {SH: bar(10, 10, preclose=10, tradestatus=0)},
        }
    )
    params = zero_cost_params(initial_capital=Decimal("10000"))
    result = run_backtest([D0, D1], bars_suspended_buy, {D0: {SH: 1.0}}, params)
    order = result.orders[0]
    assert order.status == "rejected"
    assert order.reason == "suspended"
    assert order.requested_shares == Decimal("1000")
    assert result.snapshots[1].cash == Decimal("10000")
    assert result.snapshots[1].positions == ()

    # 卖单遇停牌（tradestatus=0 / volume=0）与整行缺失：拒单且持仓保留
    for d2_bar in (bar(10, 10, preclose=10, tradestatus=0), bar(10, 10, preclose=10, volume=0), None):
        days = {
            D0: {SH: bar(10, 10, preclose=10)},
            D1: {SH: bar(10, 10, preclose=10)},
            D2: {SH: d2_bar} if d2_bar is not None else {},
        }
        bars = make_bars(days)
        result = run_backtest([D0, D1, D2], bars, {D0: {SH: 0.5}, D1: {}}, params)
        day2 = [o for o in result.orders if o.executed_date == D2]
        assert len(day2) == 1
        assert day2[0].status == "rejected"
        assert day2[0].reason == "suspended"
        assert day2[0].requested_shares == Decimal("500")
        snap = result.snapshots[2]
        assert snap.position_count == 1
        assert snap.positions[0].shares == Decimal("500")
        assert snap.positions[0].price == Decimal("10")


def test_t_plus_one_blocks_same_day_sell_and_releases_next_day():
    bars_day1 = make_bars({D1: {SH: bar(10, 10, preclose=10)}})
    bars_day2 = make_bars({D2: {SH: bar(10, 10, preclose=10)}})
    params = zero_cost_params()
    # 当日买入的 1000 股当日不可卖（sellable=0）
    portfolio = Portfolio(
        cash=Decimal("0"),
        holdings={SH: Holding(shares=Decimal("1000"), shares_adj=Decimal("1000"), sellable_shares=Decimal("0"))},
    )

    orders, snap = execute_day(
        trade_date=D1, bars=bars_day1, portfolio=portfolio, params=params, target={}, signal_date=D0
    )
    assert len(orders) == 1
    assert orders[0].status == "rejected"
    assert orders[0].reason == "t_plus_one"
    assert orders[0].requested_shares == Decimal("1000")
    assert snap.positions[0].shares == Decimal("1000")
    assert snap.cash == Decimal("0")

    # 下一交易日转为可卖
    orders, snap = execute_day(
        trade_date=D2, bars=bars_day2, portfolio=portfolio, params=params, target={}, signal_date=D1
    )
    assert orders[0].status == "filled"
    assert orders[0].filled_shares == Decimal("1000")
    assert orders[0].gross_amount == Decimal("10000")
    assert snap.positions == ()
    assert snap.cash == Decimal("10000")


def test_t_plus_one_partial_sell_fills_sellable_part_and_marks_partial():
    bars = make_bars({D1: {SH: bar(10, 10, preclose=10)}})
    portfolio = Portfolio(
        cash=Decimal("0"),
        holdings={
            SH: Holding(shares=Decimal("1000"), shares_adj=Decimal("1000"), sellable_shares=Decimal("400"))
        },
    )
    orders, snap = execute_day(
        trade_date=D1,
        bars=bars,
        portfolio=portfolio,
        params=zero_cost_params(),
        target={},
        signal_date=D0,
    )
    order = orders[0]
    assert order.requested_shares == Decimal("1000")
    assert order.filled_shares == Decimal("400")
    assert order.status == "partial"
    assert order.reason == "t_plus_one"
    assert order.gross_amount == Decimal("4000")
    assert snap.cash == Decimal("4000")
    assert snap.position_count == 1
    assert snap.positions[0].shares == Decimal("600")


def test_forced_exit_sell_is_limited_by_t_plus_one_and_releases_next_day():
    # 模拟当日已买入 600 股（当日不可卖）：开盘前可卖仅 400 股
    bars_d1 = make_bars({D1: {SH: bar(10, 10, preclose=10)}})
    bars_d2 = make_bars({D2: {SH: bar(10, 10, preclose=10)}})
    params = zero_cost_params()
    portfolio = Portfolio(
        cash=Decimal("0"),
        holdings={
            SH: Holding(
                shares=Decimal("1000"),
                shares_adj=Decimal("1000"),
                sellable_shares=Decimal("400"),
            )
        },
        forced_exit_codes={SH},
    )

    orders, _ = execute_day(
        trade_date=D1, bars=bars_d1, portfolio=portfolio, params=params, prev_trade_date=D0
    )
    assert len(orders) == 1
    assert orders[0].force_sell is True
    assert orders[0].side == "sell"
    assert orders[0].status == "partial"
    assert orders[0].reason == "t_plus_one"
    assert orders[0].filled_shares == Decimal("400")
    assert portfolio.holdings[SH].shares == Decimal("600")
    # 收盘后：当日买入/未卖出的 600 股在下一交易日开盘转为可卖
    assert portfolio.holdings[SH].sellable_shares == Decimal("600")

    orders, snap = execute_day(
        trade_date=D2, bars=bars_d2, portfolio=portfolio, params=params, prev_trade_date=D1
    )
    assert orders[0].status == "filled"
    assert orders[0].filled_shares == Decimal("600")
    assert snap.positions == ()


def test_execute_day_sets_sellable_shares_to_closing_shares_for_next_day():
    bars_d1 = make_bars({D1: {SH: bar(10, 10, preclose=10)}})
    portfolio = Portfolio(cash=Decimal("100000"))

    execute_day(
        trade_date=D1,
        bars=bars_d1,
        portfolio=portfolio,
        params=zero_cost_params(),
        target={SH: 1.0},
        signal_date=D0,
    )

    holding = portfolio.holdings[SH]
    assert holding.shares == Decimal("10000")
    # 不再用 None 表示「全部可卖」，显式维护为收盘股数（次日开盘可卖）
    assert holding.sellable_shares == Decimal("10000")


def test_buy_capacity_truncates_to_lots_and_marks_partial():
    bars = make_bars(
        {
            D0: {SH: bar(10, 10, preclose=10)},
            D1: {SH: bar(10, 10, preclose=10, volume=30000)},  # 10% 参与率 → 3000 股上限
        }
    )
    params = zero_cost_params(initial_capital=Decimal("100000"))

    result = run_backtest([D0, D1], bars, {D0: {SH: 0.5}}, params)

    order = result.orders[0]
    assert order.requested_shares == Decimal("5000")
    assert order.filled_shares == Decimal("3000")
    assert order.status == "partial"
    assert order.reason == "capacity_limit"
    assert order.gross_amount == Decimal("30000")
    snap = result.snapshots[1]
    assert snap.cash == Decimal("70000")
    assert snap.market_value == Decimal("30000")
    assert snap.total_value == Decimal("100000")


def test_capacity_below_one_lot_rejects_buy_and_sell():
    # 买入：volume 500 × 10% = 50 股 → 整手后为 0 → rejected capacity_limit
    bars = make_bars(
        {
            D0: {SH: bar(10, 10, preclose=10)},
            D1: {SH: bar(10, 10, preclose=10, volume=500)},
        }
    )
    params = zero_cost_params(initial_capital=Decimal("10000"))
    result = run_backtest([D0, D1], bars, {D0: {SH: 0.5}}, params)
    order = result.orders[0]
    assert order.requested_shares == Decimal("500")
    assert order.status == "rejected"
    assert order.reason == "capacity_limit"
    assert order.filled_shares == Decimal("0")
    assert result.snapshots[1].cash == Decimal("10000")

    # 卖出：请求 500 股，容量 100 股 → partial capacity_limit，剩余 400 股
    portfolio = Portfolio(cash=Decimal("0"), holdings={SH: Holding(500, 500)})
    bars_sell = make_bars({D1: {SH: bar(10, 10, preclose=10, volume=1000)}})
    orders, snap = execute_day(
        trade_date=D1,
        bars=bars_sell,
        portfolio=portfolio,
        params=zero_cost_params(),
        target={},
        signal_date=D0,
    )
    assert orders[0].filled_shares == Decimal("100")
    assert orders[0].status == "partial"
    assert orders[0].reason == "capacity_limit"
    assert snap.positions[0].shares == Decimal("400")
    assert snap.cash == Decimal("1000")


# ---------------------------------------------------------------------------
# 费用与滑点
# ---------------------------------------------------------------------------


def test_default_fee_rates_hand_checked_on_buy_and_sell():
    bars = make_bars(
        {
            D0: {SH: bar(10, 10, preclose=10)},
            D1: {SH: bar(10, 10, high=11, low=9.5, preclose=10)},
            D2: {SH: bar(10, 10, high=11, low=9.5, preclose=10)},
        }
    )

    result = run_backtest([D0, D1, D2], bars, {D0: {SH: 0.1}, D1: {}})

    buy, sell = result.orders
    assert buy.side == "buy"
    assert buy.price == Decimal("10.010")
    assert buy.gross_amount == Decimal("10010.00")
    # 10010 × 0.8 / 10000 = 0.8008 → 0.80；买入不收印花税
    assert buy.commission == Decimal("0.80")
    assert buy.stamp_duty == Decimal("0")
    assert buy.transfer_fee == Decimal("0")
    assert buy.filled_shares == Decimal("1000")

    assert sell.side == "sell"
    assert sell.price == Decimal("9.990")
    assert sell.gross_amount == Decimal("9990.00")
    # 9990 × 0.8 / 10000 = 0.7992 → 0.80；印花税 9990 × 5 / 10000 = 4.995 → HALF_UP 5.00
    assert sell.commission == Decimal("0.80")
    assert sell.stamp_duty == Decimal("5.00")
    assert sell.transfer_fee == Decimal("0")

    cash_after_buy = Decimal("100000") - Decimal("10010.00") - Decimal("0.80")
    cash_after_sell = cash_after_buy + Decimal("9990.00") - Decimal("0.80") - Decimal("5.00")
    snap1, snap2 = result.snapshots[1], result.snapshots[2]
    assert snap1.cash == Decimal("89989.20")
    assert snap1.total_value == Decimal("99989.20")
    assert snap2.cash == Decimal("99973.40")
    assert snap2.total_value == Decimal("99973.40")
    assert snap2.cash == cash_after_sell


def test_min_commission_charged_once_per_order_on_partial_fill():
    bars = make_bars(
        {
            D0: {SH: bar(10, 10, preclose=10)},
            # 容量 300 股：1000 股委托只成交 300 股，但最低佣金 5 元只收一次
            D1: {SH: bar(10, 10, high=11, low=9.5, preclose=10, volume=3000)},
        }
    )
    params = zero_cost_params(initial_capital=Decimal("100000"), commission_bp=0.8, min_commission=5, slippage_bp=10)

    result = run_backtest([D0, D1], bars, {D0: {SH: 0.1}}, params)

    order = result.orders[0]
    assert order.status == "partial"
    assert order.reason == "capacity_limit"
    assert order.filled_shares == Decimal("300")
    assert order.gross_amount == Decimal("3003.00")
    # 3003 × 0.8/10000 = 0.24024 < 5 → 收 5.00（一次）
    assert order.commission == Decimal("5.00")
    assert result.snapshots[1].cash == Decimal("100000") - Decimal("3003.00") - Decimal("5.00")


def test_transfer_fee_on_both_sides_and_default_min_commission_zero():
    bars = make_bars(
        {
            D0: {SH: bar(10, 10, preclose=10)},
            D1: {SH: bar(10, 10, high=11, low=9.5, preclose=10)},
            D2: {SH: bar(10, 10, high=11, low=9.5, preclose=10)},
        }
    )
    params = zero_cost_params(
        commission_bp=0.8,
        min_commission=5,
        transfer_fee_bp=1,
        stamp_duty_sell_bp=5,
        slippage_bp=10,
    )

    result = run_backtest([D0, D1, D2], bars, {D0: {SH: 0.1}, D1: {}}, params)

    buy, sell = result.orders
    # 10010 × 0.8 / 10000 = 0.8008 < 最低佣金 5 → 收 5.00
    assert buy.commission == Decimal("5.00")
    assert buy.transfer_fee == Decimal("1.00")  # 10010 × 0.0001 = 1.001
    assert buy.stamp_duty == Decimal("0")
    assert sell.commission == Decimal("5.00")  # 9990 × 0.8/10000 = 0.7992 < 5
    assert sell.stamp_duty == Decimal("5.00")  # 9990 × 5/10000 = 4.995 → HALF_UP 5.00
    assert sell.transfer_fee == Decimal("1.00")  # 0.999 → 1.00
    expected_cash = (
        Decimal("100000")
        - Decimal("10010.00")
        - Decimal("5.00")
        - Decimal("1.00")
        + Decimal("9990.00")
        - Decimal("5.00")
        - Decimal("5.00")
        - Decimal("1.00")
    )
    assert result.snapshots[2].cash == expected_cash == Decimal("99963.00")


def test_slippage_price_is_clamped_to_daily_high_and_low():
    # 买入：open 10 × 1.001 = 10.010 > high 10.005 → 夹到 high
    bars_buy = make_bars(
        {
            D0: {SH: bar(10, 10, preclose=10)},
            D1: {SH: bar(10, 10, high=10.005, low=9.9, preclose=10)},
        }
    )
    params = zero_cost_params(initial_capital=Decimal("10000"), slippage_bp=10)
    result = run_backtest([D0, D1], bars_buy, {D0: {SH: 0.5}}, params)
    assert result.orders[0].price == Decimal("10.005")
    assert result.orders[0].gross_amount == Decimal("5002.50")

    # 卖出：open 10 × 0.999 = 9.990 < low 9.995 → 夹到 low
    portfolio = Portfolio(cash=Decimal("0"), holdings={SH: Holding(500, 500)})
    bars_sell = make_bars({D1: {SH: bar(10, 10, high=10.1, low=9.995, preclose=10)}})
    orders, _ = execute_day(
        trade_date=D1,
        bars=bars_sell,
        portfolio=portfolio,
        params=params,
        target={},
        signal_date=D0,
    )
    assert orders[0].price == Decimal("9.995")
    assert orders[0].gross_amount == Decimal("4997.50")


# ---------------------------------------------------------------------------
# 除权与复权股数不变性
# ---------------------------------------------------------------------------


def test_ten_for_ten_bonus_share_day_has_no_fake_jump():
    """10 送 10 除权日：按 spec §7.1 只缩放复权股数 ``shares_adj``，名义股数 ``shares`` 保持
    真实成交股数 5000 股不变；估值用 ``shares_adj`` 保证权益无假跳空；卖光（按名义股数委托）
    必须把持仓清空。"""
    dates = [D0, D1, D2, D3, D4]
    bars = make_bars(
        {
            D0: {SH: bar(20, 20, preclose=20, back_factor=1)},
            D1: {SH: bar(20, 20, preclose=20, back_factor=1)},
            # 10 送 10：preclose 减半、back_factor 翻倍
            D2: {SH: bar(10, 10, preclose=10, back_factor=2)},
            D3: {SH: bar(10, 10.5, preclose=10, back_factor=2)},
            D4: {SH: bar(10.5, 10.5, preclose=10.5, back_factor=2)},
        }
    )
    params = zero_cost_params(initial_capital=Decimal("100000"))
    # D3 收盘信号清仓：验证 10 送 10 之后「卖光」仍能把持仓清空
    targets = {D0: {SH: 1.0}, D2: {SH: 1.0}, D3: {}}

    result = run_backtest(dates, bars, targets, params)

    s1, s2, s3, s4 = result.snapshots[1], result.snapshots[2], result.snapshots[3], result.snapshots[4]
    assert s1.total_value == Decimal("100000")
    assert s1.positions[0].shares == Decimal("5000")
    # 除权日只缩放复权股数 shares_adj（5000 × 2 = 10000），名义股数 shares 保持 5000 不变；
    # 收盘市值按 shares_adj × close 计，10 送 10 后真实价格减半，总权益不变
    assert s2.positions[0].shares == Decimal("5000")
    assert s2.positions[0].price == Decimal("10")
    assert s2.positions[0].market_value == Decimal("100000")
    assert s2.total_value == Decimal("100000")
    ret_bonus = s2.total_value / s1.total_value - 1
    assert abs(ret_bonus - (Decimal("10") / Decimal("10") - 1)) < Decimal("1e-9")
    # 后续交易日按 preclose 收益链增长，edges 完全一致
    ret_next = s3.total_value / s2.total_value - 1
    assert abs(ret_next - (Decimal("10.5") / Decimal("10") - 1)) < Decimal("1e-9")
    assert s3.total_value == Decimal("105000")
    # 卖出按名义股数（5000 股）成交，卖光后持仓清空
    sell = result.orders[-1]
    assert sell.executed_date == D4
    assert sell.side == "sell"
    assert sell.requested_shares == Decimal("5000")
    assert sell.filled_shares == Decimal("5000")
    assert sell.price == Decimal("10.5")
    assert sell.gross_amount == Decimal("52500")
    assert s4.positions == ()
    assert s4.cash == Decimal("52500")
    # 除权日与送转后的调仓日都没有触发交易，仅有 D1 建仓与 D4 清仓
    assert [o.executed_date for o in result.orders] == [D1, D4]


def test_cash_dividend_equivalent_jump_keeps_return_chain_and_trades_use_real_prices():
    """现金分红等价跳变：按 spec §7.1 只缩放复权股数 ``shares_adj``（10000→12500），
    名义股数 ``shares`` 保持 10000 股；除权日收益仍等于 ``close/preclose − 1``；之后卖出按
    真实价与名义股数成交，卖光即清仓（复权份额残差随持仓了结）。"""
    dates = [D0, D1, D2, D3]
    bars = make_bars(
        {
            D0: {SH: bar(10, 10, preclose=10, back_factor=1)},
            D1: {SH: bar(10, 10, preclose=10, back_factor=1)},
            # 现金分红 2 元等价跳变：preclose 8、收盘 8.8（+10%），back_factor = 1.25
            D2: {SH: bar(8.8, 8.8, preclose=8, back_factor=1.25)},
            D3: {SH: bar(11, 11, preclose=8.8, back_factor=1.25)},
        }
    )
    params = zero_cost_params(initial_capital=Decimal("100000"))
    targets = {D0: {SH: 1.0}, D2: {}}

    result = run_backtest(dates, bars, targets, params)

    s1, s2, s3 = result.snapshots[1], result.snapshots[2], result.snapshots[3]
    assert s1.positions[0].shares == Decimal("10000")
    assert s1.total_value == Decimal("100000")
    # 除权日只缩放 shares_adj（10000 × 1.25 = 12500 等效股数），名义股数保持 10000；
    # 收盘市值按 shares_adj × close 计，按 preclose 链增长 10%，无假跳空
    assert s2.positions[0].shares == Decimal("10000")
    assert s2.positions[0].market_value == Decimal("110000")
    assert s2.total_value == Decimal("110000")
    ret_dividend = s2.total_value / s1.total_value - 1
    assert abs(ret_dividend - (Decimal("8.8") / Decimal("8") - 1)) < Decimal("1e-9")
    # 除权后卖出仍按真实价格与名义股数成交，卖光后持仓清空
    sell = result.orders[-1]
    assert sell.executed_date == D3
    assert sell.side == "sell"
    assert sell.filled_shares == Decimal("10000")
    assert sell.price == Decimal("11")
    assert sell.gross_amount == Decimal("110000")
    assert s3.cash == Decimal("110000")
    assert s3.total_value == Decimal("110000")
    assert s3.positions == ()


# ---------------------------------------------------------------------------
# ST 强制清仓状态机
# ---------------------------------------------------------------------------


def test_st_forced_exit_defers_on_limit_down_blocks_buyback_and_reenters_later():
    other = SZ
    dates = [D0, D1, D2, D3, D4]
    bars = make_bars(
        {
            D0: {SH: bar(10, 10, preclose=10), other: bar(10, 10, preclose=10)},
            # D1 收盘 SH 变 ST：当日正常建仓后触发强平集合
            D1: {SH: bar(10, 10, preclose=10, is_st=1), other: bar(10, 10, preclose=10)},
            # D2 开盘跌停：强平卖单被拒，继续留在集合
            D2: {SH: bar(9.0, 9.0, preclose=10, is_st=1), other: bar(10, 10, preclose=10)},
            # D3 非跌停：强平成交；当天恰逢正常调仓信号仍含 SH，但被压制为 0、不得买回
            # D3 已不再是 ST：彻底退出且重新非 ST 后，D3 收盘的调仓信号才允许重新入选
            D3: {SH: bar(9.0, 9.0, preclose=9.0, is_st=0), other: bar(10, 10, preclose=10)},
            # D4 SH 已退出且不再 ST：后续正常调仓信号才允许重新买入
            D4: {SH: bar(9.0, 9.0, preclose=9.0, is_st=0), other: bar(10, 10, preclose=10)},
        }
    )
    params = zero_cost_params(initial_capital=Decimal("100000"))
    targets = {
        D0: {SH: 0.5, other: 0.5},
        D2: {SH: 0.5, other: 0.5},
        D3: {SH: 0.5, other: 0.5},
    }

    result = run_backtest(dates, bars, targets, params)

    by_day = {}
    for order in result.orders:
        by_day.setdefault(order.executed_date, []).append(order)

    # D1：正常建仓，无强平单
    assert [(o.code, o.side, o.force_sell) for o in by_day[D1]] == [
        (SH, "buy", False),
        (other, "buy", False),
    ]

    # D2：非调仓日仍挂 SH 强平卖单，跌停被拒
    day2 = by_day[D2]
    assert len(day2) == 1
    forced_reject = day2[0]
    assert forced_reject.code == SH
    assert forced_reject.side == "sell"
    assert forced_reject.force_sell is True
    assert forced_reject.created_date == D1
    assert forced_reject.status == "rejected"
    assert forced_reject.reason == "limit_down"
    assert forced_reject.target_weight == Decimal("0")
    assert result.snapshots[2].positions[0].shares == Decimal("5000")

    # D3：强平卖单成交（force_sell=1）；正常调仓目标中的 SH 被压制为 0，不产生任何 SH 买单
    day3 = by_day[D3]
    forced_fill = [o for o in day3 if o.code == SH]
    assert len(forced_fill) == 1
    assert forced_fill[0].force_sell is True
    assert forced_fill[0].side == "sell"
    assert forced_fill[0].status == "filled"
    assert forced_fill[0].filled_shares == Decimal("5000")
    assert forced_fill[0].gross_amount == Decimal("45000")
    assert forced_fill[0].created_date == D2
    assert forced_fill[0].target_weight == Decimal("0")
    assert all(not (o.code == SH and o.side == "buy") for o in day3)
    # 其余票因超配略有减配（200 股），现金与持仓随之变化
    other_sell = [o for o in day3 if o.code == other]
    assert len(other_sell) == 1 and other_sell[0].side == "sell"
    assert other_sell[0].filled_shares == Decimal("200")
    snap3 = result.snapshots[3]
    assert [p.code for p in snap3.positions] == [other]
    assert snap3.positions[0].shares == Decimal("4800")
    assert snap3.cash == Decimal("47000")

    # D4：强平集合已清空且不再 ST，正常调仓信号允许重新买入 SH
    day4 = by_day[D4]
    sh_buy = [o for o in day4 if o.code == SH]
    assert len(sh_buy) == 1
    assert sh_buy[0].side == "buy"
    assert sh_buy[0].force_sell is False
    assert sh_buy[0].created_date == D3
    assert sh_buy[0].status == "filled"
    assert sh_buy[0].target_weight == Decimal("0.5")


def test_st_forced_exit_blocks_reentry_while_still_st_and_allows_after_st_lifted():
    dates = [D0, D1, D2, D3, D4, D5]
    bars = make_bars(
        {
            D0: {SH: bar(10, 10, preclose=10)},
            # D1 收盘变 ST：触发强制清仓集合
            D1: {SH: bar(10, 10, preclose=10, is_st=1)},
            # D2 强平成交；当日仍 ST → 彻底退出后继续禁止买回
            D2: {SH: bar(10, 10, preclose=10, is_st=1)},
            # D3 仍 ST：D2 收盘的调仓信号不得买回
            D3: {SH: bar(10, 10, preclose=10, is_st=1)},
            # D4 ST 解除（D4 收盘才观察到非 ST）：D3 收盘的信号仍不得买回
            D4: {SH: bar(10, 10, preclose=10, is_st=0)},
            # D5 才允许按 D4 收盘的调仓信号重新买入
            D5: {SH: bar(10, 10, preclose=10, is_st=0)},
        }
    )
    params = zero_cost_params(initial_capital=Decimal("100000"))
    targets = {
        D0: {SH: 1.0},
        D2: {SH: 1.0},
        D3: {SH: 1.0},
        D4: {SH: 1.0},
    }

    result = run_backtest(dates, bars, targets, params)

    buys = [o for o in result.orders if o.code == SH and o.side == "buy"]
    sells = [o for o in result.orders if o.code == SH and o.side == "sell"]
    assert [(o.executed_date, o.status, o.force_sell) for o in sells] == [
        (D2, "filled", True),
    ]
    assert [(o.executed_date, o.status, o.force_sell) for o in buys] == [
        (D1, "filled", False),
        (D5, "filled", False),
    ]
    assert buys[1].created_date == D4
    # D3（仍 ST）与 D4（尚未观察到非 ST 收盘）都没有买回 SH 的委托
    assert all(o.executed_date not in (D3, D4) for o in buys)


def test_st_forced_exit_retries_every_day_until_cleared():
    dates = [D0, D1, D2, D3, D4]
    bars = make_bars(
        {
            D0: {SH: bar(10, 10, preclose=10)},
            D1: {SH: bar(10, 10, preclose=10, is_st=1)},
            D2: {SH: bar(9.0, 9.0, preclose=10, is_st=1)},  # 跌停
            D3: {SH: bar(10, 10, preclose=9.0, tradestatus=0, is_st=1)},  # 停牌
            D4: {SH: bar(10, 10, preclose=10, is_st=1)},
        }
    )
    result = run_backtest(dates, bars, {D0: {SH: 1.0}}, zero_cost_params(initial_capital=Decimal("10000")))

    sells = [o for o in result.orders if o.side == "sell"]
    assert [(o.executed_date, o.status, o.reason, o.force_sell) for o in sells] == [
        (D2, "rejected", "limit_down", True),
        (D3, "rejected", "suspended", True),
        (D4, "filled", None, True),
    ]
    assert [o.created_date for o in sells] == [D1, D2, D3]
    assert result.snapshots[4].positions == ()
    assert result.snapshots[4].cash == Decimal("10000")


# ---------------------------------------------------------------------------
# 调仓细节：减配整手、现金缩放区分原因、未成交不挪用
# ---------------------------------------------------------------------------


def test_overweight_partial_reduction_sells_excess_in_lots():
    dates = [D0, D1, D2]
    bars = make_bars(
        {
            D0: {SH: bar(10, 10, preclose=10)},
            D1: {SH: bar(10, 10, preclose=10)},
            D2: {SH: bar(10, 10, preclose=10)},
        }
    )
    params = zero_cost_params(initial_capital=Decimal("100000"))

    result = run_backtest(dates, bars, {D0: {SH: 1.0}, D1: {SH: 0.5}}, params)

    sell = result.orders[-1]
    assert sell.side == "sell"
    assert sell.executed_date == D2
    assert sell.requested_shares == Decimal("5000")
    assert sell.filled_shares == Decimal("5000")
    assert sell.target_weight == Decimal("0.5")
    snap = result.snapshots[2]
    assert snap.positions[0].shares == Decimal("5000")
    assert snap.cash == Decimal("50000")
    assert snap.total_value == Decimal("100000")


def test_overweight_below_one_lot_is_not_traded():
    dates = [D0, D1, D2]
    bars = make_bars(
        {
            D0: {SH: bar(10, 10, preclose=10)},
            D1: {SH: bar(10, 10, preclose=10)},
            D2: {SH: bar(10, 10, preclose=10)},
        }
    )
    params = zero_cost_params(initial_capital=Decimal("100000"))

    result = run_backtest(dates, bars, {D0: {SH: 1.0}, D1: {SH: 0.995}}, params)

    # 超出市值 500 元 = 50 股，不足一手 → 不生成委托
    assert [o.executed_date for o in result.orders] == [D1]
    assert result.snapshots[2].positions[0].shares == Decimal("10000")


def test_scaled_buy_below_one_lot_is_insufficient_cash_and_not_reallocated():
    dates = [D0, D1]
    bars = make_bars(
        {
            D0: {SH: bar(10, 10, preclose=10), SZ: bar(10, 10, preclose=10)},
            D1: {SH: bar(10, 10, preclose=10), SZ: bar(10, 10, preclose=10)},
        }
    )
    params = zero_cost_params(initial_capital=Decimal("10000"))

    # 计划 1000（SH，恰好一手）+ 10000（SZ）= 11000 > 现金 10000
    # 缩放 10000/11000 后：SH 909.09 元 → 90 股（不足一手，现金不足），SZ 9090.9 元 → 900 股
    result = run_backtest(dates, bars, {D0: {SH: 0.1, SZ: 1.0}}, params)

    by_code = {o.code: o for o in result.orders}
    assert by_code[SH].status == "rejected"
    assert by_code[SH].reason == "insufficient_cash"
    assert by_code[SH].requested_shares == Decimal("90")
    assert by_code[SZ].status == "filled"
    assert by_code[SZ].filled_shares == Decimal("900")
    snap = result.snapshots[1]
    # 剩余 1000 元现金留在账上，不因 SH 未买成而追加给 SZ
    assert snap.cash == Decimal("1000")
    assert snap.positions[0].code == SZ
    assert snap.positions[0].shares == Decimal("900")


def test_invalid_preclose_rejects_buy_and_sell_conservatively():
    bars = make_bars(
        {
            D0: {SH: bar(10, 10, preclose=10)},
            D1: {SH: bar(10, 10, preclose=0)},
        }
    )
    params = zero_cost_params(initial_capital=Decimal("10000"))
    result = run_backtest([D0, D1], bars, {D0: {SH: 0.5}}, params)
    assert result.orders[0].status == "rejected"
    assert result.orders[0].reason == "invalid_preclose"

    portfolio = Portfolio(cash=Decimal("0"), holdings={SH: Holding(500, 500)})
    orders, snap = execute_day(
        trade_date=D1,
        bars=make_bars({D1: {SH: bar(10, 10, preclose=0)}}),
        portfolio=portfolio,
        params=params,
        target={},
        signal_date=D0,
    )
    assert orders[0].status == "rejected"
    assert orders[0].reason == "invalid_preclose"
    assert snap.positions[0].shares == Decimal("500")


# ---------------------------------------------------------------------------
# 确定性与输入校验
# ---------------------------------------------------------------------------


def test_orders_and_positions_are_deterministically_sorted_by_code():
    dates = [D0, D1]
    bars = make_bars(
        {
            D0: {SH: bar(10, 10, preclose=10), SZ: bar(10, 10, preclose=10)},
            D1: {SH: bar(10, 10, preclose=10), SZ: bar(10, 10, preclose=10)},
        }
    )
    params = zero_cost_params(initial_capital=Decimal("10000"))

    result = run_backtest(dates, bars, {D0: {SZ: 0.5, SH: 0.5}}, params)

    assert [o.code for o in result.orders] == [SH, SZ]
    assert [p.code for p in result.snapshots[1].positions] == [SH, SZ]
    # 两只票各计划 5000 元，合计恰好等于现金，不触发缩放
    assert [o.filled_shares for o in result.orders] == [Decimal("500"), Decimal("500")]
    assert result.snapshots[1].cash == Decimal("0")


def test_input_validation_for_dates_weights_and_duplicate_execution_dates():
    bars = make_bars({D0: {SH: bar(10, 10, preclose=10)}})
    with pytest.raises(ValueError):
        run_backtest([], bars, {})
    with pytest.raises(ValueError):
        run_backtest([D1, D0], bars, {})
    with pytest.raises(ValueError):
        run_backtest([D0, D0], bars, {})
    with pytest.raises(ValueError):
        run_backtest([D0, D1], bars, {D0: {SH: -0.1}})
    with pytest.raises(ValueError):
        run_backtest([D0, D1], bars, {"2026-01-03": {SH: 0.5}, "2026-01-04": {SH: 0.5}})
    with pytest.raises(ValueError):
        TradingParams(execution_price="vwap")


def test_capacity_partial_does_not_reallocate_leftover_cash_to_other_buys():
    dates = [D0, D1]
    bars = make_bars(
        {
            D0: {SH: bar(10, 10, preclose=10), SZ: bar(10, 10, preclose=10)},
            D1: {
                SH: bar(10, 10, preclose=10, volume=1000),  # 10% → 100 股上限
                SZ: bar(10, 10, preclose=10),
            },
        }
    )
    params = zero_cost_params(initial_capital=Decimal("10000"))

    result = run_backtest(dates, bars, {D0: {SH: 0.5, SZ: 0.5}}, params)

    by_code = {o.code: o for o in result.orders}
    assert by_code[SH].requested_shares == Decimal("500")
    assert by_code[SH].filled_shares == Decimal("100")
    assert by_code[SH].status == "partial"
    assert by_code[SH].reason == "capacity_limit"
    assert by_code[SZ].requested_shares == Decimal("500")
    assert by_code[SZ].filled_shares == Decimal("500")
    assert by_code[SZ].status == "filled"
    snap = result.snapshots[1]
    # SH 截断少买的 4000 元留在现金，不追加给 SZ
    assert snap.cash == Decimal("4000")
    assert snap.market_value == Decimal("6000")
    assert snap.total_value == Decimal("10000")


def test_full_investment_scales_planned_buys_by_cash_including_estimated_fees():
    dates = [D0, D1]
    bars = make_bars(
        {
            D0: {SH: bar(10, 10, preclose=10)},
            D1: {SH: bar(10, 10, high=11, low=9.5, preclose=10)},
        }
    )

    result = run_backtest(dates, bars, {D0: {SH: 1.0}})

    order = result.orders[0]
    # 计划 100000，估算买入费用 100000 × 0.8/10000 = 8 → 100008 > 现金 100000
    # 缩放 100000/100008 后 99992.0006 元 / 10 = 9999.2 股 → 9900 股
    assert order.requested_shares == Decimal("9900")
    assert order.filled_shares == Decimal("9900")
    assert order.price == Decimal("10.010")
    assert order.gross_amount == Decimal("99099.00")
    assert order.commission == Decimal("7.93")  # 99099 × 0.8/10000 = 7.92792 → 7.93
    assert result.snapshots[1].cash == Decimal("893.07")


def test_intraday_touch_of_limit_does_not_block_open_price_fill():
    dates = [D0, D1]
    bars = make_bars(
        {
            D0: {SH: bar(10, 10, preclose=10)},
            # 开盘平开，盘中触及涨停（最高 11 元）——仍可按开盘价成交
            D1: {SH: bar(10, 11, low=10, preclose=10)},
        }
    )
    params = zero_cost_params(initial_capital=Decimal("10000"))

    result = run_backtest(dates, bars, {D0: {SH: 0.5}}, params)

    order = result.orders[0]
    assert order.status == "filled"
    assert order.price == Decimal("10")
    assert order.filled_shares == Decimal("500")
