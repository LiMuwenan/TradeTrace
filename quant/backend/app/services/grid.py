# -*- coding: utf-8 -*-
"""网格计划：上下沿、格距与格数、适用性校验、计划资金与格位台账（08 号票）。

口径（spec《quant 买卖闭环》「交易计划模板与默认参数 → 网格计划」与
`.scratch/trade-plan/03-grid-scope-and-metrics.md`、`09-grid-levels-and-capital.md`）：

- 上下沿：建计划时近 N（默认 60）个有效交易日的最高价 / 最低价为上沿 / 下沿；
  突破用收盘价判定，上沿同时是触顶线；
- 格距 = k × ATR(14)（k 默认取代码常量、建计划时可改）；自下沿起等距向上排档，
  `格数 = floor((上沿 − 下沿) ÷ 格距) + 1`，末档不超过上沿；格数限 4–12 格，
  超出视为区间宽度与波动不匹配并拒绝；
- 适用性：趋势排除（空头排列，或收盘在 MA60 下方且 MA60 下行）、区间往返 ≥ 2 次、
  MA20/MA60 走平或纠缠、ATR(14)/收盘价高于下限、布林带宽中高区间；估值分位仅作
  加分参考，不作硬条件。阈值全部是代码常量（未校准，等待回测校准回写）；
- 计划资金：用户必填（元），每格预算 = 计划资金 ÷ 格数，每档股数 =
  `floor(每格预算 ÷ 该档价格 ÷ 100) × 100`；任一档不足一手则拒绝；
- 空仓起步：首个买入档 = 现价下方最近的一档（现价恰落档位取该档），全部档位初始
  格位状态为待买（`pending_buy`）。

本模块只读行情、不落库；预览与创建共用 `compute_grid`，保证同一输入得到同一结果。
价格口径与计划求值一致：统一使用后复权价（ADR 0005）。
"""
from __future__ import annotations

import copy
import math
import statistics

from app.services import indicators
from app.services.signals import trading_bars
from app.storage.parquet_store import MarketDataError, ParquetStore

PRICE_BASIS = "后复权"

# 上下沿窗口与格距系数默认值（模板参数默认值引用这里，改一处即可）
GRID_UPPER_LOWER_WINDOW = 60
GRID_ATR_WINDOW = 14
GRID_STEP_ATR_MULT = 1.0

# 格数硬约束
GRID_MIN_LEVELS = 4
GRID_MAX_LEVELS = 12
LOT_SIZE = 100

# 适用性阈值（代码常量，可校准；回测通过后由 13 号票回写）
GRID_MA_SHORT_WINDOW = 5
GRID_MA_MID_WINDOW = 20
GRID_MA_LONG_WINDOW = 60
GRID_MA_SLOPE_LOOKBACK = 5
GRID_MA_FLAT_PCT = 1.0
GRID_MA_ENTANGLE_PCT = 3.0
GRID_ROUND_TRIP_ZONE_PCT = 0.25
GRID_MIN_ROUND_TRIPS = 2
GRID_MIN_ATR_PCT = 1.5
GRID_BOLLINGER_WINDOW = 20
GRID_BOLLINGER_MULT = 2.0
GRID_MIN_BOLLINGER_BANDWIDTH_PCT = 8.0

# 格位状态（09 号票在此台账上推进）
GRID_LEVEL_PENDING_BUY = "pending_buy"
GRID_LEVEL_BOUGHT_WAIT_SELL = "bought_wait_sell"
GRID_LEVEL_STATUS_LABELS = {
    GRID_LEVEL_PENDING_BUY: "待买",
    GRID_LEVEL_BOUGHT_WAIT_SELL: "已买待卖",
}

# 破网变体（09 号票；默认值等待 01 / 12 回测校准后回写）
GRID_BREAKOUT_STOP_ADD = "stop_add"
GRID_BREAKOUT_STOP_AND_CLEAR = "stop_and_clear"
GRID_BREAKOUT_CLEAR_ON_BREAK = "clear_on_break"
GRID_BREAKOUT_VARIANTS = (
    GRID_BREAKOUT_STOP_ADD,
    GRID_BREAKOUT_STOP_AND_CLEAR,
    GRID_BREAKOUT_CLEAR_ON_BREAK,
)
GRID_BREAKOUT_VARIANT_LABELS = {
    GRID_BREAKOUT_STOP_ADD: "破下沿只停止加仓",
    GRID_BREAKOUT_STOP_AND_CLEAR: "停止加仓并在再跌 X% 时清仓",
    GRID_BREAKOUT_CLEAR_ON_BREAK: "破下沿清仓",
}
GRID_BREAKOUT_DEFAULT_DROP_PCT = 5.0

_STORAGE_KEYS = (
    "priceBasis",
    "asOfDate",
    "upper",
    "lower",
    "atr",
    "atrPct",
    "step",
    "levelCount",
    "currentPrice",
    "firstBuyLevel",
    "firstBuyPrice",
    "totalBudget",
    "perLevelBudget",
    "perLevelPct",
    "levels",
)


class GridInputError(ValueError):
    """计划资金等入参不合法；消息可直接展示。"""


def resolve_plan_capital(raw: object) -> float:
    """校验并归一计划资金（元）：必填、数值、大于 0。"""
    if raw is None or raw == "":
        raise GridInputError("网格计划必须填写计划资金（元）")
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise GridInputError("计划资金必须是数字（元）")
    value = float(raw)
    if not math.isfinite(value):
        raise GridInputError("计划资金必须是数字（元）")
    value = round(value, 2)
    if value <= 0:
        raise GridInputError("计划资金必须大于 0（元）")
    return value


def _finite(value: object) -> float | None:
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _round(value: float | None, digits: int = 4) -> float | None:
    if value is None:
        return None
    return round(float(value), digits)


def _insufficient_grid(plan_capital: float, reason: str) -> dict:
    return {
        "priceBasis": PRICE_BASIS,
        "asOfDate": None,
        "upper": None,
        "lower": None,
        "atr": None,
        "atrPct": None,
        "step": None,
        "levelCount": None,
        "currentPrice": None,
        "firstBuyLevel": None,
        "firstBuyPrice": None,
        "totalBudget": plan_capital,
        "perLevelBudget": None,
        "perLevelPct": None,
        "levels": [],
        "applicability": {
            "ok": False,
            "checks": [],
            "reasons": [reason],
            "bonus": {
                "key": "valuation",
                "label": "底部估值分位",
                "detail": "仅作加分参考，不作硬条件",
            },
        },
        "gridCount": {
            "ok": None,
            "count": None,
            "min": GRID_MIN_LEVELS,
            "max": GRID_MAX_LEVELS,
            "error": None,
        },
        "capital": {"ok": None, "error": None},
        "errors": [reason],
        "ok": False,
    }


def _check(key: str, label: str, passed: bool, detail: str, reason: str | None = None, *, hard: bool = True) -> dict:
    return {
        "key": key,
        "label": label,
        "hard": hard,
        "passed": passed,
        "detail": detail,
        "reason": None if passed else reason,
    }


def _applicability(
    bars: list[dict],
    *,
    range_window: int,
    upper: float,
    lower: float,
    close: float,
    atr_value: float,
) -> dict:
    """网格适用性校验：返回检查项、硬条件失败原因与估值加分说明。"""
    checks: list[dict] = []

    ma_short = indicators.moving_average(bars, GRID_MA_SHORT_WINDOW, "adjClose")[-1]
    ma_mid = indicators.moving_average(bars, GRID_MA_MID_WINDOW, "adjClose")[-1]
    ma_long = indicators.moving_average(bars, GRID_MA_LONG_WINDOW, "adjClose")[-1]
    slope_mid = indicators.ma_slope(
        bars,
        GRID_MA_MID_WINDOW,
        GRID_MA_SLOPE_LOOKBACK,
        field="adjClose",
        flat_pct=GRID_MA_FLAT_PCT,
    )[-1]
    slope_long_flat = indicators.ma_slope(
        bars,
        GRID_MA_LONG_WINDOW,
        GRID_MA_SLOPE_LOOKBACK,
        field="adjClose",
        flat_pct=GRID_MA_FLAT_PCT,
    )[-1]
    slope_long_raw = indicators.ma_slope(
        bars,
        GRID_MA_LONG_WINDOW,
        GRID_MA_SLOPE_LOOKBACK,
        field="adjClose",
        flat_pct=0.0,
    )[-1]

    # 1) 趋势排除：空头排列，或收盘在 MA60 下方且 MA60 下行
    if ma_short is None or ma_mid is None or ma_long is None:
        checks.append(
            _check(
                "trend",
                "趋势排除",
                False,
                "均线数据不足，无法判断均线排列",
                "均线数据不足，无法判断是否空头排列",
            )
        )
    else:
        bear = ma_short < ma_mid < ma_long
        below_long = close < ma_long
        long_down = (
            slope_long_raw is not None
            and slope_long_raw.direction == indicators.MA_SLOPE_DOWN
        )
        trend_ok = not bear and not (below_long and long_down)
        if bear:
            reason = "均线空头排列（MA5 < MA20 < MA60），不适合开网格"
        elif below_long and long_down:
            reason = "收盘在 MA60 下方且 MA60 下行，不适合开网格"
        else:
            reason = None
        alignment = "空头排列" if bear else ("多头排列" if ma_short > ma_mid > ma_long else "交错")
        detail = (
            f"MA5 {ma_short:.2f} / MA20 {ma_mid:.2f} / MA60 {ma_long:.2f}，{alignment}；"
            f"收盘 {close:.2f}，MA60 斜率 "
            f"{'不可用' if slope_long_raw is None else f'{slope_long_raw.change_pct:+.2f}%'}"
        )
        checks.append(_check("trend", "趋势排除", trend_ok, detail, reason))

    # 2) 区间往返：近 N 日收盘在上下沿区间内至少往返 2 次
    range_width = upper - lower
    round_trips = 0
    if range_width > 0:
        zone = range_width * GRID_ROUND_TRIP_ZONE_PCT
        low_edge = lower + zone
        high_edge = upper - zone
        last_zone: str | None = None
        legs = 0
        for bar in bars[-range_window:]:
            value = _finite(bar.get("adjClose"))
            if value is None:
                continue
            if value <= low_edge:
                zone_label = "L"
            elif value >= high_edge:
                zone_label = "H"
            else:
                continue
            if last_zone is None:
                last_zone = zone_label
            elif zone_label != last_zone:
                legs += 1
                last_zone = zone_label
        round_trips = legs // 2
    round_ok = range_width > 0 and round_trips >= GRID_MIN_ROUND_TRIPS
    if range_width <= 0:
        round_reason = "近区间最高价与最低价相同，无法形成网格区间"
    else:
        round_reason = (
            f"近 {range_window} 日价格在高低区间内仅往返 {round_trips} 次，"
            f"少于 {GRID_MIN_ROUND_TRIPS} 次"
        )
    checks.append(
        _check(
            "round_trips",
            "区间往返次数",
            round_ok,
            f"近 {range_window} 日区间内往返 {round_trips} 次（至少 {GRID_MIN_ROUND_TRIPS} 次）",
            None if round_ok else round_reason,
        )
    )

    # 3) MA20 / MA60 走平或纠缠
    if ma_mid is None or ma_long is None or slope_mid is None or slope_long_flat is None:
        checks.append(
            _check(
                "ma_flat",
                "MA20/MA60 走平或纠缠",
                False,
                "均线斜率数据不足",
                "MA20/MA60 斜率数据不足，无法判断是否走平或纠缠",
            )
        )
    else:
        gap_pct = abs(ma_mid - ma_long) / ma_long * 100 if ma_long > 0 else float("inf")
        entangled = gap_pct <= GRID_MA_ENTANGLE_PCT
        mid_flat = slope_mid.direction == indicators.MA_SLOPE_FLAT
        long_flat = slope_long_flat.direction == indicators.MA_SLOPE_FLAT
        flat_ok = entangled or (mid_flat and long_flat)
        detail = (
            f"MA20 {ma_mid:.2f}（斜率 {slope_mid.change_pct:+.2f}%），"
            f"MA60 {ma_long:.2f}（斜率 {slope_long_flat.change_pct:+.2f}%），"
            f"间距 {gap_pct:.2f}%（纠缠阈值 {GRID_MA_ENTANGLE_PCT:g}%）"
        )
        checks.append(
            _check(
                "ma_flat",
                "MA20/MA60 走平或纠缠",
                flat_ok,
                detail,
                None if flat_ok else "MA20/MA60 既未走平也未纠缠，区间特征不足",
            )
        )

    # 4) 波动够格：ATR(14)/收盘价高于下限
    atr_pct = atr_value / close * 100 if close > 0 else 0.0
    atr_ok = atr_pct >= GRID_MIN_ATR_PCT
    checks.append(
        _check(
            "atr_level",
            "ATR(14)/收盘价",
            atr_ok,
            f"ATR(14)/收盘 = {atr_pct:.2f}%（下限 {GRID_MIN_ATR_PCT:g}%）",
            None
            if atr_ok
            else f"ATR(14)/收盘 {atr_pct:.2f}% 低于下限 {GRID_MIN_ATR_PCT:g}%",
        )
    )

    # 5) 布林带宽处于中高区间
    closes = [
        value
        for value in (_finite(bar.get("adjClose")) for bar in bars[-GRID_BOLLINGER_WINDOW:])
        if value is not None
    ]
    bandwidth = None
    if len(closes) >= GRID_BOLLINGER_WINDOW:
        mid = sum(closes) / len(closes)
        if mid > 0:
            std = statistics.pstdev(closes)
            bandwidth = 2 * GRID_BOLLINGER_MULT * std / mid * 100
    band_ok = bandwidth is not None and bandwidth >= GRID_MIN_BOLLINGER_BANDWIDTH_PCT
    if bandwidth is None:
        band_detail = "布林带宽数据不足"
        band_reason = "布林带宽数据不足，无法判断是否处于中高区间"
    else:
        band_detail = (
            f"布林带宽({GRID_BOLLINGER_WINDOW},{GRID_BOLLINGER_MULT:g}) = {bandwidth:.2f}%"
            f"（中高区间下限 {GRID_MIN_BOLLINGER_BANDWIDTH_PCT:g}%）"
        )
        band_reason = (
            f"布林带宽 {bandwidth:.2f}% 未处于中高区间"
            f"（下限 {GRID_MIN_BOLLINGER_BANDWIDTH_PCT:g}%）"
        )
    checks.append(
        _check(
            "bollinger_bandwidth",
            "布林带宽",
            band_ok,
            band_detail,
            None if band_ok else band_reason,
        )
    )

    bonus = {
        "key": "valuation",
        "label": "底部估值分位",
        "detail": "仅作加分参考，不作硬条件",
    }
    reasons = [
        check["reason"]
        for check in checks
        if check["hard"] and not check["passed"] and check["reason"]
    ]
    return {
        "ok": not reasons,
        "checks": checks,
        "reasons": reasons,
        "bonus": bonus,
    }


def _lot_shares(per_level_budget: float, price: float) -> int:
    if price <= 0 or per_level_budget <= 0:
        return 0
    lots = math.floor(per_level_budget / price / LOT_SIZE + 1e-9)
    return max(0, int(lots) * LOT_SIZE)


def compute_grid(
    settings,
    code: str,
    params: dict,
    plan_capital: float,
    as_of_date: str,
) -> dict:
    """计算网格预览（含诊断信息）；预览与创建共用，不落库。"""
    range_window = int(params.get("rangeWindow", GRID_UPPER_LOWER_WINDOW))
    atr_mult = float(params.get("atrMultiplier", GRID_STEP_ATR_MULT))

    try:
        raw_series = ParquetStore(settings.parquet_dir).series(code, None, as_of_date)
    except (MarketDataError, OSError):
        raw_series = []
    bars = [
        bar
        for bar in trading_bars(raw_series)
        if all(
            _finite(bar.get(field)) is not None
            for field in ("adjHigh", "adjLow", "adjClose")
        )
    ]
    latest_date = str(bars[-1]["date"]) if bars else None

    required = max(range_window, GRID_MA_LONG_WINDOW + GRID_MA_SLOPE_LOOKBACK)
    if len(bars) < required:
        reason = (
            f"行情数据不足：网格计划至少需要 {required} 个有效交易日的日线，"
            f"当前只有 {len(bars)} 个"
        )
        return _insufficient_grid(plan_capital, reason)

    window_bars = bars[-range_window:]
    upper = round(max(_finite(bar["adjHigh"]) for bar in window_bars), 4)
    lower = round(min(_finite(bar["adjLow"]) for bar in window_bars), 4)
    close = _finite(bars[-1]["adjClose"])
    atr_values = indicators.atr(bars, GRID_ATR_WINDOW)
    atr_value = _finite(atr_values[-1]) if atr_values else None
    if close is None or close <= 0 or atr_value is None or atr_value <= 0:
        reason = "行情数据不足：无法计算 ATR(14) 与现价，不能生成网格计划"
        return _insufficient_grid(plan_capital, reason)

    step = round(atr_mult * atr_value, 4)
    if step <= 0:
        reason = "格距过小：格距系数 k × ATR(14) 必须大于 0"
        result = _insufficient_grid(plan_capital, reason)
        result["atr"] = _round(atr_value)
        result["atrPct"] = _round(atr_value / close * 100, 2)
        result["currentPrice"] = _round(close)
        result["asOfDate"] = latest_date
        return result

    raw_count = (upper - lower) / step
    level_count = int(math.floor(raw_count + 1e-9)) + 1
    count_ok = GRID_MIN_LEVELS <= level_count <= GRID_MAX_LEVELS
    if level_count > GRID_MAX_LEVELS:
        count_error = (
            f"区间宽度与波动不匹配：格数 {level_count} 超过上限 {GRID_MAX_LEVELS} 格，"
            "请增大格距系数 k 以放宽格距，或更换标的"
        )
    elif level_count < GRID_MIN_LEVELS:
        count_error = (
            f"区间宽度与波动不匹配：格数 {level_count} 少于下限 {GRID_MIN_LEVELS} 格，"
            "请减小格距系数 k 以收紧格距，或更换标的"
        )
    else:
        count_error = None
    grid_count = {
        "ok": count_ok,
        "count": level_count,
        "min": GRID_MIN_LEVELS,
        "max": GRID_MAX_LEVELS,
        "error": count_error,
    }

    per_level_budget = plan_capital / level_count if level_count > 0 else 0.0
    levels: list[dict] = []
    if count_ok:
        for index in range(1, level_count + 1):
            price = round(lower + (index - 1) * step, 4)
            if price > upper:
                price = upper
            levels.append(
                {
                    "level": index,
                    "price": price,
                    "shares": _lot_shares(per_level_budget, price),
                    "status": GRID_LEVEL_PENDING_BUY,
                    "statusLabel": GRID_LEVEL_STATUS_LABELS[GRID_LEVEL_PENDING_BUY],
                    "heldShares": 0,
                }
            )

    first_buy = None
    if levels:
        for item in levels:
            if item["price"] <= close + 1e-9:
                first_buy = item
    first_buy_level = None if first_buy is None else first_buy["level"]
    first_buy_price = None if first_buy is None else first_buy["price"]

    if count_ok:
        insufficient = [item for item in levels if item["shares"] < LOT_SIZE]
        if insufficient:
            worst = insufficient[0]
            capital_ok = False
            capital_error = (
                "每格资金不足以买入一手，请提高计划资金或减少格数"
                f"（第 {worst['level']} 档 {worst['price']:.2f} 元，"
                f"每格预算 {per_level_budget:.2f} 元）"
            )
        else:
            capital_ok = True
            capital_error = None
    else:
        capital_ok = None
        capital_error = None
    capital = {"ok": capital_ok, "error": capital_error}

    applicability = _applicability(
        bars,
        range_window=range_window,
        upper=upper,
        lower=lower,
        close=close,
        atr_value=atr_value,
    )

    errors: list[str] = []
    if not applicability["ok"]:
        errors.extend(applicability["reasons"])
    if not count_ok and count_error:
        errors.append(count_error)
    if capital_ok is False and capital_error:
        errors.append(capital_error)

    return {
        "priceBasis": PRICE_BASIS,
        "asOfDate": latest_date,
        "upper": upper,
        "lower": lower,
        "atr": _round(atr_value),
        "atrPct": _round(atr_value / close * 100, 2),
        "step": step,
        "levelCount": level_count,
        "currentPrice": _round(close),
        "firstBuyLevel": first_buy_level,
        "firstBuyPrice": first_buy_price,
        "totalBudget": plan_capital,
        "perLevelBudget": _round(per_level_budget, 2),
        "perLevelPct": _round(100 / level_count, 2) if level_count > 0 else None,
        "levels": levels,
        "applicability": applicability,
        "gridCount": grid_count,
        "capital": capital,
        "errors": errors,
        "ok": not errors,
    }


def storage_payload(grid: dict) -> dict:
    """从计算/预览结果中取出落库的档位与初始格位台账（全部待买）。"""
    return {key: copy.deepcopy(grid.get(key)) for key in _STORAGE_KEYS}


# --- 运行态格位台账（09 号票） ---------------------------------------------

_EPS = 1e-9


def ensure_ledger(grid: dict) -> dict:
    """补齐运行态字段：挂单列表、待买边沿、破网状态。

    建档时只落静态档位与初始格位；`buyArmed` 首次求值时按建计划现价与
    首个买入档初始化：低于现价的档位视为「等待下跌触档」，高于现价的档位
    视为未站上（不触发），现价恰好落档的首个买入档允许建计划当日触发。
    """
    if not isinstance(grid.get("pendingOrders"), list):
        grid["pendingOrders"] = []
    armed = grid.get("buyArmed")
    if not isinstance(armed, dict):
        armed = {}
        grid["buyArmed"] = armed
    current = _finite(grid.get("currentPrice"))
    first_buy = grid.get("firstBuyLevel")
    for level in grid.get("levels") or []:
        key = str(level.get("level"))
        if key in armed and armed[key] is not None:
            continue
        price = _finite(level.get("price"))
        if price is None or current is None:
            armed[key] = level.get("status") == GRID_LEVEL_PENDING_BUY
        elif price < current - _EPS:
            armed[key] = True
        elif abs(price - current) <= _EPS and level.get("level") == first_buy:
            armed[key] = True
        else:
            armed[key] = False
    if "breakoutState" not in grid:
        grid["breakoutState"] = None
    return grid


def find_level(grid: dict, level_number: int) -> dict | None:
    for item in grid.get("levels") or []:
        if int(item.get("level")) == int(level_number):
            return item
    return None


def set_level_status(level: dict, status: str, held_shares: int | None = None) -> None:
    level["status"] = status
    level["statusLabel"] = GRID_LEVEL_STATUS_LABELS.get(status, status)
    if held_shares is not None:
        level["heldShares"] = int(held_shares)


def next_sell_target(grid: dict, level_number: int) -> tuple[float, int | None] | None:
    """L_i 买入的一份在 L_{i+1} 卖出；最后一档以触顶线（上沿）为卖出目标。"""
    levels = sorted(grid.get("levels") or [], key=lambda item: int(item["level"]))
    index = next(
        (
            position
            for position, item in enumerate(levels)
            if int(item.get("level")) == int(level_number)
        ),
        None,
    )
    if index is None:
        return None
    if index + 1 < len(levels):
        nxt = levels[index + 1]
        price = _finite(nxt.get("price"))
        return None if price is None else (price, int(nxt["level"]))
    upper = _finite(grid.get("upper"))
    return None if upper is None else (upper, None)


def can_buy_new_level(grid: dict) -> bool:
    """是否还有可买档位与剩余计划资金（满格 / 资金用尽后只留卖出提醒）。"""
    levels = grid.get("levels") or []
    pending = [
        item
        for item in levels
        if item.get("status") == GRID_LEVEL_PENDING_BUY
        and int(item.get("shares") or 0) > 0
    ]
    if not pending:
        return False
    total_budget = _finite(grid.get("totalBudget"))
    if total_budget is None:
        return True
    spent = 0.0
    for item in levels:
        if item.get("status") == GRID_LEVEL_BOUGHT_WAIT_SELL:
            spent += int(item.get("heldShares") or 0) * float(item.get("price") or 0)
    for order in grid.get("pendingOrders") or []:
        if order.get("action") == "buy":
            spent += int(order.get("shares") or 0) * float(order.get("price") or 0)
    return spent < total_budget - 1e-6


def clear_all_holdings(grid: dict) -> list[dict]:
    """清掉台账中剩余持仓并撤掉全部挂单，返回被清掉的档位（供离场提醒载荷）。"""
    ensure_ledger(grid)
    cleared: list[dict] = []
    for item in grid.get("levels") or []:
        held = int(item.get("heldShares") or 0)
        if item.get("status") == GRID_LEVEL_BOUGHT_WAIT_SELL or held > 0:
            shares = held or int(item.get("shares") or 0)
            cleared.append(
                {
                    "level": int(item.get("level")),
                    "label": f"第 {int(item.get('level'))} 档",
                    "price": _round(item.get("price")),
                    "shares": shares,
                    "action": "sell",
                }
            )
            set_level_status(item, GRID_LEVEL_PENDING_BUY, 0)
        grid["buyArmed"][str(item.get("level"))] = False
    grid["pendingOrders"] = []
    return cleared


def apply_manual_level_fix(
    grid: dict, level_number: int, filled: bool
) -> tuple[dict, bool, dict]:
    """手动改回未成交 / 补记成交：只改本地台账，不产生推送、不重复占额度。"""
    updated = copy.deepcopy(grid)
    ensure_ledger(updated)
    level = find_level(updated, level_number)
    if level is None:
        raise KeyError(level_number)
    orders = updated.get("pendingOrders") or []
    if filled:
        target_shares = int(level.get("shares") or 0)
        set_level_status(level, GRID_LEVEL_BOUGHT_WAIT_SELL, target_shares)
        updated["pendingOrders"] = [
            order
            for order in orders
            if not (
                order.get("action") == "buy"
                and int(order.get("level") or 0) == int(level_number)
            )
        ]
        updated["buyArmed"][str(level_number)] = False
    else:
        set_level_status(level, GRID_LEVEL_PENDING_BUY, 0)
        updated["pendingOrders"] = [
            order
            for order in orders
            if int(order.get("level") or 0) != int(level_number)
        ]
        updated["buyArmed"][str(level_number)] = True
    changed = updated != grid
    return updated, changed, level
