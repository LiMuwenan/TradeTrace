# -*- coding: utf-8 -*-
"""回测执行核心：撮合经纪与账户账本（纯计算，不读库、不触网）。

输入：按日期升序的区间交易日列表、逐标的日线（含已对齐复权因子 ``back_factor``）、
目标持仓表 ``{信号日: {code: 目标权重}}`` 与交易模拟参数。
输出：逐日收盘快照、订单明细与期末未执行信号数。

口径（spec §7，05 号票）：
- 信号日 t 收盘算出的目标只在 t 之后第一个库内交易日 t+1 执行，绝不当日收盘成交；
- 每日先卖后买；买单按目标市值缺口计划，现金不足时一次性按比例缩放，缩放后整手向下取整，
  某只票未买成/少买的剩余现金当日不再挪用给其他票；
- 双轨股数：``shares`` 与 ``shares_adj`` 每日开盘前同步按 ``bf_t / bf_{t-1}`` 比例缩放
  （现金分红送转按再投资近似，两轨始终同步，保证除权日总权益无假跳空、成交仍按真实价计），
  收盘市值 ``MV = shares_adj × close``；买入同时加 ``q``，卖出同时减 ``q``；
- 金额、价格、费用全部用 ``Decimal``，费用各项分别四舍五入到 0.01 元（HALF_UP）再相加。
"""
from __future__ import annotations

import bisect
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation, ROUND_FLOOR, ROUND_HALF_UP
from typing import Mapping, Sequence

from app.services.limit_rules import LIMIT_BJ, LIMIT_GROWTH, LIMIT_MAIN, LIMIT_TOLERANCE

_ZERO = Decimal("0")
_CENT = Decimal("0.01")
_HUNDRED = Decimal("100")
_BP = Decimal("10000")

# 涨跌停阈值：板块限幅（百分数）换成小数，容差 0.05 个百分点 → 0.0005，与筛选同源
_LIMIT_MAIN = Decimal(str(LIMIT_MAIN)) / Decimal("100")
_LIMIT_GROWTH = Decimal(str(LIMIT_GROWTH)) / Decimal("100")
_LIMIT_BJ = Decimal(str(LIMIT_BJ)) / Decimal("100")
_LIMIT_TOL = Decimal(str(LIMIT_TOLERANCE)) / Decimal("100")

SIDE_BUY = "buy"
SIDE_SELL = "sell"

STATUS_FILLED = "filled"
STATUS_PARTIAL = "partial"
STATUS_REJECTED = "rejected"

REASON_LIMIT_UP = "limit_up"
REASON_LIMIT_DOWN = "limit_down"
REASON_SUSPENDED = "suspended"
REASON_T_PLUS_ONE = "t_plus_one"
REASON_CAPACITY_LIMIT = "capacity_limit"
REASON_INSUFFICIENT_CASH = "insufficient_cash"
REASON_LOT_ROUNDING = "lot_rounding"
REASON_INVALID_PRECLOSE = "invalid_preclose"


# ---------------------------------------------------------------------------
# 数值归一工具
# ---------------------------------------------------------------------------


def _dec(value) -> Decimal:
    """把 int / float / str / Decimal 归一成 Decimal；非法值抛 ValueError。"""
    if isinstance(value, Decimal):
        result = value
    else:
        try:
            result = Decimal(str(value))
        except (InvalidOperation, ValueError) as exc:
            raise ValueError(f"无法解析为数值: {value!r}") from exc
    if not result.is_finite():
        raise ValueError(f"数值必须有限: {value!r}")
    return result


def _dec_opt(value) -> Decimal | None:
    """可为空的数值字段：None / 空串 / NaN / 无穷返回 None。"""
    if value is None:
        return None
    if isinstance(value, str) and not value.strip():
        return None
    try:
        result = value if isinstance(value, Decimal) else Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return result if result.is_finite() else None


def _flag(value) -> bool:
    """把 0/1、布尔、数值或字符串标记归一成 bool；缺失或 NaN 视为 False。"""
    if value is None:
        return False
    if isinstance(value, bool):
        return value
    number = _dec_opt(value)
    return bool(number is not None and number != 0)


def _money(value: Decimal) -> Decimal:
    """金额按分四舍五入（HALF_UP）。"""
    return value.quantize(_CENT, rounding=ROUND_HALF_UP)


def _limit_pct(code: str) -> Decimal:
    """按代码前缀取涨跌停限幅：``sh.68`` / ``sz.30`` 为 20%，北交所 30%，其余 10%。"""
    if code.startswith("bj."):
        return _LIMIT_BJ
    if code.startswith(("sh.68", "sz.30")):
        return _LIMIT_GROWTH
    return _LIMIT_MAIN


# ---------------------------------------------------------------------------
# 输入结构
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TradingParams:
    """交易模拟参数（费率单位为 bp，即万分之一；默认值按 spec 写死）。"""

    initial_capital: Decimal = Decimal("100000")
    execution_price: str = "open"
    commission_bp: Decimal = Decimal("0.8")
    min_commission: Decimal = Decimal("0")
    transfer_fee_bp: Decimal = Decimal("0")
    stamp_duty_sell_bp: Decimal = Decimal("5")
    slippage_bp: Decimal = Decimal("10")
    volume_participation_cap: Decimal = Decimal("0.10")

    def __post_init__(self) -> None:
        for name in (
            "initial_capital",
            "commission_bp",
            "min_commission",
            "transfer_fee_bp",
            "stamp_duty_sell_bp",
            "slippage_bp",
            "volume_participation_cap",
        ):
            object.__setattr__(self, name, _dec(getattr(self, name)))
        if self.execution_price not in ("open", "close"):
            raise ValueError(f"execution_price 只能是 open 或 close: {self.execution_price!r}")
        if self.initial_capital <= 0:
            raise ValueError("initial_capital 必须大于 0")
        for name in (
            "commission_bp",
            "min_commission",
            "transfer_fee_bp",
            "stamp_duty_sell_bp",
            "slippage_bp",
        ):
            if getattr(self, name) < 0:
                raise ValueError(f"{name} 不能为负数")
        if self.slippage_bp >= _BP:
            raise ValueError("slippage_bp 必须小于 10000")
        if self.volume_participation_cap <= 0:
            raise ValueError("volume_participation_cap 必须大于 0")


@dataclass(frozen=True)
class DailyBar:
    """单个标的在单个交易日的日线（复权因子为已对齐后的重算值）。

    停牌日可带 ``tradestatus=0`` 或 ``volume=0``，也可整行缺失；缺失价字段允许为 None。
    """

    open: Decimal | None
    high: Decimal | None
    low: Decimal | None
    close: Decimal | None
    preclose: Decimal | None
    volume: Decimal | None
    tradestatus: int = 1
    is_st: bool = False
    back_factor: Decimal = Decimal("1")

    def __post_init__(self) -> None:
        for name in ("open", "high", "low", "close", "preclose", "volume"):
            object.__setattr__(self, name, _dec_opt(getattr(self, name)))
        status = _dec_opt(self.tradestatus)
        object.__setattr__(self, "tradestatus", int(status) if status is not None else 0)
        object.__setattr__(self, "is_st", _flag(self.is_st))
        back_factor = _dec_opt(self.back_factor)
        if back_factor is None or back_factor <= 0:
            raise ValueError(f"back_factor 必须为正数: {self.back_factor!r}")
        object.__setattr__(self, "back_factor", back_factor)


@dataclass
class Holding:
    """单个标的的持仓状态。

    ``shares`` 与 ``shares_adj`` 为双轨股数：买入/卖出同步增减，除权日同步按复权因子比例缩放
    （现金分红送转按再投资近似），两者保持 1:1；``shares`` 用于整手与容量约束，
    ``shares_adj`` 用于收盘市值估值。
    ``sellable_shares`` 为当日开盘前已持有的可卖股数（T+1）：引擎在收盘后把它更新为
    当日收盘持仓股数（即次日开盘可卖）；显式给 0 表示当日买入股数尚不可卖，None 视为
    开盘全部持仓可卖（低层调用兼容口径）。
    """

    shares: Decimal
    shares_adj: Decimal
    sellable_shares: Decimal | None = None
    last_back_factor: Decimal | None = None

    def __post_init__(self) -> None:
        self.shares = _dec(self.shares)
        self.shares_adj = _dec(self.shares_adj)
        self.sellable_shares = None if self.sellable_shares is None else _dec(self.sellable_shares)
        self.last_back_factor = None if self.last_back_factor is None else _dec(self.last_back_factor)


@dataclass
class Portfolio:
    """账户状态：现金、持仓、ST 强平集合、退市后禁买集合与最近有效收盘价缓存。

    ``forced_exit_codes`` 是仍持仓、必须强制清仓的 ST 标的；
    ``reentry_blocked_codes`` 是已强平退出但退出当日仍为 ST 的标的：在某个交易日收盘
    观察到不再 ST 之前禁止任何调仓买单买回（spec §7.6）。
    """

    cash: Decimal = Decimal("100000")
    holdings: dict[str, Holding] = field(default_factory=dict)
    forced_exit_codes: set[str] = field(default_factory=set)
    last_close: dict[str, Decimal] = field(default_factory=dict)
    reentry_blocked_codes: set[str] = field(default_factory=set)

    def __post_init__(self) -> None:
        self.cash = _dec(self.cash)


# ---------------------------------------------------------------------------
# 输出结构
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PositionSnapshot:
    """收盘时单个持仓的明细。"""

    code: str
    shares: Decimal
    price: Decimal
    market_value: Decimal
    weight: Decimal


@dataclass(frozen=True)
class DailySnapshot:
    """单个交易日收盘快照。"""

    date: str
    total_value: Decimal
    cash: Decimal
    market_value: Decimal
    position_count: int
    positions: tuple[PositionSnapshot, ...]


@dataclass(frozen=True)
class OrderRecord:
    """一笔主动买卖委托（仅 ``requested_shares > 0`` 的委托）。"""

    created_date: str
    executed_date: str
    code: str
    side: str
    requested_shares: Decimal
    filled_shares: Decimal
    price: Decimal | None
    gross_amount: Decimal
    commission: Decimal
    stamp_duty: Decimal
    transfer_fee: Decimal
    status: str
    reason: str | None
    target_weight: Decimal
    force_sell: bool


@dataclass(frozen=True)
class BacktestResult:
    """一次回测执行结果。"""

    snapshots: tuple[DailySnapshot, ...]
    orders: tuple[OrderRecord, ...]
    unexecuted_signals_count: int


# ---------------------------------------------------------------------------
# 价格与费用
# ---------------------------------------------------------------------------


def _exec_base(bar: DailyBar, execution_price: str) -> Decimal | None:
    """取成交基准价（open 或 close）；无效返回 None。"""
    price = bar.open if execution_price == "open" else bar.close
    if price is None or price <= 0:
        return None
    return price


def _fill_price(base: Decimal, bar: DailyBar, side: str, slippage_bp: Decimal) -> Decimal:
    """滑点后成交价，再夹在当日 [low, high] 之间。"""
    rate = slippage_bp / _BP
    price = base * (1 + rate) if side == SIDE_BUY else base * (1 - rate)
    if bar.low is not None and price < bar.low:
        price = bar.low
    if bar.high is not None and price > bar.high:
        price = bar.high
    return price


def _fees(side: str, turnover: Decimal, params: TradingParams) -> tuple[Decimal, Decimal, Decimal]:
    """按订单成交额一次计算（佣金, 印花税, 过户费），各项分别四舍五入到分。"""
    if turnover <= 0:
        return _ZERO, _ZERO, _ZERO
    commission = _money(max(turnover * params.commission_bp / _BP, params.min_commission))
    stamp = _money(turnover * params.stamp_duty_sell_bp / _BP) if side == SIDE_SELL else _ZERO
    transfer = _money(turnover * params.transfer_fee_bp / _BP)
    return commission, stamp, transfer


def _capacity_shares(volume: Decimal, cap: Decimal) -> Decimal:
    """单笔成交容量上限：当日成交量 × 参与率，向下取整到 100 股整手。"""
    raw = (volume * cap).to_integral_value(rounding=ROUND_FLOOR)
    return (raw / _HUNDRED).to_integral_value(rounding=ROUND_FLOOR) * _HUNDRED


def _floor_lots(shares: Decimal) -> Decimal:
    """向下取整到 100 股整手。"""
    return (shares / _HUNDRED).to_integral_value(rounding=ROUND_FLOOR) * _HUNDRED


def _buy_cost(shares: Decimal, price: Decimal, params: TradingParams) -> Decimal:
    """按成交价买入 ``shares`` 股的实际现金支出（成交额 + 三项费用）。"""
    turnover = _money(price * shares)
    commission, stamp, transfer = _fees(SIDE_BUY, turnover, params)
    return turnover + commission + stamp + transfer


def _affordable_lots(requested: Decimal, price: Decimal, cash: Decimal, params: TradingParams) -> Decimal:
    """在现金上限内可买的最大整手股数（≤ requested）。"""
    if requested <= 0 or cash <= 0:
        return _ZERO
    est_rate = (params.commission_bp + params.transfer_fee_bp) / _BP
    unit = price * _HUNDRED * (1 + est_rate)
    if unit > 0:
        est_lots = (cash / unit).to_integral_value(rounding=ROUND_FLOOR)
        candidate = (est_lots + 1) * _HUNDRED
    else:
        candidate = requested
    qty = min(requested, candidate)
    qty = _floor_lots(qty)
    while qty > 0 and _buy_cost(qty, price, params) > cash:
        qty -= _HUNDRED
    while qty + _HUNDRED <= requested and _buy_cost(qty + _HUNDRED, price, params) <= cash:
        qty += _HUNDRED
    return qty


# ---------------------------------------------------------------------------
# 单日执行
# ---------------------------------------------------------------------------


def _prior_close(series: Mapping[str, DailyBar], trade_date: str) -> Decimal | None:
    """当日无行情时，取此前最近一根有效收盘价（仅用于被拒单的委托股数估算与估值）。"""
    best_date: str | None = None
    best: Decimal | None = None
    for date, bar in series.items():
        if date >= trade_date:
            continue
        if bar.close is None or bar.close <= 0:
            continue
        if best_date is None or date > best_date:
            best_date = date
            best = bar.close
    return best


def _reference_price(
    code: str,
    trade_date: str,
    bars: Mapping[str, Mapping[str, DailyBar]],
    portfolio: Portfolio,
    params: TradingParams,
) -> Decimal | None:
    """估值与计划股数用的参考价：成交基准价 → 收盘价 → 最近有效收盘价 → 前一根收盘价。"""
    series = bars.get(code)
    bar = series.get(trade_date) if series is not None else None
    if bar is not None:
        base = _exec_base(bar, params.execution_price)
        if base is not None:
            return base
        if bar.close is not None and bar.close > 0:
            return bar.close
    last = portfolio.last_close.get(code)
    if last is not None and last > 0:
        return last
    if series is not None:
        return _prior_close(series, trade_date)
    return None


def _make_order(
    *,
    created_date: str,
    executed_date: str,
    code: str,
    side: str,
    requested_shares: Decimal,
    filled_shares: Decimal = _ZERO,
    price: Decimal | None = None,
    gross_amount: Decimal = _ZERO,
    commission: Decimal = _ZERO,
    stamp_duty: Decimal = _ZERO,
    transfer_fee: Decimal = _ZERO,
    status: str = STATUS_REJECTED,
    reason: str | None = None,
    target_weight: Decimal = _ZERO,
    force_sell: bool = False,
) -> OrderRecord:
    return OrderRecord(
        created_date=created_date,
        executed_date=executed_date,
        code=code,
        side=side,
        requested_shares=requested_shares,
        filled_shares=filled_shares,
        price=price,
        gross_amount=gross_amount,
        commission=commission,
        stamp_duty=stamp_duty,
        transfer_fee=transfer_fee,
        status=status,
        reason=reason,
        target_weight=target_weight,
        force_sell=force_sell,
    )


def _execute_sell(
    *,
    code: str,
    requested: Decimal,
    target_weight: Decimal,
    force_sell: bool,
    created_date: str,
    trade_date: str,
    bars: Mapping[str, Mapping[str, DailyBar]],
    portfolio: Portfolio,
    params: TradingParams,
) -> OrderRecord:
    """撮合一笔卖单：停牌 → 基准价/昨收 → 跌停 → T+1 → 容量 → 成交。"""
    holding = portfolio.holdings[code]
    bar = bars.get(code, {}).get(trade_date)

    def rejected(reason: str) -> OrderRecord:
        return _make_order(
            created_date=created_date,
            executed_date=trade_date,
            code=code,
            side=SIDE_SELL,
            requested_shares=requested,
            reason=reason,
            target_weight=target_weight,
            force_sell=force_sell,
        )

    if bar is None or bar.tradestatus != 1 or bar.volume is None or bar.volume <= 0:
        return rejected(REASON_SUSPENDED)
    base = _exec_base(bar, params.execution_price)
    if base is None:
        return rejected(REASON_SUSPENDED)
    if bar.preclose is None or bar.preclose <= 0:
        return rejected(REASON_INVALID_PRECLOSE)
    chg = base / bar.preclose - 1
    if chg <= -(_limit_pct(code) - _LIMIT_TOL):
        return rejected(REASON_LIMIT_DOWN)

    sellable = holding.sellable_shares if holding.sellable_shares is not None else holding.shares
    qty = min(requested, sellable, holding.shares)
    if qty <= 0:
        return rejected(REASON_T_PLUS_ONE)
    t1_truncated = qty < requested

    cap_shares = _capacity_shares(bar.volume, params.volume_participation_cap)
    capacity_truncated = False
    if qty > cap_shares:
        qty = cap_shares
        capacity_truncated = True
        if qty <= 0:
            return rejected(REASON_CAPACITY_LIMIT)

    fill_price = _fill_price(base, bar, SIDE_SELL, params.slippage_bp)
    turnover = _money(fill_price * qty)
    commission, stamp, transfer = _fees(SIDE_SELL, turnover, params)
    status = STATUS_FILLED if qty == requested else STATUS_PARTIAL
    reason: str | None = None
    if qty < requested:
        reason = REASON_CAPACITY_LIMIT if capacity_truncated else REASON_T_PLUS_ONE

    holding.shares -= qty
    holding.shares_adj -= qty
    if holding.sellable_shares is not None:
        holding.sellable_shares = max(_ZERO, holding.sellable_shares - qty)
    portfolio.cash += turnover - commission - stamp - transfer
    if holding.shares <= 0:
        del portfolio.holdings[code]
        portfolio.forced_exit_codes.discard(code)

    return _make_order(
        created_date=created_date,
        executed_date=trade_date,
        code=code,
        side=SIDE_SELL,
        requested_shares=requested,
        filled_shares=qty,
        price=fill_price,
        gross_amount=turnover,
        commission=commission,
        stamp_duty=stamp,
        transfer_fee=transfer,
        status=status,
        reason=reason,
        target_weight=target_weight,
        force_sell=force_sell,
    )


def _execute_buy(
    *,
    code: str,
    requested: Decimal,
    target_weight: Decimal,
    created_date: str,
    trade_date: str,
    bars: Mapping[str, Mapping[str, DailyBar]],
    portfolio: Portfolio,
    params: TradingParams,
) -> OrderRecord:
    """撮合一笔买单：停牌 → 基准价/昨收 → 涨停 → 容量 → 现金可负担 → 成交。"""
    bar = bars.get(code, {}).get(trade_date)

    def rejected(reason: str) -> OrderRecord:
        return _make_order(
            created_date=created_date,
            executed_date=trade_date,
            code=code,
            side=SIDE_BUY,
            requested_shares=requested,
            reason=reason,
            target_weight=target_weight,
        )

    if bar is None or bar.tradestatus != 1 or bar.volume is None or bar.volume <= 0:
        return rejected(REASON_SUSPENDED)
    base = _exec_base(bar, params.execution_price)
    if base is None:
        return rejected(REASON_SUSPENDED)
    if bar.preclose is None or bar.preclose <= 0:
        return rejected(REASON_INVALID_PRECLOSE)
    chg = base / bar.preclose - 1
    if chg >= _limit_pct(code) - _LIMIT_TOL:
        return rejected(REASON_LIMIT_UP)

    fill_price = _fill_price(base, bar, SIDE_BUY, params.slippage_bp)
    qty = requested
    capacity_truncated = False
    cap_shares = _capacity_shares(bar.volume, params.volume_participation_cap)
    if qty > cap_shares:
        qty = cap_shares
        capacity_truncated = True
        if qty <= 0:
            return rejected(REASON_CAPACITY_LIMIT)

    qty = _affordable_lots(qty, fill_price, portfolio.cash, params)
    if qty <= 0:
        return rejected(REASON_CAPACITY_LIMIT if capacity_truncated else REASON_INSUFFICIENT_CASH)

    turnover = _money(fill_price * qty)
    commission, stamp, transfer = _fees(SIDE_BUY, turnover, params)
    portfolio.cash -= turnover + commission + stamp + transfer
    holding = portfolio.holdings.get(code)
    if holding is None:
        # 当日买入的股数当日不可卖（T+1），sellable_shares 记 0，收盘后才转为可卖
        portfolio.holdings[code] = Holding(
            shares=qty,
            shares_adj=qty,
            sellable_shares=_ZERO,
            last_back_factor=bar.back_factor,
        )
    else:
        holding.shares += qty
        holding.shares_adj += qty
        # 当日买入不增加当日可卖股数（sellable_shares 保持开盘前口径）
        if holding.last_back_factor is None:
            holding.last_back_factor = bar.back_factor

    status = STATUS_FILLED if qty == requested else STATUS_PARTIAL
    reason: str | None = None
    if qty < requested:
        reason = REASON_CAPACITY_LIMIT if capacity_truncated else REASON_INSUFFICIENT_CASH

    return _make_order(
        created_date=created_date,
        executed_date=trade_date,
        code=code,
        side=SIDE_BUY,
        requested_shares=requested,
        filled_shares=qty,
        price=fill_price,
        gross_amount=turnover,
        commission=commission,
        stamp_duty=stamp,
        transfer_fee=transfer,
        status=status,
        reason=reason,
        target_weight=target_weight,
    )


def execute_day(
    *,
    trade_date: str,
    bars: Mapping[str, Mapping[str, DailyBar]],
    portfolio: Portfolio,
    params: TradingParams,
    target: Mapping[str, float | Decimal] | None = None,
    signal_date: str | None = None,
    prev_trade_date: str | None = None,
) -> tuple[list[OrderRecord], DailySnapshot]:
    """执行单个交易日：除权缩放 → 卖单（ST 强平优先）→ 买单 → 收盘快照 → ST 扫描。

    就地更新 ``portfolio``；返回当日订单列表与收盘快照。``target`` 为 None 表示非调仓日
    （只处理 ST 强平续挂卖单）。低层入口，正常回测请调用 :func:`run_backtest`。
    """
    normal_created_date = signal_date if signal_date is not None else (prev_trade_date or trade_date)
    forced_created_date = prev_trade_date or trade_date

    # a) 开盘前按复权因子比值同步缩放双轨股数（除权/分红日总权益不跳空）
    for code in sorted(portfolio.holdings):
        holding = portfolio.holdings[code]
        bar = bars.get(code, {}).get(trade_date)
        if bar is None:
            continue
        back_factor = bar.back_factor
        if holding.last_back_factor is None:
            holding.last_back_factor = back_factor
            continue
        if back_factor != holding.last_back_factor:
            ratio_den = holding.last_back_factor
            holding.shares = holding.shares * back_factor / ratio_den
            holding.shares_adj = holding.shares_adj * back_factor / ratio_den
            if holding.sellable_shares is not None:
                holding.sellable_shares = holding.sellable_shares * back_factor / ratio_den
            holding.last_back_factor = back_factor

    # 低层调用兼容：未显式给出 sellable_shares 时，视为开盘前全部持仓可卖
    for holding in portfolio.holdings.values():
        if holding.sellable_shares is None:
            holding.sellable_shares = holding.shares

    norm_target: dict[str, Decimal] | None = None
    if target is not None:
        norm_target = {code: _dec(weight) for code, weight in target.items()}

    forced_at_open = {code for code in portfolio.forced_exit_codes if portfolio.holdings.get(code)}
    holding_codes = sorted(portfolio.holdings)

    # 开盘估值（按成交基准价，含隔夜跳空）
    equity_open = portfolio.cash
    for code in holding_codes:
        price = _reference_price(code, trade_date, bars, portfolio, params)
        if price is not None and price > 0:
            equity_open += portfolio.holdings[code].shares_adj * price

    # b/c) 卖单：ST 强平优先，其次正常调仓卖出
    sell_requests: list[tuple[str, Decimal, Decimal, bool]] = []
    for code in sorted(forced_at_open):
        sell_requests.append((code, portfolio.holdings[code].shares, _ZERO, True))
    if norm_target is not None:
        for code in holding_codes:
            if code in forced_at_open:
                continue
            holding = portfolio.holdings[code]
            weight = norm_target.get(code, _ZERO)
            if weight <= 0:
                requested = holding.shares
                target_weight = _ZERO
            else:
                price = _reference_price(code, trade_date, bars, portfolio, params)
                if price is None or price <= 0:
                    continue
                target_mv = equity_open * weight
                current_mv = holding.shares_adj * price
                excess = current_mv - target_mv
                if excess <= 0:
                    continue
                # 减配差额按参考价折算股数，并按 100 股整手向下取整（清仓才可卖零股）
                requested = _floor_lots((excess / price).to_integral_value(rounding=ROUND_FLOOR))
                if requested <= 0:
                    continue
                if requested > holding.shares:
                    requested = holding.shares
                target_weight = weight
            if requested > 0:
                sell_requests.append((code, requested, target_weight, False))

    orders: list[OrderRecord] = []
    for code, requested, target_weight, force_sell in sell_requests:
        created_date = forced_created_date if force_sell else normal_created_date
        orders.append(
            _execute_sell(
                code=code,
                requested=requested,
                target_weight=target_weight,
                force_sell=force_sell,
                created_date=created_date,
                trade_date=trade_date,
                bars=bars,
                portfolio=portfolio,
                params=params,
            )
        )

    # 清掉已不在持仓里的强平标记（卖光即移出集合）；卖光当日仍为 ST 的标的进入禁买集合，
    # 直到某个收盘观察到不再 ST 才解除（spec §7.6：彻底退出且不再 ST 后，下一调仓信号日才可入选）
    portfolio.forced_exit_codes.intersection_update(portfolio.holdings)
    for code in sorted(forced_at_open):
        if code in portfolio.holdings:
            continue
        bar = bars.get(code, {}).get(trade_date)
        if bar is None or bar.is_st:
            portfolio.reentry_blocked_codes.add(code)

    # d) 买单：按目标权重缺口计划 → 现金不足一次性缩放 → 整手取整 → 可成交性 → 成交
    if norm_target is not None:
        equity_buy = portfolio.cash
        for code in sorted(portfolio.holdings):
            price = _reference_price(code, trade_date, bars, portfolio, params)
            if price is not None and price > 0:
                equity_buy += portfolio.holdings[code].shares_adj * price

        planned: list[tuple[str, Decimal, Decimal, Decimal]] = []
        for code in sorted(norm_target):
            weight = norm_target[code]
            if weight <= 0 or code in forced_at_open or code in portfolio.reentry_blocked_codes:
                continue
            base = _reference_price(code, trade_date, bars, portfolio, params)
            if base is None or base <= 0:
                continue
            holding = portfolio.holdings.get(code)
            current_mv = holding.shares_adj * base if holding is not None else _ZERO
            gap = equity_buy * weight - current_mv
            if gap <= 0:
                continue
            planned.append((code, weight, base, gap))

        planned_total = sum((item[3] for item in planned), _ZERO)
        if planned_total > 0:
            est_fee_rate = (params.commission_bp + params.transfer_fee_bp) / _BP
            estimated_fees = planned_total * est_fee_rate
            cash_available = portfolio.cash
            if planned_total + estimated_fees > cash_available:
                factor = cash_available / (planned_total + estimated_fees)
            else:
                factor = Decimal("1")
            for code, weight, base, gap in planned:
                scaled = gap * factor
                unscaled_raw = (gap / base).to_integral_value(rounding=ROUND_FLOOR)
                scaled_raw = (scaled / base).to_integral_value(rounding=ROUND_FLOOR)
                if scaled_raw < _HUNDRED:
                    if gap < _HUNDRED * base:
                        # 目标金额本身不足一手
                        if unscaled_raw <= 0:
                            continue
                        requested = unscaled_raw
                        reason = REASON_LOT_ROUNDING
                    else:
                        # 有目标但现金缩放后不足一手
                        requested = scaled_raw if scaled_raw > 0 else unscaled_raw
                        if requested <= 0:
                            continue
                        reason = REASON_INSUFFICIENT_CASH
                    orders.append(
                        _make_order(
                            created_date=normal_created_date,
                            executed_date=trade_date,
                            code=code,
                            side=SIDE_BUY,
                            requested_shares=requested,
                            reason=reason,
                            target_weight=weight,
                        )
                    )
                    continue
                requested = _floor_lots(scaled_raw)
                orders.append(
                    _execute_buy(
                        code=code,
                        requested=requested,
                        target_weight=weight,
                        created_date=normal_created_date,
                        trade_date=trade_date,
                        bars=bars,
                        portfolio=portfolio,
                        params=params,
                    )
                )

    # e) 收盘快照：按真实收盘价与复权股数计算市值与总权益
    snapshot = _close_snapshot(trade_date, bars, portfolio)

    # ST 强制清仓状态机：每日收盘后扫描持仓，当日 isST 的标的加入强平集合
    for code in sorted(portfolio.holdings):
        bar = bars.get(code, {}).get(trade_date)
        if bar is not None and bar.is_st:
            portfolio.forced_exit_codes.add(code)
    # 已强平退出且曾仍为 ST 的标的：观察到某个收盘不再 ST 后解除禁买
    for code in sorted(portfolio.reentry_blocked_codes):
        bar = bars.get(code, {}).get(trade_date)
        if bar is not None and not bar.is_st:
            portfolio.reentry_blocked_codes.discard(code)

    # 当日买入部分次日才可卖：收盘后把次日开盘可卖股数更新为当日收盘持仓股数
    for holding in portfolio.holdings.values():
        holding.sellable_shares = holding.shares

    return orders, snapshot


def _close_snapshot(
    trade_date: str,
    bars: Mapping[str, Mapping[str, DailyBar]],
    portfolio: Portfolio,
) -> DailySnapshot:
    raw_positions: list[tuple[str, Decimal, Decimal, Decimal]] = []
    market_value = _ZERO
    for code in sorted(portfolio.holdings):
        holding = portfolio.holdings[code]
        bar = bars.get(code, {}).get(trade_date)
        if bar is not None and bar.close is not None and bar.close > 0:
            price = bar.close
            portfolio.last_close[code] = price
        else:
            price = portfolio.last_close.get(code, _ZERO)
        mv = holding.shares_adj * price
        market_value += mv
        raw_positions.append((code, holding.shares, price, mv))
    total_value = portfolio.cash + market_value
    positions = tuple(
        PositionSnapshot(
            code=code,
            shares=shares,
            price=price,
            market_value=mv,
            weight=(mv / total_value) if total_value > 0 else _ZERO,
        )
        for code, shares, price, mv in raw_positions
    )
    return DailySnapshot(
        date=trade_date,
        total_value=total_value,
        cash=portfolio.cash,
        market_value=market_value,
        position_count=len(positions),
        positions=positions,
    )


# ---------------------------------------------------------------------------
# 回测主入口
# ---------------------------------------------------------------------------


def _normalize_targets(targets: Mapping[str, Mapping[str, float | Decimal]]) -> dict[str, dict[str, Decimal]]:
    normalized: dict[str, dict[str, Decimal]] = {}
    for signal_date in sorted(targets):
        weights: dict[str, Decimal] = {}
        for code, raw_weight in targets[signal_date].items():
            weight = _dec(raw_weight)
            if weight < 0:
                raise ValueError(f"目标权重不能为负: {signal_date} {code} {weight}")
            weights[str(code)] = weight
        normalized[str(signal_date)] = weights
    return normalized


def run_backtest(
    trading_dates: Sequence[str],
    bars: Mapping[str, Mapping[str, DailyBar]],
    targets: Mapping[str, Mapping[str, float | Decimal]],
    params: TradingParams | None = None,
) -> BacktestResult:
    """运行区间回测。

    参数：
        trading_dates: 库内交易日升序列表（严格递增、不重复），字符串 ``YYYY-MM-DD``。
        bars: ``{code: {date: DailyBar}}``，只读取交易日列表与目标涉及的行。
        targets: ``{信号日: {code: 目标权重}}``；信号日 t 的目标在 t 之后第一个交易日执行；
            权重为 0 或缺席表示清仓；空字典 ``{}`` 也是有效信号（全部清仓）。
        params: 交易模拟参数，缺省用 :class:`TradingParams` 默认值。

    返回：
        :class:`BacktestResult`：逐日收盘快照（按交易日升序）、订单明细（按执行日、
        先强平卖单→普通卖单→买单、同组按代码升序）与期末无下一交易日的未执行信号数。
    """
    dates = [str(date) for date in trading_dates]
    if not dates:
        raise ValueError("交易日序列不能为空")
    for index in range(1, len(dates)):
        if dates[index] <= dates[index - 1]:
            raise ValueError("交易日序列必须严格升序且不重复")
    trading_params = TradingParams() if params is None else params
    normalized_targets = _normalize_targets(targets)

    schedule: dict[str, tuple[str, dict[str, Decimal]]] = {}
    unexecuted = 0
    for signal_date in sorted(normalized_targets):
        index = bisect.bisect_right(dates, signal_date)
        if index >= len(dates):
            unexecuted += 1
            continue
        exec_date = dates[index]
        if exec_date in schedule:
            raise ValueError(f"多个信号日映射到同一执行日: {exec_date}")
        schedule[exec_date] = (signal_date, normalized_targets[signal_date])

    portfolio = Portfolio(cash=trading_params.initial_capital)
    snapshots: list[DailySnapshot] = []
    orders: list[OrderRecord] = []
    prev_trade_date: str | None = None
    for trade_date in dates:
        entry = schedule.get(trade_date)
        day_orders, snapshot = execute_day(
            trade_date=trade_date,
            bars=bars,
            portfolio=portfolio,
            params=trading_params,
            target=entry[1] if entry is not None else None,
            signal_date=entry[0] if entry is not None else None,
            prev_trade_date=prev_trade_date,
        )
        orders.extend(day_orders)
        snapshots.append(snapshot)
        prev_trade_date = trade_date

    return BacktestResult(
        snapshots=tuple(snapshots),
        orders=tuple(orders),
        unexecuted_signals_count=unexecuted,
    )
