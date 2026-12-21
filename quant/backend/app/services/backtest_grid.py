# -*- coding: utf-8 -*-
"""网格交易计划离线单标的资金模拟与破网变体对比（12 号票）。

复用 11 号票的成交 / 费用 / 滑点 / 后复权判定 / 复权撮合 / 基准口径：
- 费用、滑点、涨跌停与停牌判定、组合指标与等权全市场基准都从
  `app.services.backtest_engine` 取，不另写第二套成交或费用逻辑；
- 判定用后复权收盘价，撮合与费用用当日后复权开盘价（与回测引擎一致），
  持仓估值用后复权收盘价；
- T 日收盘按网格规则判定，T+1 开盘成交；涨停买不进放弃信号、不顺延；
  跌停卖不出或停牌顺延到下一个可成交日开盘；不模拟盘中。

网格规则（spec《quant 买卖闭环》与 08 / 09 号票）：
- 建仓日（建计划日）按近 rangeWindow（默认 60）交易日最高 / 最低价定上下沿；
- 格距 = k × ATR(14)，自下沿等距向上一档，`格数 = floor((上沿 − 下沿) ÷ 格距) + 1`，
  限定 4–12 格；
- 计划资金等分，每档股数 = `floor(每格预算 ÷ 档位价 ÷ 100) × 100`（整手向下取整）；
- 空仓起步，收盘价首次触及待买档触发买入；在 L_i 买入的一份到 L_{i+1} 卖出，
  卖出后该档回到待买可再次触发；满格 / 资金用尽只留卖出；收盘突破上沿清空持仓
  并结束（`completed`）；
- 收盘跌破下沿进入破网，三种变体同口径对比：
  1. `stop_add`：只停止加仓，持仓继续等反弹按配对价卖出；
  2. `stop_and_clear`：停止加仓，且收盘再跌破下沿 X%（默认 5%）后清仓；
  3. `clear_on_break`：收盘跌破下沿即清仓止损。
破网变体标识与参数名复用 `app.services.grid` 的共享常量（`breakoutVariant` /
`breakoutDropPct`），便于回测结论直接回写网格计划模板。
"""
from __future__ import annotations

import copy
import math
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Sequence

from app.config import Settings
from app.services import backtest_engine as engine
from app.services import calibration
from app.services import grid as grid_rules
from app.services import indicators, plan_templates
from app.services.backtest_engine import (
    COMMISSION_RATE,
    DEFAULT_SLIPPAGE,
    LOAD_WARMUP_DAYS,
    MAIN_START_DATE,
    SELL_FEE_RATE,
    SLIPPAGE_SENSITIVITY,
    TRADING_DAYS_PER_YEAR,
    BacktestConfigError,
    BacktestDataError,
    BacktestError,
    classify_sample,
)
from app.storage.parquet_store import MarketDataError, ParquetStore

# --- 网格回测常量 -----------------------------------------------------------

GRID_VARIANT_STOP_ADD = grid_rules.GRID_BREAKOUT_STOP_ADD
GRID_VARIANT_STOP_ADD_CLEAR = grid_rules.GRID_BREAKOUT_STOP_AND_CLEAR
GRID_VARIANT_CLEAR_ON_BREAK = grid_rules.GRID_BREAKOUT_CLEAR_ON_BREAK
GRID_VARIANTS = grid_rules.GRID_BREAKOUT_VARIANTS
GRID_VARIANT_LABELS = dict(grid_rules.GRID_BREAKOUT_VARIANT_LABELS)

DEFAULT_BREAKOUT_DROP_PCT = grid_rules.GRID_BREAKOUT_DEFAULT_DROP_PCT
# 兼容旧命名（12 号票早期草稿用的 breakdown）
DEFAULT_BREAKDOWN_DROP_PCT = DEFAULT_BREAKOUT_DROP_PCT
DEFAULT_PLAN_CAPITAL = 100_000.0
DEFAULT_GRID_TOPIC = "grid-backtest"

# 一次只改一个参数的默认扫描（格距系数 k、ATR% 下限、上下沿窗口、再跌 X%）
DEFAULT_GRID_SCAN: dict[str, list[Any]] = {
    "atrMultiplier": [0.5, 1.0, 1.5],
    "minAtrPct": [1.0, 1.5, 2.0],
    "rangeWindow": [40, 60, 80],
    "breakoutDropPct": [3.0, 5.0, 8.0],
}

_EXTRA_PARAMS = ("minAtrPct",)
_GRID_SETUP_TOL = 1e-9
_CASH_TOL = 1e-6


def _round4(value: float) -> float:
    return round(float(value), 4)


def _lot_shares(per_level_budget: float, price: float) -> int:
    """每档股数：每格预算 ÷ 档位价，向下取整到 100 股整手。"""
    if price <= 0 or per_level_budget <= 0:
        return 0
    lots = math.floor(per_level_budget / price / grid_rules.LOT_SIZE + 1e-9)
    return max(0, int(lots) * grid_rules.LOT_SIZE)


def _fmt_pct(value: object) -> str:
    if value is None:
        return "—"
    return f"{float(value) * 100:.2f}%"


def _fmt_num(value: object, digits: int = 4) -> str:
    if value is None:
        return "—"
    return f"{float(value):.{digits}f}"


# --- 参数解析与校验 ---------------------------------------------------------


def _resolve_grid_params(overrides: object) -> dict:
    template = plan_templates.get_template(plan_templates.GRID)
    if template is None:  # pragma: no cover - 常量缺失才会走到
        raise BacktestConfigError("网格模板定义缺失")
    if overrides is None:
        overrides = {}
    if not isinstance(overrides, dict):
        raise BacktestConfigError("params 必须是对象")
    template_names = {spec["name"] for spec in template["params"]}
    unknown = sorted(set(overrides) - template_names - set(_EXTRA_PARAMS))
    if unknown:
        raise BacktestConfigError(f"未知网格回测参数：{'、'.join(unknown)}")
    template_overrides = {
        key: value for key, value in overrides.items() if key in template_names
    }
    try:
        resolved = plan_templates.resolve_params(template, template_overrides)
    except ValueError as exc:
        raise BacktestConfigError(str(exc)) from exc

    min_atr_raw = overrides.get("minAtrPct", grid_rules.GRID_MIN_ATR_PCT)
    if (
        isinstance(min_atr_raw, bool)
        or not isinstance(min_atr_raw, (int, float))
        or not math.isfinite(float(min_atr_raw))
    ):
        raise BacktestConfigError("ATR% 下限（minAtrPct）必须是数字")
    min_atr = float(min_atr_raw)
    if min_atr < 0:
        raise BacktestConfigError("ATR% 下限（minAtrPct）不得为负")

    resolved["minAtrPct"] = min_atr
    return resolved


def _resolve_variants(variants: Sequence[str] | None) -> list[str]:
    if variants is None:
        return list(GRID_VARIANTS)
    resolved: list[str] = []
    for variant in variants:
        if variant not in GRID_VARIANTS:
            raise BacktestConfigError(f"未知破网变体：{variant}")
        if variant not in resolved:
            resolved.append(variant)
    if not resolved:
        raise BacktestConfigError("至少需要选择一个破网变体")
    return resolved


def _resolve_scan(scan: dict[str, Sequence] | None) -> dict[str, list[Any]]:
    if scan is None:
        return copy.deepcopy(DEFAULT_GRID_SCAN)
    if not isinstance(scan, dict):
        raise BacktestConfigError("参数扫描配置必须是对象")
    allowed = {
        "atrMultiplier",
        "minAtrPct",
        "rangeWindow",
        "breakoutDropPct",
        "breakoutVariant",
    }
    resolved: dict[str, list[Any]] = {}
    for parameter, values in scan.items():
        if parameter not in allowed:
            raise BacktestConfigError(f"未知网格扫描参数：{parameter}")
        if not isinstance(values, (list, tuple)) or not values:
            raise BacktestConfigError(f"参数扫描 {parameter} 的取值必须是非空列表")
        resolved[parameter] = list(values)
    return resolved


# --- 建仓日网格档位计算 -----------------------------------------------------


def _build_setup(
    stock: engine.StockSeries,
    bar_idx: int,
    setup_date: str,
    params: dict,
    plan_capital: float,
    atr_values: list[float | None],
) -> dict:
    """按网格规则计算建仓日档位；规则不满足时返回 `status = rejected`。"""
    range_window = int(params["rangeWindow"])
    atr_mult = float(params["atrMultiplier"])
    min_atr_pct = float(params["minAtrPct"])

    def rejected(reason: str, **extra: object) -> dict:
        payload = {
            "status": "rejected",
            "rejectionReason": reason,
            "setupDate": setup_date,
            "upper": None,
            "lower": None,
            "atr": None,
            "atrPct": None,
            "step": None,
            "levelCount": None,
            "perLevelBudget": None,
            "firstBuyLevel": None,
            "firstBuyPrice": None,
            "planCapital": plan_capital,
            "levels": [],
        }
        payload.update(extra)
        return payload

    bars = stock.bars
    if bar_idx < 0 or bar_idx >= len(bars):
        return rejected("建仓日没有有效的交易日线")
    bar = bars[bar_idx]
    close = engine._finite(bar.get("adjClose"))
    if close is None or close <= 0:
        return rejected("建仓日收盘价缺失，无法计算网格档位")

    window_start = max(0, bar_idx - range_window + 1)
    window_bars = [
        item
        for item in bars[window_start : bar_idx + 1]
        if all(
            engine._finite(item.get(field)) is not None
            for field in ("adjHigh", "adjLow", "adjClose")
        )
    ]
    if len(window_bars) < range_window:
        return rejected(
            f"行情数据不足：网格上下沿至少需要 {range_window} 个有效交易日的日线，"
            f"当前只有 {len(window_bars)} 个"
        )
    upper = round(max(engine._finite(item["adjHigh"]) for item in window_bars), 4)
    lower = round(min(engine._finite(item["adjLow"]) for item in window_bars), 4)
    if upper <= lower:
        return rejected("近区间最高价与最低价相同，无法形成网格区间", upper=upper, lower=lower)

    atr_value = engine._finite(atr_values[bar_idx]) if bar_idx < len(atr_values) else None
    if atr_value is None or atr_value <= 0:
        return rejected(
            "ATR(14) 数据不足，无法计算网格格距",
            upper=upper,
            lower=lower,
        )
    atr_pct = atr_value / close * 100.0
    if atr_pct < min_atr_pct - _GRID_SETUP_TOL:
        return rejected(
            f"ATR(14)/收盘 {atr_pct:.2f}% 低于下限 {min_atr_pct:g}%，不生成网格计划",
            upper=upper,
            lower=lower,
            atr=_round4(atr_value),
            atrPct=round(atr_pct, 4),
        )

    step = _round4(atr_mult * atr_value)
    if step <= 0:
        return rejected(
            "格距过小：格距系数 k × ATR(14) 必须大于 0",
            upper=upper,
            lower=lower,
            atr=_round4(atr_value),
            atrPct=round(atr_pct, 4),
        )

    level_count = int(math.floor((upper - lower) / step + 1e-9)) + 1
    if level_count > grid_rules.GRID_MAX_LEVELS:
        return rejected(
            f"区间宽度与波动不匹配：格数 {level_count} 超过上限 "
            f"{grid_rules.GRID_MAX_LEVELS} 格，请增大格距系数 k 以放宽格距，或更换标的",
            upper=upper,
            lower=lower,
            atr=_round4(atr_value),
            atrPct=round(atr_pct, 4),
            step=step,
            levelCount=level_count,
        )
    if level_count < grid_rules.GRID_MIN_LEVELS:
        return rejected(
            f"区间宽度与波动不匹配：格数 {level_count} 少于下限 "
            f"{grid_rules.GRID_MIN_LEVELS} 格，请减小格距系数 k 以收紧格距，或更换标的",
            upper=upper,
            lower=lower,
            atr=_round4(atr_value),
            atrPct=round(atr_pct, 4),
            step=step,
            levelCount=level_count,
        )

    per_level_budget = plan_capital / level_count
    raw_levels: list[dict] = []
    for index in range(1, level_count + 1):
        price = _round4(lower + (index - 1) * step)
        if price > upper:
            price = upper
        raw_levels.append(
            {
                "level": index,
                "price": price,
                "shares": _lot_shares(per_level_budget, price),
            }
        )
    insufficient = [item for item in raw_levels if item["shares"] < grid_rules.LOT_SIZE]
    if insufficient:
        worst = insufficient[0]
        return rejected(
            "每格资金不足以买入一手，请提高计划资金或减少格数"
            f"（第 {worst['level']} 档 {worst['price']:.2f} 元，"
            f"每格预算 {per_level_budget:.2f} 元）",
            upper=upper,
            lower=lower,
            atr=_round4(atr_value),
            atrPct=round(atr_pct, 4),
            step=step,
            levelCount=level_count,
            perLevelBudget=round(per_level_budget, 2),
        )

    levels: list[dict] = []
    for index, item in enumerate(raw_levels):
        target = (
            raw_levels[index + 1]["price"] if index + 1 < len(raw_levels) else upper
        )
        levels.append({**item, "targetPrice": target})

    first_buy = None
    for item in levels:
        if item["price"] <= close + _GRID_SETUP_TOL:
            first_buy = item
    first_buy_level = None if first_buy is None else first_buy["level"]
    first_buy_price = None if first_buy is None else first_buy["price"]

    return {
        "status": "ok",
        "rejectionReason": None,
        "setupDate": setup_date,
        "currentClose": _round4(close),
        "upper": upper,
        "lower": lower,
        "atr": _round4(atr_value),
        "atrPct": round(atr_pct, 4),
        "step": step,
        "levelCount": level_count,
        "rangeWindow": range_window,
        "atrMultiplier": atr_mult,
        "minAtrPct": min_atr_pct,
        "planCapital": plan_capital,
        "perLevelBudget": round(per_level_budget, 2),
        "firstBuyLevel": first_buy_level,
        "firstBuyPrice": first_buy_price,
        "levels": levels,
    }


def _stock_atr_values(stock: engine.StockSeries) -> list[float | None]:
    return indicators.atr(stock.bars, grid_rules.GRID_ATR_WINDOW)


def _select_setup(
    stock: engine.StockSeries,
    calendar: list[str],
    setup_date: str | None,
    effective_start: str,
    sample_end: str,
    params: dict,
    plan_capital: float,
    atr_values: list[float | None],
) -> dict | None:
    """确定建仓日并计算档位；自动选择时返回第一个满足条件的建仓日。"""
    if setup_date is not None:
        if not (effective_start <= setup_date <= sample_end):
            raise BacktestConfigError(
                f"建仓日 {setup_date} 不在样本区间 {effective_start} ~ {sample_end} 内"
            )
        bar_idx = stock.bar_index_by_date.get(setup_date)
        if bar_idx is None:
            raise BacktestConfigError(f"建仓日 {setup_date} 没有有效交易日线：{stock.code}")
        return _build_setup(stock, bar_idx, setup_date, params, plan_capital, atr_values)

    for day in calendar:
        if day < effective_start or day > sample_end:
            continue
        bar_idx = stock.bar_index_by_date.get(day)
        if bar_idx is None:
            continue
        setup = _build_setup(stock, bar_idx, day, params, plan_capital, atr_values)
        if setup["status"] == "ok":
            return setup
    return None


# --- 单标的资金模拟 ---------------------------------------------------------


def _flat_variant(
    setup: dict,
    reason: str,
    sim_dates: list[str],
    plan_capital: float,
) -> dict:
    daily = [
        {
            "date": day,
            "equity": plan_capital,
            "cash": plan_capital,
            "holdings": 0,
            "marketValue": 0.0,
            "investedCost": 0.0,
        }
        for day in sim_dates
    ]
    metrics = engine._portfolio_metrics(
        daily, [], 0.0, 0.0, plan_capital, 1
    )
    metrics.update(
        {
            "winRate": None,
            "winCount": 0,
            "lossCount": 0,
            "profitLossRatio": None,
            "averageTradeReturn": None,
            "averageCapitalOccupation": 0.0,
            "maxCapitalOccupation": 0.0,
            "totalFees": 0.0,
            "openLots": 0,
            "terminalReason": "rejected",
            "ended": False,
            "terminalDate": None,
            "sampleLabel": classify_sample(0),
            "inSampleReturn": None,
            "outOfSampleReturn": None,
        }
    )
    return {
        "metrics": metrics,
        "daily": daily,
        "trades": [],
        "abandoned": {
            "limitUp": 0,
            "suspended": 0,
            "missing": 0,
            "noCash": 0,
        },
        "setupRejectionReason": reason,
    }


def _simulate_variant(
    stock: engine.StockSeries,
    setup: dict,
    variant: str,
    calendar: list[str],
    sample_end: str,
    slippage: float,
    plan_capital: float,
    in_sample_end: str | None,
) -> dict:
    setup_date = setup["setupDate"]
    sim_dates = [day for day in calendar if setup_date <= day <= sample_end]
    if setup["status"] != "ok":
        return _flat_variant(
            setup, str(setup.get("rejectionReason") or "建仓条件不满足"), sim_dates, plan_capital
        )

    levels = setup["levels"]
    upper = float(setup["upper"])
    lower = float(setup["lower"])
    drop_pct = float(setup.get("breakoutDropPct", DEFAULT_BREAKOUT_DROP_PCT))
    states: list[dict] = []
    for item in levels:
        price = float(item["price"])
        states.append(
            {
                "level": int(item["level"]),
                "price": price,
                "shares": int(item["shares"]),
                "target": float(item["targetPrice"]),
                "status": "pending_buy",
                # 建仓日现价上方的档位尚未「武装」，价格回到该档上方再下穿才触发
                "armed": price <= float(setup["currentClose"]) + _GRID_SETUP_TOL,
                "holding": None,
            }
        )

    cash = float(plan_capital)
    trades: list[dict] = []
    daily: list[dict] = []
    total_buy_notional = 0.0
    total_sell_notional = 0.0
    total_fees = 0.0
    abandoned = {"limitUp": 0, "suspended": 0, "missing": 0, "noCash": 0}
    pending_buys: set[int] = set()
    pending_sells: set[int] = set()
    pending_clear = False
    broken_lower = False
    ended = False
    terminal_reason: str | None = None
    terminal_date: str | None = None
    last_close = float(setup["currentClose"])
    raw = stock.raw

    def trigger_terminal(reason: str, day: str) -> None:
        nonlocal pending_clear, terminal_reason, ended, terminal_date
        if pending_clear:
            return
        pending_clear = True
        terminal_reason = reason
        pending_buys.clear()
        for level_index, state in enumerate(states):
            if state["holding"] is not None:
                pending_sells.add(level_index)
        if not pending_sells and not any(s["holding"] for s in states):
            ended = True
            terminal_date = day

    for day in sim_dates:
        raw_idx = stock.raw_index_by_date.get(day)
        row = raw[raw_idx] if raw_idx is not None else None
        tradable = (
            row is not None
            and int(row.get("tradestatus", 1)) == 1
            and engine._finite(row.get("adjClose")) is not None
        )
        open_tradable = (
            tradable
            and engine._finite(row.get("adjOpen")) is not None
            and engine._finite(row.get("adjOpen")) > 0
        )

        # 1) 开盘执行：先卖后买（T+1 开盘成交）
        if not ended:
            # 1a) 卖出：停牌 / 跌停顺延到下一个可成交日开盘
            if pending_sells and open_tradable:
                for level_index in sorted(pending_sells):
                    state = states[level_index]
                    holding = state["holding"]
                    if holding is None:
                        pending_sells.discard(level_index)
                        continue
                    if engine._limit_down_hit(stock.code, raw, raw_idx):
                        continue
                    adj_open = float(engine._finite(row.get("adjOpen")))
                    fill = adj_open * (1.0 - slippage)
                    gross = holding["shares"] * fill
                    fee = gross * SELL_FEE_RATE
                    net = gross - fee
                    cash += net
                    total_sell_notional += gross
                    total_fees += fee
                    pending_sells.discard(level_index)
                    state["holding"] = None
                    state["status"] = "pending_buy"
                    state["armed"] = True
                    if terminal_reason == "completed":
                        exit_reason = "upper_clear"
                    elif terminal_reason == "breakout":
                        exit_reason = "breakout_clear"
                    else:
                        exit_reason = "paired_sell"
                    buy_cost = holding["buyCost"]
                    trades.append(
                        {
                            "level": state["level"],
                            "buyDate": holding["buyDate"],
                            "buyPrice": holding["buyPrice"],
                            "shares": holding["shares"],
                            "buyNotional": holding["buyNotional"],
                            "buyFee": holding["buyFee"],
                            "buyCost": buy_cost,
                            "sellDate": day,
                            "sellPrice": fill,
                            "sellNotional": gross,
                            "sellFee": fee,
                            "sellProceeds": net,
                            "holdingDays": raw_idx - holding["buyRawIdx"],
                            "pnl": net - buy_cost,
                            "return": net / buy_cost - 1.0 if buy_cost > 0 else None,
                            "exitReason": exit_reason,
                        }
                    )
            if (
                pending_clear
                and not pending_sells
                and not any(state["holding"] is not None for state in states)
            ):
                ended = True
                terminal_date = day

            # 1b) 买入：涨停 / 停牌 / 缺行放弃信号不顺延；资金不足不成交
            if pending_buys:
                for level_index in sorted(pending_buys):
                    pending_buys.discard(level_index)
                    state = states[level_index]
                    if state["status"] != "pending_buy" or state["holding"] is not None:
                        continue
                    if row is None:
                        abandoned["missing"] += 1
                        continue
                    if int(row.get("tradestatus", 1)) != 1:
                        abandoned["suspended"] += 1
                        continue
                    if not open_tradable:
                        abandoned["missing"] += 1
                        continue
                    if engine._limit_up_hit(stock.code, raw, raw_idx):
                        abandoned["limitUp"] += 1
                        continue
                    adj_open = float(engine._finite(row.get("adjOpen")))
                    fill = adj_open * (1.0 + slippage)
                    gross = state["shares"] * fill
                    fee = gross * COMMISSION_RATE
                    cost = gross + fee
                    if cost > cash + _CASH_TOL:
                        abandoned["noCash"] += 1
                        continue
                    cash -= cost
                    total_buy_notional += gross
                    total_fees += fee
                    state["status"] = "bought_wait_sell"
                    state["armed"] = False
                    state["holding"] = {
                        "shares": state["shares"],
                        "buyDate": day,
                        "buyPrice": fill,
                        "buyNotional": gross,
                        "buyFee": fee,
                        "buyCost": cost,
                        "buyRawIdx": raw_idx,
                    }

        # 2) 收盘判定：触档 / 配对卖 / 上沿清空 / 破下沿变体
        if not ended and tradable:
            close = float(engine._finite(row.get("adjClose")))
            if close > upper + _GRID_SETUP_TOL:
                trigger_terminal("completed", day)
            elif close < lower - _GRID_SETUP_TOL:
                broken_lower = True
                pending_buys.clear()
                if variant == GRID_VARIANT_CLEAR_ON_BREAK:
                    trigger_terminal("breakout", day)
                elif variant == GRID_VARIANT_STOP_ADD_CLEAR:
                    threshold = lower * (1.0 - drop_pct / 100.0)
                    if close <= threshold + _GRID_SETUP_TOL:
                        trigger_terminal("breakout", day)

            if not broken_lower and not pending_clear:
                for level_index, state in enumerate(states):
                    if state["status"] != "pending_buy":
                        continue
                    price = state["price"]
                    was_armed = state["armed"]
                    if was_armed and close <= price + _GRID_SETUP_TOL:
                        if level_index not in pending_buys:
                            pending_buys.add(level_index)
                        state["armed"] = False
                    elif close >= price - _GRID_SETUP_TOL:
                        state["armed"] = True

            if not pending_clear:
                for level_index, state in enumerate(states):
                    holding = state["holding"]
                    if holding is None or level_index in pending_sells:
                        continue
                    if close >= state["target"] - _GRID_SETUP_TOL:
                        pending_sells.add(level_index)

            last_close = close

        # 3) 日终权益
        market_value = sum(
            (state["holding"]["shares"] * last_close)
            for state in states
            if state["holding"] is not None
        )
        invested_cost = sum(
            state["holding"]["buyCost"]
            for state in states
            if state["holding"] is not None
        )
        equity = cash + market_value
        daily.append(
            {
                "date": day,
                "equity": equity,
                "cash": cash,
                "holdings": sum(1 for state in states if state["holding"] is not None),
                "marketValue": market_value,
                "investedCost": invested_cost,
            }
        )

    level_count = int(setup["levelCount"]) if setup.get("levelCount") else 1
    metrics = engine._portfolio_metrics(
        daily,
        trades,
        total_buy_notional,
        total_sell_notional,
        plan_capital,
        max(1, level_count),
    )
    returns = [trade["return"] for trade in trades if trade.get("return") is not None]
    wins = [value for value in returns if value > 0]
    losses = [value for value in returns if value < 0]
    profit_loss_ratio = None
    if wins and losses:
        avg_win = sum(wins) / len(wins)
        avg_loss = abs(sum(losses) / len(losses))
        if avg_loss > 0:
            profit_loss_ratio = avg_win / avg_loss
    occupations = [
        (row["marketValue"] / plan_capital) if plan_capital > 0 else 0.0
        for row in daily
    ]
    in_sample_rows = (
        [row for row in daily if row["date"] <= in_sample_end]
        if in_sample_end is not None
        else list(daily)
    )
    out_sample_rows = (
        [row for row in daily if row["date"] > in_sample_end]
        if in_sample_end is not None
        else []
    )
    in_sample_return = None
    if in_sample_rows and plan_capital > 0:
        in_sample_return = in_sample_rows[-1]["equity"] / plan_capital - 1.0
    out_sample_return = None
    if out_sample_rows:
        base = (
            in_sample_rows[-1]["equity"]
            if in_sample_rows
            else plan_capital
        )
        if base > 0:
            out_sample_return = out_sample_rows[-1]["equity"] / base - 1.0

    metrics.update(
        {
            "winRate": len(wins) / len(returns) if returns else None,
            "winCount": len(wins),
            "lossCount": len(losses),
            "profitLossRatio": profit_loss_ratio,
            "averageTradeReturn": (sum(returns) / len(returns)) if returns else None,
            "averageCapitalOccupation": (
                sum(occupations) / len(occupations) if occupations else None
            ),
            "maxCapitalOccupation": max(occupations) if occupations else None,
            "totalFees": total_fees,
            "openLots": sum(1 for state in states if state["holding"] is not None),
            "terminalReason": terminal_reason or "open",
            "ended": ended,
            "terminalDate": terminal_date,
            "sampleLabel": classify_sample(len(trades)),
            "inSampleReturn": in_sample_return,
            "outOfSampleReturn": out_sample_return,
        }
    )
    return {
        "metrics": metrics,
        "daily": daily,
        "trades": trades,
        "abandoned": abandoned,
        "setupRejectionReason": None,
    }


# --- 变体对比与推荐 ---------------------------------------------------------


def _recommend_variant(comparison: list[dict]) -> dict | None:
    if not comparison:
        return None
    if all(row.get("status") == "rejected" for row in comparison):
        return None

    def _key(row: dict) -> tuple:
        total = row.get("totalReturn")
        drawdown = row.get("maxDrawdown")
        win_rate = row.get("winRate")
        return (
            -(total if total is not None else float("-inf")),
            abs(drawdown) if drawdown is not None else float("inf"),
            -(win_rate if win_rate is not None else -1.0),
            row.get("tradeCount") or 0,
            GRID_VARIANTS.index(row["variant"]) if row["variant"] in GRID_VARIANTS else 99,
        )

    ranked = sorted(comparison, key=_key)
    best = ranked[0]
    tie_keys = {
        (
            round(row.get("totalReturn") or 0.0, 12),
            round(abs(row.get("maxDrawdown") or 0.0), 12),
            round(row.get("winRate") if row.get("winRate") is not None else -1.0, 12),
            row.get("tradeCount") or 0,
        )
        for row in comparison
        if row.get("status") != "rejected"
    }
    label = best["label"]
    if len(tie_keys) == 1:
        rationale = (
            f"三种破网变体在本次样本内指标一致（未触发破下沿或破网时无持仓），"
            f"按固定顺序推荐「{label}」（{best['variant']}）作为默认"
        )
    else:
        rationale = (
            f"按「总收益优先 → 最大回撤更小 → 胜率更高 → 交易次数更少」比较，"
            f"推荐「{label}」（{best['variant']}）："
            f"总收益 {_fmt_pct(best.get('totalReturn'))}、"
            f"最大回撤 {_fmt_pct(best.get('maxDrawdown'))}、"
            f"胜率 {_fmt_pct(best.get('winRate'))}、"
            f"交易次数 {best.get('tradeCount')}、"
            f"平均资金占用 {_fmt_pct(best.get('averageCapitalOccupation'))}"
        )
    return {
        "variant": best["variant"],
        "label": label,
        "rationale": rationale,
    }


def _comparison_rows(
    variants_result: dict[str, dict],
    benchmark: dict,
) -> list[dict]:
    rows: list[dict] = []
    benchmark_annualized = benchmark.get("annualized") if benchmark else None
    for variant in GRID_VARIANTS:
        item = variants_result.get(variant)
        if item is None:
            continue
        metrics = item["metrics"]
        annualized = metrics.get("annualizedReturn")
        excess = None
        if annualized is not None and benchmark_annualized is not None:
            excess = annualized - benchmark_annualized
        rows.append(
            {
                "variant": variant,
                "label": GRID_VARIANT_LABELS[variant],
                "status": "ok" if item.get("setupRejectionReason") is None else "rejected",
                "rejectionReason": item.get("setupRejectionReason"),
                "totalReturn": metrics.get("totalReturn"),
                "annualizedReturn": annualized,
                "benchmarkAnnualized": benchmark_annualized,
                "excessAnnualized": excess,
                "maxDrawdown": metrics.get("maxDrawdown"),
                "maxDrawdownDays": metrics.get("maxDrawdownDays"),
                "winRate": metrics.get("winRate"),
                "profitLossRatio": metrics.get("profitLossRatio"),
                "tradeCount": metrics.get("tradeCount"),
                "averageCapitalOccupation": metrics.get("averageCapitalOccupation"),
                "maxCapitalOccupation": metrics.get("maxCapitalOccupation"),
                "finalEquity": metrics.get("finalEquity"),
                "openLots": metrics.get("openLots"),
                "terminalReason": metrics.get("terminalReason"),
                "ended": metrics.get("ended"),
                "terminalDate": metrics.get("terminalDate"),
                "sampleLabel": metrics.get("sampleLabel"),
            }
        )
    return rows


def _threshold_info(
    variants_result: dict[str, dict],
    recommended: dict | None,
) -> dict:
    if not variants_result:
        return {
            "validTrades": 0,
            "label": classify_sample(0),
            "yearCount": 0,
            "years": [],
        }
    variant = (
        recommended["variant"]
        if recommended is not None
        else next(iter(variants_result))
    )
    item = variants_result.get(variant) or next(iter(variants_result.values()))
    trades = item.get("trades") or []
    years = sorted({str(trade["sellDate"])[:4] for trade in trades if trade.get("sellDate")})
    count = len(trades)
    return {
        "validTrades": count,
        "label": classify_sample(count),
        "yearCount": len(years),
        "years": years,
    }


# --- 参数扫描 ---------------------------------------------------------------


def _scan_rows_for_stock(
    stock: engine.StockSeries,
    calendar: list[str],
    setup_date: str | None,
    effective_start: str,
    sample_end: str,
    base_params: dict,
    plan_capital: float,
    scan_config: dict[str, list[Any]],
    variant: str | None,
    slippage: float,
    in_sample_end: str | None,
) -> list[dict]:
    if not scan_config:
        return []
    rows: list[dict] = []
    atr_values = _stock_atr_values(stock)
    for parameter, values in scan_config.items():
        for value in values:
            candidate_overrides = dict(base_params)
            candidate_overrides[parameter] = value
            resolved = _resolve_grid_params(candidate_overrides)
            scan_variant = (
                str(resolved["breakoutVariant"])
                if parameter == "breakoutVariant"
                else (variant or GRID_VARIANT_STOP_ADD)
            )
            setup = _select_setup(
                stock,
                calendar,
                setup_date,
                effective_start,
                sample_end,
                resolved,
                plan_capital,
                atr_values,
            )
            if setup is None:
                rows.append(
                    {
                        "code": stock.code,
                        "parameter": parameter,
                        "value": resolved[parameter],
                        "variant": scan_variant,
                        "setupDate": None,
                        "status": "rejected",
                        "rejectionReason": "样本区间内没有满足网格条件的建仓日",
                        "atrPct": None,
                        "levelCount": None,
                        "totalReturn": None,
                        "annualizedReturn": None,
                        "maxDrawdown": None,
                        "winRate": None,
                        "tradeCount": 0,
                        "averageCapitalOccupation": None,
                        "sampleLabel": classify_sample(0),
                    }
                )
                continue
            setup_with_drop = dict(setup)
            setup_with_drop["breakoutDropPct"] = resolved["breakoutDropPct"]
            if setup["status"] != "ok":
                simulated = _flat_variant(
                    setup,
                    str(setup.get("rejectionReason") or "建仓条件不满足"),
                    [day for day in calendar if setup["setupDate"] <= day <= sample_end],
                    plan_capital,
                )
            else:
                simulated = _simulate_variant(
                    stock,
                    setup_with_drop,
                    scan_variant,
                    calendar,
                    sample_end,
                    slippage,
                    plan_capital,
                    in_sample_end,
                )
            metrics = simulated["metrics"]
            rows.append(
                {
                    "code": stock.code,
                    "parameter": parameter,
                    "value": resolved[parameter],
                    "variant": scan_variant,
                    "setupDate": setup.get("setupDate"),
                    "status": setup["status"],
                    "rejectionReason": setup.get("rejectionReason"),
                    "atrPct": setup.get("atrPct"),
                    "levelCount": setup.get("levelCount"),
                    "totalReturn": metrics.get("totalReturn"),
                    "annualizedReturn": metrics.get("annualizedReturn"),
                    "maxDrawdown": metrics.get("maxDrawdown"),
                    "winRate": metrics.get("winRate"),
                    "tradeCount": metrics.get("tradeCount"),
                    "averageCapitalOccupation": metrics.get("averageCapitalOccupation"),
                    "sampleLabel": metrics.get("sampleLabel"),
                }
            )
    return rows


# --- 最高层入口 -------------------------------------------------------------


def _normalize_requested_codes(
    stocks: dict[str, engine.StockSeries],
    code: str | None,
    codes: Sequence[str] | None,
) -> list[str]:
    from app.storage.schema import CodeFormatError, normalize_code

    requested: list[str] = []
    if codes is not None:
        requested.extend(str(item) for item in codes)
    if code is not None:
        requested.append(str(code))
    if not requested:
        return sorted(stocks)
    resolved: list[str] = []
    for raw in requested:
        candidate = raw if raw in stocks else None
        if candidate is None:
            try:
                normalized = normalize_code(raw)
            except CodeFormatError:
                normalized = raw
            if normalized in stocks:
                candidate = normalized
        if candidate is None:
            raise BacktestDataError(f"行情中未找到代码：{raw}")
        if candidate not in resolved:
            resolved.append(candidate)
    return resolved


def run_grid_backtest(
    settings: Settings,
    *,
    code: str | None = None,
    codes: Sequence[str] | None = None,
    setup_date: str | None = None,
    start_date: str = MAIN_START_DATE,
    end_date: str | None = None,
    params: dict | None = None,
    plan_capital: float = DEFAULT_PLAN_CAPITAL,
    variants: Sequence[str] | None = None,
    scan: dict[str, Sequence] | None = None,
    slippage: float = DEFAULT_SLIPPAGE,
    report_dir: str | Path | None = None,
    report_date: str | None = None,
    topic: str = DEFAULT_GRID_TOPIC,
) -> dict:
    """网格离线回测的唯一最高层服务入口；CLI 与测试都调它。

    不做事件研究，直接按网格规则做单标的资金模拟：同一建仓日与档位下对比三种
    破网变体，输出参数扫描、推荐默认变体与 Markdown 报告。不读写数据库、不访问
    网络；每次写出带日期的新报告，不覆盖旧报告。
    """
    from app.services.backtest_report import render_grid_report, write_report

    start = engine._validate_iso_date(start_date, "样本开始日")
    end = (
        engine._validate_iso_date(end_date, "样本结束日") if end_date else None
    )
    if end is not None and end < start:
        raise BacktestConfigError("样本结束日不得早于开始日")
    if slippage < 0:
        raise BacktestConfigError("滑点不得为负")
    if plan_capital <= 0:
        raise BacktestConfigError("计划资金必须 > 0")
    setup_date_value = (
        engine._validate_iso_date(setup_date, "建仓日").isoformat()
        if setup_date is not None
        else None
    )

    effective_start = max(start, date.fromisoformat(MAIN_START_DATE))
    effective_start_str = effective_start.isoformat()
    reference_excluded = start < date.fromisoformat(MAIN_START_DATE)
    resolved_params = _resolve_grid_params(params)
    variant_ids = _resolve_variants(variants)
    scan_config = _resolve_scan(scan)

    store = ParquetStore(settings.parquet_dir)
    try:
        latest = store.latest_date()
    except MarketDataError as exc:
        raise BacktestDataError("行情数据读取失败") from exc
    if latest is None:
        raise BacktestDataError("行情数据为空，无法回测")
    latest_date = date.fromisoformat(latest)
    requested_end = end or latest_date
    sample_end_date = min(requested_end, latest_date)
    if sample_end_date < effective_start:
        raise BacktestConfigError("样本区间内没有行情数据")

    load_warmup_days = max(
        LOAD_WARMUP_DAYS, int(resolved_params["rangeWindow"] * 2) + 30
    )
    load_anchor = (
        date.fromisoformat(setup_date_value)
        if setup_date_value is not None
        else effective_start
    )
    load_start = load_anchor - timedelta(days=load_warmup_days)
    if load_start > sample_end_date:
        load_start = effective_start - timedelta(days=load_warmup_days)
    try:
        frame = store.range_frame(load_start.isoformat(), sample_end_date.isoformat())
    except MarketDataError as exc:
        raise BacktestDataError("行情数据读取失败") from exc
    if frame.empty:
        raise BacktestDataError("样本区间内没有行情数据")

    calendar = sorted({str(day) for day in frame["date"].tolist()})
    sample_end = str(frame["date"].max())
    data_as_of = sample_end
    if setup_date_value is not None and setup_date_value > sample_end:
        raise BacktestConfigError("建仓日不得晚于行情最新交易日")

    stocks = engine._build_stocks(frame)
    benchmark_series = engine._build_benchmark(stocks, calendar)
    requested_codes = _normalize_requested_codes(stocks, code, codes)

    stock_results: dict[str, dict] = {}
    for stock_code in requested_codes:
        stock = stocks[stock_code]
        atr_values = _stock_atr_values(stock)
        setup = _select_setup(
            stock,
            calendar,
            setup_date_value,
            effective_start_str,
            sample_end,
            resolved_params,
            float(plan_capital),
            atr_values,
        )
        if setup is None:
            raise BacktestConfigError(
                f"{stock_code} 在样本区间内没有满足网格条件的建仓日"
                "（历史不足 / 格数越界 / ATR% 低于下限 / 资金不足）"
            )
        chosen_setup_date = setup["setupDate"]
        if not (
            effective_start_str <= chosen_setup_date <= sample_end
        ):  # pragma: no cover - 自动选择已过滤
            raise BacktestConfigError(
                f"{stock_code} 的建仓日 {chosen_setup_date} 不在样本区间内"
            )
        sim_dates = [
            day for day in calendar if chosen_setup_date <= day <= sample_end
        ]
        if len(sim_dates) <= 1:
            split_idx = len(sim_dates)
        else:
            split_idx = max(1, int(len(sim_dates) * 0.8))
        in_sample_end = sim_dates[split_idx - 1] if split_idx > 0 else None
        out_of_sample_start = (
            sim_dates[split_idx] if split_idx < len(sim_dates) else None
        )
        benchmark = engine._benchmark_summary(benchmark_series, sim_dates)

        setup_for_sim = dict(setup)
        setup_for_sim["breakoutDropPct"] = resolved_params["breakoutDropPct"]
        variants_result: dict[str, dict] = {}
        for variant in variant_ids:
            simulated = _simulate_variant(
                stock,
                setup_for_sim,
                variant,
                calendar,
                sample_end,
                float(slippage),
                float(plan_capital),
                in_sample_end,
            )
            metrics = dict(simulated["metrics"])
            annualized = metrics.get("annualizedReturn")
            metrics["benchmarkAnnualized"] = benchmark.get("annualized")
            metrics["benchmarkSampleReturn"] = benchmark.get("sampleReturn")
            metrics["excessAnnualized"] = (
                annualized - benchmark["annualized"]
                if annualized is not None and benchmark.get("annualized") is not None
                else None
            )
            variants_result[variant] = {
                "id": variant,
                "label": GRID_VARIANT_LABELS[variant],
                "metrics": metrics,
                "daily": simulated["daily"],
                "trades": simulated["trades"],
                "abandoned": simulated["abandoned"],
                "setupRejectionReason": simulated["setupRejectionReason"],
            }

        comparison = _comparison_rows(variants_result, benchmark)
        recommended = (
            _recommend_variant(comparison)
            if setup["status"] == "ok"
            else None
        )
        threshold = _threshold_info(variants_result, recommended)

        recommended_variant = (
            recommended["variant"]
            if recommended is not None
            else (variant_ids[0] if variant_ids else GRID_VARIANT_STOP_ADD)
        )
        verdict_metrics = (
            variants_result[recommended_variant]["metrics"]
            if recommended_variant in variants_result
            else {}
        )
        verdict = calibration.judge_pass(
            valid_trades=int(threshold["validTrades"]),
            years=int(threshold["yearCount"]),
            out_of_sample_expectancy_r=verdict_metrics.get("outOfSampleReturn"),
            portfolio_annualized=verdict_metrics.get("annualizedReturn"),
            benchmark_annualized=benchmark.get("annualized"),
        )
        sensitivity_rows: list[dict] = []
        if setup["status"] == "ok":
            for slip in SLIPPAGE_SENSITIVITY:
                simulated = _simulate_variant(
                    stock,
                    setup_for_sim,
                    recommended_variant,
                    calendar,
                    sample_end,
                    float(slip),
                    float(plan_capital),
                    in_sample_end,
                )
                metrics = simulated["metrics"]
                sensitivity_rows.append(
                    {
                        "slippage": slip,
                        "totalReturn": metrics.get("totalReturn"),
                        "annualizedReturn": metrics.get("annualizedReturn"),
                        "maxDrawdown": metrics.get("maxDrawdown"),
                        "winRate": metrics.get("winRate"),
                        "tradeCount": metrics.get("tradeCount"),
                    }
                )

        scan_rows = _scan_rows_for_stock(
            stock,
            calendar,
            setup_date_value,
            effective_start_str,
            sample_end,
            resolved_params,
            float(plan_capital),
            scan_config,
            recommended_variant,
            float(slippage),
            in_sample_end,
        )

        stock_results[stock_code] = {
            "code": stock_code,
            "status": setup["status"],
            "rejectionReason": setup.get("rejectionReason"),
            "setup": setup,
            "params": dict(resolved_params),
            "sample": {
                "start": chosen_setup_date,
                "end": sample_end,
                "tradingDays": len(sim_dates),
                "inSampleEnd": in_sample_end,
                "outOfSampleStart": out_of_sample_start,
            },
            "benchmark": benchmark,
            "variants": variants_result,
            "comparison": comparison,
            "recommended": recommended,
            "threshold": threshold,
            "verdict": verdict,
            "slippageSensitivity": sensitivity_rows,
            "scan": scan_rows,
        }

    stock_setup_dates = [
        item["setup"]["setupDate"] for item in stock_results.values()
    ]
    sample_start = (
        min(stock_setup_dates) if stock_setup_dates else effective_start_str
    )
    overall_dates = [day for day in calendar if sample_start <= day <= sample_end]
    if len(overall_dates) <= 1:
        overall_split = len(overall_dates)
    else:
        overall_split = max(1, int(len(overall_dates) * 0.8))
    overall_in_sample_end = (
        overall_dates[overall_split - 1] if overall_split > 0 else None
    )
    overall_out_of_sample_start = (
        overall_dates[overall_split] if overall_split < len(overall_dates) else None
    )
    top_benchmark = engine._benchmark_summary(benchmark_series, overall_dates)

    recommended_top = None
    if len(stock_results) == 1:
        recommended_top = next(iter(stock_results.values()))["recommended"]

    result = {
        "generatedOn": report_date or date.today().isoformat(),
        "topic": topic,
        "dataAsOf": data_as_of,
        "sample": {
            "requestedStart": start.isoformat(),
            "start": sample_start,
            "end": sample_end,
            "tradingDays": len(overall_dates),
            "inSampleEnd": overall_in_sample_end,
            "outOfSampleStart": overall_out_of_sample_start,
            "referenceExcluded": reference_excluded,
            "mainStart": MAIN_START_DATE,
        },
        "benchmark": {
            **top_benchmark,
            "hardFilters": {
                "minBars": 60,
                "minAmount": 50_000_000.0,
                "minClose": 2.0,
                "excludeST": True,
                "excludeSuspended": True,
            },
        },
        "assumptions": {
            "commissionRate": COMMISSION_RATE,
            "stampDutyRate": engine.STAMP_DUTY_RATE,
            "sellFeeRate": SELL_FEE_RATE,
            "defaultSlippage": float(slippage),
            "slippageSensitivity": list(SLIPPAGE_SENSITIVITY),
            "signalTiming": "T 日收盘判定、T+1 开盘成交",
            "limitTolerance": engine.plan_eval_service.LIMIT_TOLERANCE,  # noqa: SLF001
            "variants": [GRID_VARIANT_LABELS[v] for v in variant_ids],
            "planCapital": float(plan_capital),
            "rangeWindow": int(resolved_params["rangeWindow"]),
            "atrMultiplier": float(resolved_params["atrMultiplier"]),
            "minAtrPct": float(resolved_params["minAtrPct"]),
            "breakoutDropPct": float(resolved_params["breakoutDropPct"]),
            "lotSize": grid_rules.LOT_SIZE,
            "gridMinLevels": grid_rules.GRID_MIN_LEVELS,
            "gridMaxLevels": grid_rules.GRID_MAX_LEVELS,
            "priceBasis": grid_rules.PRICE_BASIS,
            "tradingDaysPerYear": TRADING_DAYS_PER_YEAR,
        },
        "params": dict(resolved_params),
        "stocks": stock_results,
        "recommended": recommended_top,
    }

    target_dir = Path(report_dir) if report_dir is not None else None
    if target_dir is None:
        from app.config import PROJECT_ROOT

        target_dir = PROJECT_ROOT / "docs" / "backtest"
    content = render_grid_report(result)
    report_path = write_report(target_dir, result["generatedOn"], topic, content)
    result["reportPath"] = str(report_path)
    return result


__all__ = [
    "DEFAULT_BREAKDOWN_DROP_PCT",
    "DEFAULT_BREAKOUT_DROP_PCT",
    "DEFAULT_GRID_SCAN",
    "DEFAULT_GRID_TOPIC",
    "DEFAULT_PLAN_CAPITAL",
    "GRID_VARIANTS",
    "GRID_VARIANT_LABELS",
    "GRID_VARIANT_CLEAR_ON_BREAK",
    "GRID_VARIANT_STOP_ADD",
    "GRID_VARIANT_STOP_ADD_CLEAR",
    "BacktestConfigError",
    "BacktestDataError",
    "BacktestError",
    "run_grid_backtest",
]
