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

import copy
import logging
import math
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from app.config import Settings
from app.services import grid as grid_service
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


def _bar_hits_limit(
    code: str, raw_series: list[dict], index: int, *, direction: str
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
    if direction == "up":
        return pct >= limit - LIMIT_TOLERANCE
    if direction == "down":
        return pct <= -limit + LIMIT_TOLERANCE
    return False


def _bar_hits_limit_up(
    code: str, raw_series: list[dict], index: int
) -> bool:
    return _bar_hits_limit(code, raw_series, index, direction="up")


def _bar_hits_limit_down(
    code: str, raw_series: list[dict], index: int
) -> bool:
    return _bar_hits_limit(code, raw_series, index, direction="down")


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
        spec = plan_templates.get_template(row["template"])
        if spec is None or spec["calibration"]["status"] == plan_templates.FAILED:
            skipped += 1
            continue
        if limit is not None and key not in used and len(used) >= limit:
            skipped += 1
            continue
        used.add(key)
        payload_action = (
            row["payload"].get("action") if isinstance(row["payload"], dict) else None
        )
        alert = {
            "kind": "plan",
            "id": int(row["id"]),
            "planId": int(row["plan_id"]),
            "action": payload_action
            or (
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


# --- 网格计划每日求值与格位台账（09 号票） ---------------------------------

_GRID_EPS = 1e-6
_GRID_ACTION_LABELS = {
    "entry": "入场提醒",
    "sell": "卖出提醒",
    "exit": "离场提醒",
}


def _grid_alert_base(
    plan: dict,
    spec: dict,
    name: str,
    trade_date: str,
    holdings_ctx: dict | None,
) -> dict:
    return {
        "action": "entry",
        "code": plan["code"],
        "name": name,
        "template": plan["template"],
        "templateLabel": spec["label"],
        "tradeDate": trade_date,
        "priceBasis": PRICE_BASIS,
        "conditions": [],
        "summary": "",
        "levels": [],
        **_holdings_payload_fields(holdings_ctx),
    }


def _build_grid_buy_payload(
    plan: dict,
    spec: dict,
    name: str,
    trade_date: str,
    grid: dict,
    close: float,
    signals: list[dict],
    holdings_ctx: dict | None,
) -> dict:
    conditions: list[dict] = []
    levels: list[dict] = []
    parts: list[str] = []
    total = 0
    for level in signals:
        number = int(level["level"])
        price = float(level["price"])
        shares = int(level.get("shares") or 0)
        total += shares
        conditions.append(
            {
                "key": "grid_buy",
                "level": number,
                "label": f"次日开盘买入第 {number} 格",
                "detail": (
                    f"第 {number} 档 {price:.3f} 元，{shares} 股；"
                    f"收盘 {close:.2f} ≤ 档位 {price:.2f}"
                ),
                "price": _round(price),
                "shares": shares,
            }
        )
        levels.append(
            {
                "level": number,
                "label": f"第 {number} 档",
                "price": _round(price),
                "shares": shares,
                "action": "buy",
            }
        )
        parts.append(f"第 {number} 格 {shares} 股")
    payload = _grid_alert_base(plan, spec, name, trade_date, holdings_ctx)
    payload.update(
        {
            "action": "entry",
            "conditions": conditions,
            "summary": f"次日开盘买入{'、'.join(parts)}；合计 {total} 股",
            "totalShares": total,
            "levels": levels,
            "tradeClose": _round(close),
        }
    )
    return payload


def _build_grid_sell_payload(
    plan: dict,
    spec: dict,
    name: str,
    trade_date: str,
    grid: dict,
    close: float,
    signals: list[tuple[dict, float, int | None]],
    holdings_ctx: dict | None,
) -> dict:
    conditions: list[dict] = []
    levels: list[dict] = []
    parts: list[str] = []
    total = 0
    for level, target_price, target_level in signals:
        number = int(level["level"])
        price = float(level["price"])
        shares = int(level.get("heldShares") or level.get("shares") or 0)
        total += shares
        target_text = (
            f"第 {target_level} 档 {target_price:.3f}"
            if target_level is not None
            else f"上沿 {target_price:.3f}"
        )
        conditions.append(
            {
                "key": "grid_sell",
                "level": number,
                "label": f"次日开盘卖出第 {number} 格对应的一份",
                "detail": (
                    f"第 {number} 档 {price:.3f} 元买入的一份，卖出目标 {target_text}；"
                    f"收盘 {close:.2f} ≥ {target_price:.2f}"
                ),
                "price": _round(target_price),
                "shares": shares,
            }
        )
        levels.append(
            {
                "level": number,
                "label": f"第 {number} 档",
                "price": _round(price),
                "targetPrice": _round(target_price),
                "shares": shares,
                "action": "sell",
            }
        )
        parts.append(f"第 {number} 格对应的一份 {shares} 股")
    payload = _grid_alert_base(plan, spec, name, trade_date, holdings_ctx)
    payload.update(
        {
            "action": "sell",
            "conditions": conditions,
            "summary": f"次日开盘卖出{'、'.join(parts)}；合计 {total} 股",
            "totalShares": total,
            "levels": levels,
            "tradeClose": _round(close),
        }
    )
    return payload


def _build_grid_exit_payload(
    plan: dict,
    spec: dict,
    name: str,
    trade_date: str,
    grid: dict,
    close: float,
    *,
    condition: dict,
    cleared: list[dict],
    summary: str,
    holdings_ctx: dict | None,
) -> dict:
    payload = _grid_alert_base(plan, spec, name, trade_date, holdings_ctx)
    payload.update(
        {
            "action": "exit",
            "entryDate": plan.get("entry_date"),
            "conditions": [condition],
            "summary": summary,
            "totalShares": sum(int(item.get("shares") or 0) for item in cleared),
            "levels": cleared,
            "tradeClose": _round(close),
        }
    )
    return payload


def _cleared_text(cleared: list[dict]) -> str:
    if not cleared:
        return "无剩余持仓"
    shares = sum(int(item.get("shares") or 0) for item in cleared)
    return f"清掉 {len(cleared)} 档共 {shares} 股"


def _eval_grid_plan_day(
    plan: dict,
    spec: dict,
    raw_series: list[dict],
    raw_by_date: dict[str, dict],
    trade_date: str,
    name: str,
    holdings_ctx: dict | None,
) -> dict:
    """单个网格计划在某交易日的求值：开盘推进挂单成交，收盘判定触档 / 收口。"""
    original = plan.get("grid") or {}
    if not original.get("levels") or not original.get("upper") or not original.get("lower"):
        return {"evaluated": False}
    if trade_date < plan["created_date"]:
        return {"evaluated": False}
    raw_today = raw_by_date.get(trade_date)
    if raw_today is None:
        return {"evaluated": False}
    raw_index = next(
        (
            index
            for index, row in enumerate(raw_series)
            if str(row.get("date")) == trade_date
        ),
        None,
    )
    if raw_index is None or int(raw_today.get("tradestatus", 1)) != 1:
        # 停牌或行情缺失：挂单顺延，不做收盘判定
        return {"evaluated": False}

    grid = copy.deepcopy(original)
    grid_service.ensure_ledger(grid)
    levels = grid["levels"]
    armed = grid["buyArmed"]
    orders = grid["pendingOrders"]
    upper = _finite(grid.get("upper"))
    lower = _finite(grid.get("lower"))
    close = _finite(raw_today.get("adjClose"))
    open_px = _finite(raw_today.get("open"))

    events: list[dict] = []
    transitions: list[dict] = []
    voided = 0
    fills = 0
    edge_state: str | None = None
    current_status = plan["status"]
    effective_status = current_status

    # --- 开盘：推进上一交易日到价提醒挂出的虚拟成交 ---------------------
    remaining: list[dict] = []
    buy_filled = False
    for order in orders:
        alert_date = str(order.get("alertDate") or "")
        if alert_date >= trade_date or order.get("lastAttemptDate") == trade_date:
            remaining.append(order)
            continue
        action = order.get("action")
        level_number = int(order.get("level") or 0)
        level = grid_service.find_level(grid, level_number)
        if level is None:
            continue
        if action == "buy":
            if _bar_hits_limit(plan["code"], raw_series, raw_index, direction="up"):
                # 涨停买不进：本次信号作废、档位不变、边沿回 armed
                armed[str(level_number)] = False
                voided += 1
                if current_status == plans_service.STATUS_PENDING:
                    edge_state = "armed"
                continue
            if open_px is None:
                remaining.append(order)
                continue
            grid_service.set_level_status(
                level,
                grid_service.GRID_LEVEL_BOUGHT_WAIT_SELL,
                int(level.get("shares") or order.get("shares") or 0),
            )
            armed[str(level_number)] = False
            fills += 1
            buy_filled = True
            continue
        if action == "sell":
            if open_px is None:
                remaining.append(order)
                continue
            if _bar_hits_limit(plan["code"], raw_series, raw_index, direction="down"):
                # 跌停卖不出：顺延到下一个可成交日开盘
                order["lastAttemptDate"] = trade_date
                remaining.append(order)
                continue
            grid_service.set_level_status(
                level, grid_service.GRID_LEVEL_PENDING_BUY, 0
            )
            armed[str(level_number)] = False
            fills += 1
            continue
    orders = remaining
    grid["pendingOrders"] = orders

    if current_status == plans_service.STATUS_PENDING and buy_filled:
        effective_status = plans_service.STATUS_HOLDING
        transitions.append(
            {
                "from": plans_service.STATUS_PENDING,
                "to": plans_service.STATUS_HOLDING,
                "reason": plans_service.REASON_GRID,
                "entry_date": trade_date,
                "entry_source": None,
            }
        )

    # --- 收盘：突破 / 破网收口与触档提醒 ----------------------------------
    if close is not None and effective_status == plans_service.STATUS_HOLDING:
        if upper is not None and close > upper + _GRID_EPS:
            cleared = grid_service.clear_all_holdings(grid)
            orders = grid["pendingOrders"]
            condition = {
                "key": "grid_upper_breakout",
                "label": f"收盘 {close:.2f} 突破上沿 {upper:.2f}，清掉剩余持仓",
                "price": _round(upper),
                "detail": (
                    f"网格区间 {lower:.2f}–{upper:.2f}；"
                    f"收盘 {close:.2f} > 上沿 {upper:.2f}"
                ),
            }
            events.append(
                {
                    "trade_date": trade_date,
                    "event_type": plans_service.EVENT_EXIT_ALERT,
                    "payload": _build_grid_exit_payload(
                        plan,
                        spec,
                        name,
                        trade_date,
                        grid,
                        close,
                        condition=condition,
                        cleared=cleared,
                        summary=(
                            f"收盘突破上沿 {upper:.3f}，清掉剩余持仓"
                            f"（{_cleared_text(cleared)}）"
                        ),
                        holdings_ctx=holdings_ctx,
                    ),
                }
            )
            transitions.append(
                {
                    "from": plans_service.STATUS_HOLDING,
                    "to": plans_service.STATUS_EXITED,
                    "reason": plans_service.REASON_COMPLETED,
                    "ended": True,
                }
            )
            effective_status = plans_service.STATUS_EXITED
        elif lower is not None and close < lower - _GRID_EPS:
            variant = str(
                plan["params"].get("breakoutVariant")
                or grid_service.GRID_BREAKOUT_STOP_ADD
            )
            drop_pct = float(
                plan["params"].get(
                    "breakoutDropPct", grid_service.GRID_BREAKOUT_DEFAULT_DROP_PCT
                )
            )
            state = grid.get("breakoutState")
            if not isinstance(state, dict) or not state.get("active"):
                state = {
                    "active": True,
                    "variant": variant,
                    "date": trade_date,
                    "referencePrice": _round(lower),
                    "dropPct": drop_pct,
                    "cleared": False,
                }
                grid["breakoutState"] = state
            should_clear = variant == grid_service.GRID_BREAKOUT_CLEAR_ON_BREAK
            threshold: float | None = None
            if variant == grid_service.GRID_BREAKOUT_STOP_AND_CLEAR:
                threshold = lower * (1 - drop_pct / 100.0)
                should_clear = close <= threshold + _GRID_EPS
            if should_clear:
                cleared = grid_service.clear_all_holdings(grid)
                orders = grid["pendingOrders"]
                if variant == grid_service.GRID_BREAKOUT_STOP_AND_CLEAR and threshold is not None:
                    label = (
                        f"收盘 {close:.2f} 跌破下沿 {lower:.2f} 后再跌超过 {drop_pct:g}%，清仓离场"
                    )
                    detail = (
                        f"清仓阈值 {threshold:.3f}（下沿 {lower:.3f} ×（1 − {drop_pct:g}%）），"
                        f"收盘 {close:.2f}"
                    )
                    summary = (
                        f"收盘跌破下沿后触发再跌 {drop_pct:g}% 清仓（阈值 {threshold:.3f}），"
                        f"清掉剩余持仓（{_cleared_text(cleared)}）"
                    )
                else:
                    label = f"收盘 {close:.2f} 跌破下沿 {lower:.2f}，按破网变体清仓离场"
                    detail = (
                        f"破网变体：{grid_service.GRID_BREAKOUT_VARIANT_LABELS.get(variant, variant)}；"
                        f"收盘 {close:.2f} < 下沿 {lower:.2f}"
                    )
                    summary = (
                        f"收盘跌破下沿 {lower:.3f}，按破网变体清仓离场"
                        f"（{_cleared_text(cleared)}）"
                    )
                condition = {
                    "key": "grid_lower_breakout",
                    "label": label,
                    "price": _round(lower),
                    "detail": detail,
                }
                events.append(
                    {
                        "trade_date": trade_date,
                        "event_type": plans_service.EVENT_EXIT_ALERT,
                        "payload": _build_grid_exit_payload(
                            plan,
                            spec,
                            name,
                            trade_date,
                            grid,
                            close,
                            condition=condition,
                            cleared=cleared,
                            summary=summary,
                            holdings_ctx=holdings_ctx,
                        ),
                    }
                )
                state["cleared"] = True
                transitions.append(
                    {
                        "from": plans_service.STATUS_HOLDING,
                        "to": plans_service.STATUS_EXITED,
                        "reason": plans_service.REASON_BREAKOUT,
                        "ended": True,
                    }
                )
                effective_status = plans_service.STATUS_EXITED

    def _collect_buy_signals() -> list[dict]:
        signals: list[dict] = []
        for level in reversed(levels):
            if level.get("status") != grid_service.GRID_LEVEL_PENDING_BUY:
                continue
            price = _finite(level.get("price"))
            if price is None:
                continue
            key = str(level.get("level"))
            if close > price + _GRID_EPS:
                if not armed.get(key):
                    armed[key] = True
                continue
            if not armed.get(key):
                continue
            if any(
                order.get("action") == "buy"
                and int(order.get("level") or 0) == int(level["level"])
                for order in orders
            ):
                continue
            armed[key] = False
            orders.append(
                {
                    "action": "buy",
                    "level": int(level["level"]),
                    "shares": int(level.get("shares") or 0),
                    "price": _round(price),
                    "alertDate": trade_date,
                }
            )
            signals.append(level)
        return signals

    def _collect_sell_signals() -> list[tuple[dict, float, int | None]]:
        signals: list[tuple[dict, float, int | None]] = []
        pending_sell = {
            int(order.get("level") or 0)
            for order in orders
            if order.get("action") == "sell"
        }
        for level in levels:
            if level.get("status") != grid_service.GRID_LEVEL_BOUGHT_WAIT_SELL:
                continue
            held = int(level.get("heldShares") or 0)
            if held <= 0:
                continue
            number = int(level["level"])
            if number in pending_sell:
                continue
            target = grid_service.next_sell_target(grid, number)
            if target is None:
                continue
            target_price, target_level = target
            if close + _GRID_EPS < target_price:
                continue
            orders.append(
                {
                    "action": "sell",
                    "level": number,
                    "shares": held,
                    "price": _round(level.get("price")),
                    "targetPrice": _round(target_price),
                    "targetLevel": target_level,
                    "alertDate": trade_date,
                }
            )
            pending_sell.add(number)
            signals.append((level, target_price, target_level))
        return signals

    if close is not None and upper is not None and lower is not None:
        if effective_status == plans_service.STATUS_HOLDING:
            breakout = grid.get("breakoutState")
            stopped = bool(isinstance(breakout, dict) and breakout.get("active"))
            if not stopped and grid_service.can_buy_new_level(grid):
                buy_signals = _collect_buy_signals()
                if buy_signals:
                    events.append(
                        {
                            "trade_date": trade_date,
                            "event_type": plans_service.EVENT_ENTRY_ALERT,
                            "payload": _build_grid_buy_payload(
                                plan,
                                spec,
                                name,
                                trade_date,
                                grid,
                                close,
                                buy_signals,
                                holdings_ctx,
                            ),
                        }
                    )
            sell_signals = _collect_sell_signals()
            if sell_signals:
                events.append(
                    {
                        "trade_date": trade_date,
                        "event_type": plans_service.EVENT_EXIT_ALERT,
                        "payload": _build_grid_sell_payload(
                            plan,
                            spec,
                            name,
                            trade_date,
                            grid,
                            close,
                            sell_signals,
                            holdings_ctx,
                        ),
                    }
                )
        elif effective_status == plans_service.STATUS_PENDING:
            if close >= lower - _GRID_EPS and grid_service.can_buy_new_level(grid):
                buy_signals = _collect_buy_signals()
                if buy_signals:
                    events.append(
                        {
                            "trade_date": trade_date,
                            "event_type": plans_service.EVENT_ENTRY_ALERT,
                            "payload": _build_grid_buy_payload(
                                plan,
                                spec,
                                name,
                                trade_date,
                                grid,
                                close,
                                buy_signals,
                                holdings_ctx,
                            ),
                        }
                    )
                    if current_status == plans_service.STATUS_PENDING:
                        edge_state = "triggered"

    grid["pendingOrders"] = orders
    return {
        "evaluated": True,
        "grid": grid,
        "changed": grid != original,
        "events": events,
        "transitions": transitions,
        "voided": voided,
        "fills": fills,
        "edge_state": edge_state,
    }


def _evaluate_grid_plans(
    settings: Settings,
    trade_date: str,
    active_plans: list[dict],
    series_cache: dict[str, tuple[list[dict], list[dict], dict[str, dict]]],
    names: dict[str, str],
    holdings_ctx: dict | None,
) -> dict:
    """求值当日全部未结束网格计划，写回台账、状态迁移与计划事件。"""
    summary = {
        "evaluated": 0,
        "entryAlerts": 0,
        "exitAlerts": 0,
        "voided": 0,
        "fills": 0,
    }
    candidates: list[tuple[dict, dict]] = []
    for plan in active_plans:
        spec = plan_templates.get_template(plan["template"])
        if not spec or spec["type"] != plan_templates.TEMPLATE_TYPE_GRID:
            continue
        if spec["calibration"]["status"] == plan_templates.FAILED:
            continue  # 未通过验证的模板不产生提醒
        cached = series_cache.get(plan["code"])
        if cached is None:
            continue
        _bars, raw_series, raw_by_date = cached
        result = _eval_grid_plan_day(
            plan,
            spec,
            raw_series,
            raw_by_date,
            trade_date,
            names.get(plan["code"], ""),
            holdings_ctx,
        )
        if not result.get("evaluated"):
            continue
        summary["evaluated"] += 1
        summary["voided"] += result["voided"]
        summary["fills"] += result["fills"]
        candidates.append((plan, result))
    if not candidates:
        return summary

    now = now_iso(settings.timezone)
    with plan_store.write_tx(settings.meta_dir, settings.timezone) as tx:
        for plan, result in candidates:
            if result["changed"]:
                plan_store.update_grid(tx, plan["id"], result["grid"], now)
            edge_state = result.get("edge_state")
            if edge_state and edge_state != plan["entry_edge_state"]:
                plan_store.set_entry_edge_state(tx, plan["id"], edge_state, now)
            for step in result["transitions"]:
                plan_store.transition_plan(
                    tx,
                    plan["id"],
                    from_status=step["from"],
                    to_status=step["to"],
                    status_reason=step["reason"],
                    updated_at=now,
                    ended=bool(step.get("ended")),
                    ended_at=now if step.get("ended") else None,
                    entry_date=step.get("entry_date"),
                    entry_source=step.get("entry_source"),
                )
            for event in result["events"]:
                inserted = plan_store.insert_event(
                    tx,
                    plan_id=plan["id"],
                    trade_date=event["trade_date"],
                    event_type=event["event_type"],
                    payload=event["payload"],
                    created_at=now,
                )
                if not inserted:
                    continue
                if event["event_type"] == plans_service.EVENT_ENTRY_ALERT:
                    summary["entryAlerts"] += 1
                elif event["event_type"] == plans_service.EVENT_EXIT_ALERT:
                    summary["exitAlerts"] += 1
    return summary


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
        if spec["calibration"]["status"] == plan_templates.FAILED:
            continue  # 未通过验证的模板不产生提醒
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

    grid_summary = _evaluate_grid_plans(
        settings,
        trade_date,
        active_plans,
        series_cache,
        names,
        holdings_ctx,
    )

    conn = connect(settings.meta_dir, settings.timezone)
    try:
        push = _push_pending(conn, settings, trade_date, notifier, attempted_keys)
    finally:
        conn.close()

    return {
        "tradeDate": trade_date,
        "evaluated": evaluated + grid_summary["evaluated"],
        "entryAlerts": entry_created + grid_summary["entryAlerts"],
        "exitAlerts": exit_created + grid_summary["exitAlerts"],
        "voided": voided + grid_summary["voided"],
        "gridFills": grid_summary["fills"],
        "push": push,
    }
