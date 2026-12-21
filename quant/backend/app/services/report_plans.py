# -*- coding: utf-8 -*-
"""日报的交易计划区块：计划提醒（`planAlerts`）与持有中计划（`holdingPlans`）。

口径（spec《quant 买卖闭环》「日报整合」与 07 号票）：

- `planAlerts`：当日全部计划提醒事件（`entry_alert` / `exit_alert`），无论是否推送成功、
  是否因超每日上限被跳过，都不与规则 `triggers` 混；载荷取自求值时写入的事件 payload；
- `holdingPlans`：当前 `status='holding'` 的计划（含网格运行态），每项带快照真实成本、
  最新收盘、距止损 / 止盈线百分比与是否已触发离场（待确认）；
- 持仓成本与新鲜度复用 `holdings.current_holdings`，不另存一份；价格、止损与止盈线沿用
  计划求值同一套后复权口径与共享指标；没有快照时成本为空并标记，不编造 0 或盈亏。
"""
from __future__ import annotations

import json
import math
from zoneinfo import ZoneInfo

from app.config import Settings
from app.services import holdings as holdings_service
from app.services import indicators, plan_eval, plan_templates
from app.services import plans as plans_service
from app.services.signals import trading_bars
from app.storage import plan_store
from app.storage.holdings_store import parse_utc
from app.storage.meta_db import connect
from app.storage.parquet_store import ParquetStore

PRICE_BASIS = "后复权"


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
    number = round(float(value), digits)
    return 0.0 if number == 0 else number


def _json_object(text: object) -> dict:
    try:
        value = json.loads(str(text))
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def build_sections(
    settings: Settings, trade_date: str, names: dict[str, str] | None = None
) -> dict:
    """组装日报的 `planAlerts` 与 `holdingPlans` 两个区块。"""
    name_map = names or {}
    conn = connect(settings.meta_dir, settings.timezone)
    try:
        alerts = _plan_alerts(conn, trade_date, name_map)
        holding_rows = plan_store.list_plans(
            conn, status=plans_service.STATUS_HOLDING
        )
        exit_triggered = {
            plan["id"]: _exit_alert_triggered(conn, plan)
            for plan in holding_rows
        }
    finally:
        conn.close()
    return {
        "planAlerts": alerts,
        "holdingPlans": _holding_plans(
            settings, holding_rows, trade_date, name_map, exit_triggered
        ),
    }


def _exit_alert_triggered(conn, plan: dict) -> bool:
    """只有 action 为 exit 的离场提醒才算「已触发离场（待确认）」；网格卖出提醒不算。"""
    event = plan_store.latest_event(conn, plan["id"], plans_service.EVENT_EXIT_ALERT)
    if event is None:
        return False
    action = (event.get("payload") or {}).get("action")
    return action in (None, "exit")


# --- 计划提醒 ---------------------------------------------------------------


def _plan_alerts(conn, trade_date: str, names: dict[str, str]) -> list[dict]:
    rows = conn.execute(
        """
        SELECT e.id, e.plan_id, e.trade_date, e.event_type, e.payload,
               e.pushed_at, e.push_channel, p.code, p.template
        FROM plan_event e
        JOIN trade_plan p ON p.id = e.plan_id
        WHERE e.trade_date = ? AND e.event_type IN (?, ?)
        ORDER BY e.id
        """,
        (
            trade_date,
            plans_service.EVENT_ENTRY_ALERT,
            plans_service.EVENT_EXIT_ALERT,
        ),
    ).fetchall()
    return [_alert_item(row, names) for row in rows]


def _alert_item(row, names: dict[str, str]) -> dict:
    payload = _json_object(row["payload"])
    spec = plan_templates.get_template(row["template"])
    action = payload.get("action") or (
        "exit"
        if row["event_type"] == plans_service.EVENT_EXIT_ALERT
        else "entry"
    )  # 网格卖出提醒在 payload 里记为 sell，清仓 / 波段离场记为 exit
    conditions = [
        item for item in (payload.get("conditions") or []) if isinstance(item, dict)
    ]
    template_label = (
        payload.get("templateLabel")
        or (spec["label"] if spec else None)
        or row["template"]
    )
    return {
        "id": int(row["id"]),
        "planId": int(row["plan_id"]),
        "eventType": row["event_type"],
        "tradeDate": row["trade_date"],
        "action": action,
        "code": row["code"],
        "name": names.get(row["code"]) or str(payload.get("name") or ""),
        "template": row["template"],
        "templateLabel": template_label,
        "templateType": spec["type"] if spec else None,
        "priceBasis": payload.get("priceBasis") or PRICE_BASIS,
        "summary": payload.get("summary") or _condition_summary(conditions),
        "conditions": conditions,
        "entryRef": _finite(payload.get("entryRef")),
        "initialStop": _finite(payload.get("initialStop")),
        "targetPrice": _finite(payload.get("targetPrice")),
        "trailingLine": _finite(payload.get("trailingLine")),
        "riskPerShare": _finite(payload.get("riskPerShare")),
        "entryDate": payload.get("entryDate"),
        "entryPrice": _finite(payload.get("entryPrice")),
        "levels": _payload_levels(payload),
        "holdingsAsOf": payload.get("holdingsAsOf") or None,
        "holdingsStale": bool(payload.get("holdingsStale")),
        "pushed": bool(row["pushed_at"]),
        "pushedAt": row["pushed_at"],
        "pushChannel": row["push_channel"],
    }


def _condition_summary(conditions: list[dict]) -> str:
    labels = [str(item.get("label") or "") for item in conditions]
    return "；".join(label for label in labels if label)


def _payload_levels(payload: dict) -> list[dict]:
    """网格等模板的档位信息（若载荷带了档位列表），原样保留给页面与推送。"""
    for key in ("levels", "gridLevels", "orders"):
        value = payload.get(key)
        if isinstance(value, list):
            return [item for item in value if isinstance(item, dict)]
    return []


# --- 持有中计划 -------------------------------------------------------------


def _holding_plans(
    settings: Settings,
    plans: list[dict],
    trade_date: str,
    names: dict[str, str],
    exit_triggered: dict[int, bool],
) -> list[dict]:
    if not plans:
        return []

    current = holdings_service.current_holdings(settings)
    synced = bool(current["synced"])
    stale = bool(current["stale"]) if synced else False
    as_of = None
    if synced and current.get("generatedAt"):
        as_of = (
            parse_utc(current["generatedAt"])
            .astimezone(ZoneInfo(settings.timezone))
            .date()
            .isoformat()
        )
    by_code = {item["code"]: item for item in current["items"]} if synced else {}

    store = ParquetStore(settings.parquet_dir)
    series_cache: dict[str, list[dict]] = {}
    items: list[dict] = []
    for plan in plans:
        code = plan["code"]
        raw_series = series_cache.get(code)
        if raw_series is None:
            raw_series = store.series(code, None, trade_date)
            series_cache[code] = raw_series
        bars = trading_bars(raw_series)
        price = _price_lines(plan, bars)
        held = by_code.get(code)
        spec = plan_templates.get_template(plan["template"])
        items.append(
            {
                "planId": plan["id"],
                "code": code,
                "name": names.get(code)
                or (held.get("name") if held else "")
                or "",
                "template": plan["template"],
                "templateLabel": spec["label"] if spec else plan["template"],
                "templateType": spec["type"] if spec else None,
                "entryDate": plan["entry_date"],
                "entrySource": plan["entry_source"],
                "priceBasis": PRICE_BASIS,
                "cost": _round(held["avgCost"], 4) if held else None,
                "shares": int(held["shares"]) if held else None,
                "latestClose": price["latestClose"],
                "closeDate": price["closeDate"],
                "initialStop": price["initialStop"],
                "trailingLine": price["trailingLine"],
                "stopLine": price["stopLine"],
                "targetPrice": price["targetPrice"],
                "stopDistancePct": price["stopDistancePct"],
                "targetDistancePct": price["targetDistancePct"],
                "exitTriggered": bool(exit_triggered.get(plan["id"])),
                "holdingsSynced": synced,
                "holdingsAsOf": as_of,
                "holdingsStale": stale,
                "inSnapshot": held is not None,
            }
        )
    return items


def _price_lines(plan: dict, bars: list[dict]) -> dict:
    """最新收盘与距止损 / 止盈线百分比；无行情或无入场日时对应字段为空。"""
    empty = {
        "latestClose": None,
        "closeDate": None,
        "initialStop": None,
        "trailingLine": None,
        "stopLine": None,
        "targetPrice": None,
        "stopDistancePct": None,
        "targetDistancePct": None,
    }
    if not bars:
        return empty
    idx = len(bars) - 1
    close = _finite(bars[idx].get("adjClose"))
    if close is None:
        return empty
    close_date = str(bars[idx]["date"])
    result = {**empty, "latestClose": _round(close), "closeDate": close_date}

    entry_date = plan.get("entry_date")
    if not entry_date or str(entry_date) > close_date:
        return result
    entry_idx = _entry_index(bars, str(entry_date))
    if entry_idx is None or entry_idx > idx:
        return result

    lines = _swing_lines(plan, bars, idx, entry_idx)
    result.update(lines)
    if result["stopLine"] is not None and close > 0:
        result["stopDistancePct"] = _round(
            (close - result["stopLine"]) / close * 100, 2
        )
    if result["targetPrice"] is not None and close > 0:
        result["targetDistancePct"] = _round(
            (result["targetPrice"] - close) / close * 100, 2
        )
    return result


def _entry_index(bars: list[dict], entry_date: str) -> int | None:
    found: int | None = None
    for index, bar in enumerate(bars):
        if str(bar["date"]) <= entry_date:
            found = index
        else:
            break
    return found


def _swing_lines(plan: dict, bars: list[dict], idx: int, entry_idx: int) -> dict:
    """初始止损、移动止盈线与 +1R 目标；与 `plan_eval` 的离场求值同一口径。"""
    entry_price = _finite(bars[entry_idx].get("adjClose"))
    if entry_price is None:
        return {}
    initial_stop = plan_eval._initial_stop_at_entry(
        plan, bars, entry_idx, entry_price
    )
    risk = (
        entry_price - initial_stop
        if initial_stop is not None and entry_price > initial_stop
        else None
    )
    target_price = entry_price + risk if risk is not None else None
    closes = [_finite(bars[i].get("adjClose")) for i in range(entry_idx, idx + 1)]
    highest = (
        max(value for value in closes if value is not None)
        if closes and all(value is not None for value in closes)
        else None
    )
    trailing_line = _trailing_line(plan, bars, idx, highest)
    stops = [value for value in (initial_stop, trailing_line) if value is not None]
    stop_line = max(stops) if stops else None
    return {
        "initialStop": _round(initial_stop),
        "trailingLine": _round(trailing_line),
        "stopLine": _round(stop_line),
        "targetPrice": _round(target_price),
    }


def _trailing_line(
    plan: dict, bars: list[dict], idx: int, highest: float | None
) -> float | None:
    params = plan.get("params") or {}
    trailing_type = params.get("trailingType")
    if trailing_type == plan_templates.TRAILING_MA_BREAK:
        window = int(params["trailingMaWindow"])
        mas = indicators.moving_average(bars, window, "adjClose")
        return _finite(mas[idx]) if idx < len(mas) else None
    if trailing_type == plan_templates.TRAILING_CHANDELIER:
        atr_values = indicators.atr(bars)
        atr_now = _finite(atr_values[idx]) if idx < len(atr_values) else None
        if atr_now is None or highest is None:
            return None
        return highest - float(params["chandelierAtrMult"]) * atr_now
    if trailing_type == plan_templates.TRAILING_DRAWDOWN:
        if highest is None or highest <= 0:
            return None
        pct = float(params["trailingDrawdownPct"])
        return highest * (1 - pct / 100)
    return None
