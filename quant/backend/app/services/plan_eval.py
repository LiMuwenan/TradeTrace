# -*- coding: utf-8 -*-
"""波段交易计划每日求值与提醒投递（06 号票）。

口径（spec《quant 买卖闭环》「计划求值、格位台账与提醒」与 01/02/05/07 决策票）：

- 只求值未结束的**波段**计划（网格由 09 号票接入）；
- 待入场计划从建档交易日起，每日收盘按模板入场确认条件求边沿：由不满足→满足写一条
  `entry_alert` 并置 `triggered`；持续满足不重复；回落后再满足是新边沿；
  - 入场提醒次日开盘触涨停（01 成交口径）→ 本次信号作废、边沿态回 `armed`，
    必须等条件回落再满足才算新边沿，不追高、不重复推送；
- 持有中计划每日收盘求值离场条件（初始止损、所选移动止盈口径、时间止损），
  首次有任一条件满足写一条 `exit_alert` 并列出当日全部满足条件与价位；之后不再产生
  新的离场提醒；计划状态保持 `holding`（待确认离场由手动/快照收口，归 07 号票）；
- 从未同步过持仓时，不启用依赖持仓的离场求值；陈旧快照继续使用，提醒载荷带
  持仓数据截至日期；
- 不做历史静默回放；同一交易日重跑依赖 `plan_event` 唯一键与推送状态幂等；
- 与规则预警共用通知出口、投递日志与每日上限，计划先占额度。
"""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from app.config import Settings
from app.services import indicators, plan_templates
from app.services import plans as plans_service
from app.services.notify import Notifier, NullNotifier
from app.services.signals import (
    TOUCH_CROSS_UP,
    TOUCH_DOWN,
    signal_at,
    touch_type,
    trading_bars,
)
from app.storage import holdings_store, notify_store, plan_store
from app.storage.holdings_store import parse_utc
from app.storage.meta_db import connect, now_iso
from app.storage.parquet_store import ParquetStore
from app.storage.stock_names import StockNameCache

logger = logging.getLogger(__name__)

STALE_AFTER = timedelta(days=7)
PRICE_BASIS = "后复权"

LIMIT_TOLERANCE = 0.05
LIMIT_MAIN = 10.0
LIMIT_GROWTH = 20.0
LIMIT_BJ = 30.0
LIMIT_ST = 5.0


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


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


def _fmt(value: float | None) -> str:
    return "—" if value is None else f"{value:.2f}"


# --- 持仓快照上下文 ---------------------------------------------------------


def _holdings_context(settings: Settings) -> dict | None:
    snapshot = holdings_store.read_snapshot(settings.meta_dir)
    if snapshot is None:
        return None
    generated = parse_utc(snapshot["generated_at"])
    local_date = generated.astimezone(ZoneInfo(settings.timezone)).date().isoformat()
    return {
        "asOf": local_date,
        "stale": (_utcnow() - generated) > STALE_AFTER,
    }


def _holdings_payload_fields(context: dict | None) -> dict:
    return {
        "holdingsAsOf": context["asOf"] if context else None,
        "holdingsStale": bool(context["stale"]) if context else False,
    }


@dataclass(frozen=True)
class _KernelRule:
    """信号内核最小规则形状：复用 `signals.signal_at`，不在计划模块复制公式。"""

    type: str
    window: int
    threshold: float | None = None


def _breakout_signal(bars: list[dict], idx: int, window: int):
    return signal_at(_KernelRule("breakout", window), bars, idx)


def _oversold_stop(close: float, atr_value: float, mult: float) -> float:
    return close - mult * atr_value


# --- 入场条件（三套波段模板） ----------------------------------------------


def _trend_filter(bars: list[dict], idx: int, params: dict) -> dict | None:
    window = int(params["trendMaWindow"])
    lookback = int(params["maSlopeLookback"])
    flat_pct = float(params["maSlopeFlatPct"])
    mas = indicators.moving_average(bars, window, "adjClose")
    close = _finite(bars[idx].get("adjClose"))
    if idx >= len(mas) or mas[idx] is None or close is None or close <= mas[idx]:
        return None
    slopes = indicators.ma_slope(
        bars, window, lookback, field="adjClose", flat_pct=flat_pct
    )
    if idx >= len(slopes) or slopes[idx] is None:
        return None
    slope = slopes[idx]
    if slope.direction == indicators.MA_SLOPE_DOWN:
        return None
    return {"ma": mas[idx], "direction": slope.direction, "changePct": slope.change_pct}


def _deviation(bars: list[dict], idx: int, params: dict) -> dict | None:
    window = int(params["deviationMaWindow"])
    max_pct = float(params["maxDeviationPct"])
    mas = indicators.moving_average(bars, window, "adjClose")
    close = _finite(bars[idx].get("adjClose"))
    if idx >= len(mas) or mas[idx] is None or mas[idx] <= 0 or close is None:
        return None
    pct = (close - mas[idx]) / mas[idx] * 100
    if pct > max_pct:
        return None
    return {"ma": mas[idx], "pct": pct, "maxPct": max_pct, "window": window}


def _entry_signal(
    plan: dict, bars: list[dict], raw_by_date: dict[str, dict], idx: int
) -> dict | None:
    """某交易日收盘的入场确认结果；不满足或数据不足返回 None。"""
    if idx < 0 or idx >= len(bars):
        return None
    bar = bars[idx]
    close = _finite(bar.get("adjClose"))
    if close is None:
        return None
    params = plan["params"]
    template = plan["template"]

    deviation = _deviation(bars, idx, params)
    if deviation is None:
        return None
    deviation_item = {
        "key": "deviation",
        "label": (
            f"偏离 MA{deviation['window']} {deviation['pct']:+.2f}% ≤ {deviation['maxPct']:g}%"
        ),
        "detail": f"MA{deviation['window']} {_fmt(deviation['ma'])}",
    }

    if template == plan_templates.TREND_BREAKOUT:
        trend = _trend_filter(bars, idx, params)
        if trend is None:
            return None
        window = int(params["breakoutWindow"])
        volume_window = int(params["volumeWindow"])
        min_ratio = float(params["minVolumeRatio"])
        breakout = _breakout_signal(bars, idx, window)
        if breakout is None or not breakout.satisfied or breakout.value is None:
            return None
        highest = breakout.value
        if highest <= 0:
            return None
        volume = signal_at(
            _KernelRule("volume_surge", volume_window, min_ratio), bars, idx
        )
        if volume is None or not volume.satisfied or volume.value is None:
            return None
        ratio = volume.value
        initial_stop = highest
        direction_label = "走平" if trend["direction"] == indicators.MA_SLOPE_FLAT else "上行"
        conditions = [
            {
                "key": "breakout",
                "label": f"收盘创 {window} 日新高",
                "detail": f"收盘 {close:.2f} > 前高 {highest:.2f}",
            },
            {
                "key": "volume",
                "label": f"量比 {ratio:.2f} ≥ {min_ratio:g}",
                "detail": f"当日成交量 ÷ 前 {volume_window} 日均量",
            },
            {
                "key": "trend",
                "label": (
                    f"收盘在 MA{int(params['trendMaWindow'])} 上方且均线{direction_label}"
                ),
                "detail": f"MA {_fmt(trend['ma'])}，斜率 {trend['changePct']:+.2f}%",
            },
            deviation_item,
        ]
    elif template == plan_templates.MA_PULLBACK:
        trend = _trend_filter(bars, idx, params)
        if trend is None:
            return None
        window = int(params["pullbackMaWindow"])
        if idx < 1:
            return None
        mas = indicators.moving_average(bars, window, "adjClose")
        if idx >= len(mas) or mas[idx] is None or mas[idx - 1] is None:
            return None
        previous = bars[idx - 1]
        touch = touch_type(
            adj_open=_finite(bar.get("adjOpen")),
            adj_high=_finite(bar.get("adjHigh")),
            adj_low=_finite(bar.get("adjLow")),
            adj_close=close,
            ma=mas[idx],
            prev_adj_close=_finite(previous.get("adjClose")),
            prev_ma=mas[idx - 1],
        )
        if touch not in (TOUCH_CROSS_UP, TOUCH_DOWN):
            return None
        touch_label = "上穿" if touch == TOUCH_CROSS_UP else "下探回升"
        initial_stop = mas[idx]
        direction_label = "走平" if trend["direction"] == indicators.MA_SLOPE_FLAT else "上行"
        conditions = [
            {
                "key": "pullback",
                "label": f"盘中触及 MA{window} 且{touch_label}",
                "detail": f"MA{window} {_fmt(mas[idx])}",
            },
            {
                "key": "trend",
                "label": (
                    f"收盘在 MA{int(params['trendMaWindow'])} 上方且均线{direction_label}"
                ),
                "detail": f"MA {_fmt(trend['ma'])}，斜率 {trend['changePct']:+.2f}%",
            },
            deviation_item,
        ]
    elif template == plan_templates.OVERSOLD_REBOUND:
        window = int(params["oversoldWindow"])
        threshold = float(params["oversoldThreshold"])
        oversold = signal_at(_KernelRule("oversold", window, threshold), bars, idx)
        if oversold is None or not oversold.satisfied or oversold.value is None:
            return None
        drop = oversold.value
        raw_bar = raw_by_date.get(bar["date"]) or {}
        pct_chg = _finite(raw_bar.get("pctChg"))
        open_px = _finite(raw_bar.get("open"))
        close_px = _finite(raw_bar.get("close"))
        if pct_chg is None or pct_chg <= 0:
            return None
        if open_px is None or close_px is None or close_px <= open_px:
            return None
        atr_values = indicators.atr(bars)
        atr_now = _finite(atr_values[idx]) if idx < len(atr_values) else None
        if atr_now is None or atr_now <= 0:
            return None
        mult = float(params["atrStopMult"])
        initial_stop = _oversold_stop(close, atr_now, mult)
        conditions = [
            {
                "key": "oversold",
                "label": f"{window} 日回撤 {drop:.2f}% ≥ {threshold:g}%",
                "detail": f"前 {window} 日最高收盘较收盘回撤，当前收盘 {close:.2f}",
            },
            {
                "key": "rebound",
                "label": "当日收阳止跌",
                "detail": f"涨跌幅 {pct_chg:+.2f}%，收盘 > 开盘",
            },
            deviation_item,
        ]
    else:
        return None

    risk = close - initial_stop if initial_stop is not None and close > initial_stop else None
    return {
        "conditions": conditions,
        "entryRef": _round(close),
        "initialStop": _round(initial_stop),
        "targetPrice": _round(close + risk) if risk is not None else None,
        "riskPerShare": _round(risk),
    }


# --- 涨停作废（01 成交口径） ------------------------------------------------


def _limit_pct(code: str, is_st: bool) -> float:
    if is_st:
        return LIMIT_ST
    if code.startswith("bj."):
        return LIMIT_BJ
    if code.startswith(("sh.688", "sz.300", "sz.301")):
        return LIMIT_GROWTH
    return LIMIT_MAIN


def _no_price_limit(code: str, raw_series: list[dict], index: int) -> bool:
    """新股无涨跌幅限制日：上市首日，以及注册制后创业板/科创板上市前 5 个交易日。"""
    if index == 0:
        return True
    if not raw_series:
        return False
    first_date = str(raw_series[0]["date"])
    if code.startswith("sh.688"):
        return first_date >= "2019-07-22" and index < 5
    if code.startswith(("sz.300", "sz.301")):
        return first_date >= "2020-08-24" and index < 5
    return False


def _bar_hits_limit_up(
    code: str, raw_series: list[dict], index: int
) -> bool:
    bar = raw_series[index]
    if int(bar.get("tradestatus", 1)) != 1:
        return False
    preclose = _finite(bar.get("preclose"))
    open_px = _finite(bar.get("open"))
    if preclose is None or open_px is None or preclose <= 0:
        return False
    if _no_price_limit(code, raw_series, index):
        return False
    is_st = bool(int(bar.get("isST") or 0))
    limit = _limit_pct(code, is_st)
    pct = (open_px - preclose) / preclose * 100
    return pct >= limit - LIMIT_TOLERANCE


def _entry_voided(
    alert_date: str, code: str, raw_series: list[dict]
) -> bool:
    """入场提醒的次日开盘是否触涨停：只看提醒交易日之后的下一个交易日。"""
    for index, bar in enumerate(raw_series):
        if str(bar["date"]) > alert_date:
            return _bar_hits_limit_up(code, raw_series, index)
    return False


# --- 离场条件（持有中） -----------------------------------------------------


def _entry_index(bars: list[dict], entry_date: str) -> int | None:
    found: int | None = None
    for index, bar in enumerate(bars):
        if str(bar["date"]) <= entry_date:
            found = index
        else:
            break
    return found


def _initial_stop_at_entry(
    plan: dict, bars: list[dict], entry_idx: int, entry_price: float
) -> float | None:
    params = plan["params"]
    template = plan["template"]
    if template == plan_templates.TREND_BREAKOUT:
        window = int(params["breakoutWindow"])
        signal = _breakout_signal(bars, entry_idx, window)
        return None if signal is None else signal.value
    if template == plan_templates.MA_PULLBACK:
        window = int(params["pullbackMaWindow"])
        mas = indicators.moving_average(bars, window, "adjClose")
        if entry_idx >= len(mas):
            return None
        return _finite(mas[entry_idx])
    if template == plan_templates.OVERSOLD_REBOUND:
        atr_values = indicators.atr(bars)
        atr_entry = _finite(atr_values[entry_idx]) if entry_idx < len(atr_values) else None
        if atr_entry is None:
            return None
        return _oversold_stop(entry_price, atr_entry, float(params["atrStopMult"]))
    return None


def _exit_conditions(
    plan: dict, bars: list[dict], idx: int, entry_idx: int
) -> dict | None:
    """持有中计划当日满足的全部离场条件与价位。"""
    params = plan["params"]
    entry_bar = bars[entry_idx]
    entry_price = _finite(entry_bar.get("adjClose"))
    close = _finite(bars[idx].get("adjClose"))
    if entry_price is None or close is None:
        return None
    closes_since = [_finite(bars[i].get("adjClose")) for i in range(entry_idx, idx + 1)]
    if not closes_since or any(value is None for value in closes_since):
        return None
    highest = max(value for value in closes_since if value is not None)
    initial_stop = _initial_stop_at_entry(plan, bars, entry_idx, entry_price)
    risk = (
        entry_price - initial_stop
        if initial_stop is not None and entry_price > initial_stop
        else None
    )
    target_price = entry_price + risk if risk is not None else None
    conditions: list[dict] = []
    trailing_line: float | None = None

    if initial_stop is not None and close < initial_stop:
        conditions.append(
            {
                "key": "initial_stop",
                "label": f"收盘跌破初始止损 {_fmt(initial_stop)}",
                "price": _round(initial_stop),
                "detail": f"收盘 {_fmt(close)}（{PRICE_BASIS}）",
            }
        )

    trailing_type = params.get("trailingType")
    if trailing_type == plan_templates.TRAILING_MA_BREAK:
        window = int(params["trailingMaWindow"])
        mas = indicators.moving_average(bars, window, "adjClose")
        ma_now = _finite(mas[idx]) if idx < len(mas) else None
        if ma_now is not None:
            trailing_line = ma_now
            if close < ma_now:
                conditions.append(
                    {
                        "key": "trailing_ma_break",
                        "label": f"收盘跌破 MA{window}（移动止盈）",
                        "price": _round(ma_now),
                        "detail": f"收盘 {_fmt(close)}，MA{window} {_fmt(ma_now)}",
                    }
                )
    elif trailing_type == plan_templates.TRAILING_CHANDELIER:
        atr_values = indicators.atr(bars)
        atr_now = _finite(atr_values[idx]) if idx < len(atr_values) else None
        if atr_now is not None:
            mult = float(params["chandelierAtrMult"])
            line = highest - mult * atr_now
            trailing_line = line
            if close < line:
                conditions.append(
                    {
                        "key": "trailing_chandelier",
                        "label": f"跌破吊灯止损线 {_fmt(line)}",
                        "price": _round(line),
                        "detail": (
                            f"持仓后最高收盘 {_fmt(highest)} − {mult:g}×ATR14 {_fmt(atr_now)}"
                        ),
                    }
                )
    elif trailing_type == plan_templates.TRAILING_DRAWDOWN:
        pct = float(params["trailingDrawdownPct"])
        if highest > 0:
            line = highest * (1 - pct / 100)
            trailing_line = line
            drop = (highest - close) / highest * 100
            if drop >= pct:
                conditions.append(
                    {
                        "key": "trailing_drawdown",
                        "label": f"从最高收盘回撤 {drop:.2f}% ≥ {pct:g}%",
                        "price": _round(line),
                        "detail": f"持仓后最高收盘 {_fmt(highest)}，收盘 {_fmt(close)}",
                    }
                )

    held_days = idx - entry_idx
    time_stop_days = int(params["timeStopDays"])
    if (
        target_price is not None
        and held_days >= time_stop_days
        and highest < target_price
    ):
        conditions.append(
            {
                "key": "time_stop",
                "label": f"持仓 {held_days} 个交易日未达 +1R",
                "price": _round(target_price),
                "detail": (
                    f"目标价 {_fmt(target_price)}（入场 {_fmt(entry_price)}，"
                    f"1R={_fmt(risk)}）"
                ),
            }
        )

    if not conditions:
        return None
    return {
        "conditions": conditions,
        "entryRef": _round(entry_price),
        "initialStop": _round(initial_stop),
        "targetPrice": _round(target_price),
        "trailingLine": _round(trailing_line),
        "entryDate": str(entry_bar["date"]),
        "entryPrice": _round(entry_price),
    }


# --- 载荷与汇总 -------------------------------------------------------------


def _build_entry_payload(
    plan: dict,
    spec: dict,
    name: str,
    trade_date: str,
    signal: dict,
    holdings_ctx: dict | None,
) -> dict:
    conditions = signal["conditions"]
    payload = {
        "action": "entry",
        "code": plan["code"],
        "name": name,
        "template": plan["template"],
        "templateLabel": spec["label"],
        "tradeDate": trade_date,
        "priceBasis": PRICE_BASIS,
        "entryRef": signal["entryRef"],
        "initialStop": signal["initialStop"],
        "targetPrice": signal.get("targetPrice"),
        "riskPerShare": signal.get("riskPerShare"),
        "conditions": conditions,
        "summary": "；".join(item["label"] for item in conditions),
        **_holdings_payload_fields(holdings_ctx),
    }
    return payload


def _build_exit_payload(
    plan: dict,
    spec: dict,
    name: str,
    trade_date: str,
    exit_data: dict,
    holdings_ctx: dict | None,
) -> dict:
    conditions = exit_data["conditions"]
    payload = {
        "action": "exit",
        "code": plan["code"],
        "name": name,
        "template": plan["template"],
        "templateLabel": spec["label"],
        "tradeDate": trade_date,
        "priceBasis": PRICE_BASIS,
        "entryDate": exit_data.get("entryDate"),
        "entryRef": exit_data.get("entryRef"),
        "entryPrice": exit_data.get("entryPrice"),
        "initialStop": exit_data.get("initialStop"),
        "targetPrice": exit_data.get("targetPrice"),
        "trailingLine": exit_data.get("trailingLine"),
        "conditions": conditions,
        "summary": "；".join(item["label"] for item in conditions),
        **_holdings_payload_fields(holdings_ctx),
    }
    return payload


def _push_pending(
    conn,
    settings: Settings,
    trade_date: str,
    notifier: Notifier,
    attempted_keys: set[tuple[str, int]] | None,
) -> dict:
    pending = plan_store.pending_plan_alerts(conn, trade_date)
    if not notifier.configured:
        return {
            "attempted": 0,
            "succeeded": 0,
            "failed": 0,
            "skipped": len(pending),
            "reason": "通知通道尚未配置",
        }
    limit = notify_store.load_config(conn).effective_limit()
    used = (
        attempted_keys
        if attempted_keys is not None
        else notify_store.attempted_keys(conn, trade_date)
    )
    names = StockNameCache(settings.meta_dir).names()
    succeeded = 0
    failed = 0
    skipped = 0
    for row in pending:
        key = ("plan", int(row["id"]))
        if limit is not None and key not in used and len(used) >= limit:
            skipped += 1
            continue
        used.add(key)
        spec = plan_templates.get_template(row["template"])
        alert = {
            "kind": "plan",
            "id": int(row["id"]),
            "planId": int(row["plan_id"]),
            "action": (
                "exit"
                if row["event_type"] == plans_service.EVENT_EXIT_ALERT
                else "entry"
            ),
            "code": row["code"],
            "name": names.get(row["code"], ""),
            "template": row["template"],
            "templateLabel": spec["label"] if spec else row["template"],
            "tradeDate": row["trade_date"],
            "payload": row["payload"],
        }
        try:
            outcome = notifier.send(alert)
        except Exception as exc:
            logger.warning("计划提醒推送失败：%s（%s）", row["code"], exc)
            failed += 1
            continue
        if outcome.ok:
            plan_store.mark_event_pushed(
                conn,
                int(row["id"]),
                channel=outcome.channel or "unknown",
                timezone=settings.timezone,
            )
            succeeded += 1
        else:
            logger.warning("计划提醒推送失败：%s（%s）", row["code"], outcome.error)
            failed += 1
    return {
        "attempted": succeeded + failed,
        "succeeded": succeeded,
        "failed": failed,
        "skipped": skipped,
    }


def _series_context(
    settings: Settings, trade_date: str, codes: list[str]
) -> dict[str, tuple[list[dict], list[dict], dict[str, dict]]]:
    store = ParquetStore(settings.parquet_dir)
    cache: dict[str, tuple[list[dict], list[dict], dict[str, dict]]] = {}
    for code in dict.fromkeys(codes):
        raw_series = store.series(code, None, trade_date)
        bars = trading_bars(raw_series)
        raw_by_date = {str(row["date"]): row for row in raw_series}
        cache[code] = (bars, raw_series, raw_by_date)
    return cache


def evaluate_day(
    settings: Settings,
    trade_date: str,
    *,
    notifier: Notifier | None = None,
    attempted_keys: set[tuple[str, int]] | None = None,
) -> dict:
    """求值指定交易日全部未结束波段计划并推送当日待投递计划提醒。"""
    notifier = notifier or NullNotifier()

    # 到期失效与读取入口共用同一判断；必须早于待入场求值
    plans_service.expire_pending(settings, as_of=trade_date)

    conn = connect(settings.meta_dir, settings.timezone)
    try:
        active_plans = plan_store.list_active_plans(conn)
        latest_entry_alerts = {
            plan["id"]: plan_store.latest_event(
                conn, plan["id"], plans_service.EVENT_ENTRY_ALERT
            )
            for plan in active_plans
        }
        exit_alert_exists = {
            plan["id"]: plan_store.latest_event(
                conn, plan["id"], plans_service.EVENT_EXIT_ALERT
            )
            is not None
            for plan in active_plans
        }
    finally:
        conn.close()

    holdings_ctx = _holdings_context(settings)
    names = StockNameCache(settings.meta_dir).names()
    series_cache = _series_context(
        settings, trade_date, [plan["code"] for plan in active_plans]
    )

    evaluated = 0
    entry_created = 0
    exit_created = 0
    voided = 0
    # 待写事务的动作列表：(kind, plan_id, data)
    actions: list[dict] = []

    for plan in active_plans:
        spec = plan_templates.get_template(plan["template"])
        if not spec or spec["type"] != plan_templates.TEMPLATE_TYPE_SWING:
            continue
        if plan["status"] == plans_service.STATUS_PENDING:
            if trade_date < plan["created_date"]:
                continue
            bars, raw_series, raw_by_date = series_cache[plan["code"]]
            if not bars or bars[-1]["date"] != trade_date:
                continue  # 当日停牌或无数据，状态保持不变
            idx = len(bars) - 1
            evaluated += 1
            today_signal = _entry_signal(plan, bars, raw_by_date, idx)
            edge_state = plan["entry_edge_state"]
            new_state = edge_state
            entry_payload: dict | None = None

            if edge_state == "triggered":
                latest_alert = latest_entry_alerts.get(plan["id"])
                if latest_alert is not None and _entry_voided(
                    str(latest_alert["trade_date"]), plan["code"], raw_series
                ):
                    new_state = "armed"
                    voided += 1
                elif today_signal is None:
                    new_state = "armed"
                elif (
                    idx > 0
                    and bars[idx - 1]["date"] >= plan["created_date"]
                    and (
                        latest_alert is None
                        or str(latest_alert["trade_date"]) < trade_date
                    )
                ):
                    # 回落当日漏跑流水线：前一交易日实际已不满足，今天算回落再满足
                    if _entry_signal(plan, bars, raw_by_date, idx - 1) is None:
                        new_state = "armed"

            if new_state == "armed" and today_signal is not None:
                first_day = idx == 0 or bars[idx - 1]["date"] < plan["created_date"]
                if first_day:
                    previous_satisfied = False
                else:
                    previous_satisfied = (
                        _entry_signal(plan, bars, raw_by_date, idx - 1) is not None
                    )
                if first_day or not previous_satisfied:
                    entry_payload = _build_entry_payload(
                        plan, spec, names.get(plan["code"], ""), trade_date,
                        today_signal, holdings_ctx,
                    )
                    new_state = "triggered"

            if entry_payload is not None:
                actions.append(
                    {
                        "kind": "entry",
                        "plan_id": plan["id"],
                        "edge_state": new_state,
                        "event": {
                            "trade_date": trade_date,
                            "event_type": plans_service.EVENT_ENTRY_ALERT,
                            "payload": entry_payload,
                        },
                    }
                )
            elif new_state != edge_state:
                actions.append(
                    {
                        "kind": "edge",
                        "plan_id": plan["id"],
                        "edge_state": new_state,
                        "event": None,
                    }
                )
        elif plan["status"] == plans_service.STATUS_HOLDING:
            if holdings_ctx is None:
                continue  # 从未同步过持仓：依赖持仓的离场条件不启用
            if exit_alert_exists.get(plan["id"]):
                continue  # 已触发过离场提醒：之后不再产生新的离场推送
            entry_date = plan["entry_date"]
            if not entry_date or trade_date < entry_date:
                continue
            bars, _raw_series, _raw_by_date = series_cache[plan["code"]]
            if not bars or bars[-1]["date"] != trade_date:
                continue
            idx = len(bars) - 1
            entry_idx = _entry_index(bars, str(entry_date))
            if entry_idx is None or entry_idx > idx:
                continue
            evaluated += 1
            exit_data = _exit_conditions(plan, bars, idx, entry_idx)
            if exit_data is not None:
                payload = _build_exit_payload(
                    plan, spec, names.get(plan["code"], ""), trade_date,
                    exit_data, holdings_ctx,
                )
                actions.append(
                    {
                        "kind": "exit",
                        "plan_id": plan["id"],
                        "event": {
                            "trade_date": trade_date,
                            "event_type": plans_service.EVENT_EXIT_ALERT,
                            "payload": payload,
                        },
                    }
                )

    if actions:
        with plan_store.write_tx(settings.meta_dir, settings.timezone) as tx:
            now = now_iso(settings.timezone)
            for action in actions:
                if action["kind"] in ("entry", "edge"):
                    plan_store.set_entry_edge_state(
                        tx, action["plan_id"], action["edge_state"], now
                    )
                if action["event"] is not None:
                    event = action["event"]
                    inserted = plan_store.insert_event(
                        tx,
                        plan_id=action["plan_id"],
                        trade_date=event["trade_date"],
                        event_type=event["event_type"],
                        payload=event["payload"],
                        created_at=now,
                    )
                    if inserted:
                        if action["kind"] == "entry":
                            entry_created += 1
                        elif action["kind"] == "exit":
                            exit_created += 1

    conn = connect(settings.meta_dir, settings.timezone)
    try:
        push = _push_pending(conn, settings, trade_date, notifier, attempted_keys)
    finally:
        conn.close()

    return {
        "tradeDate": trade_date,
        "evaluated": evaluated,
        "entryAlerts": entry_created,
        "exitAlerts": exit_created,
        "voided": voided,
        "push": push,
    }
