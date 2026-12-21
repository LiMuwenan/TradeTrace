# -*- coding: utf-8 -*-
"""波段交易计划每日求值与提醒投递（06 号票）。

覆盖：入场边沿与建计划当天、持续满足不重复、回落再满足新边沿、涨停作废、
离场边沿（列出全部满足条件与价位）、从未同步持仓不启用离场、陈旧快照载荷、
同日重跑幂等、计划先占每日额度、超限不推送、通知未配置照常落事件、通知日志迁移。
"""
from __future__ import annotations

import sqlite3
from datetime import date, datetime, timezone

import pytest
from fastapi.testclient import TestClient

from app.factory import create_app
from app.services import holdings as holdings_service
from app.services import notify, plan_eval, plans as plans_service
from app.services.notify import AlertNotifier
from app.storage import meta_db, notify_store, rule_store
from app.storage.stock_names import StockNameCache
from factories import write_market

CODE = "sh.600519"
CODE_B = "sh.600000"
NAMES = {CODE: "贵州茅台", CODE_B: "浦发银行"}

# 小参数，避免测试准备 60+ 根 K 线
TREND_PARAMS = {
    "breakoutWindow": 10,
    "volumeWindow": 2,
    "minVolumeRatio": 1.0,
    "trendMaWindow": 20,
    "maSlopeLookback": 1,
    "maSlopeFlatPct": 0.0,
    "deviationMaWindow": 5,
    "maxDeviationPct": 50.0,
    "timeStopDays": 3,
    "trailingType": "drawdown",
    "trailingDrawdownPct": 8.0,
}


class FakeProvider:
    def fetch_names(self) -> dict[str, str]:
        return dict(NAMES)


@pytest.fixture
def clock(monkeypatch):
    state = {
        "today": date(2026, 1, 5),
        "now": datetime(2026, 1, 10, 4, 0, tzinfo=timezone.utc),
    }
    monkeypatch.setattr(plans_service, "_today", lambda settings: state["today"])
    monkeypatch.setattr(plan_eval, "_utcnow", lambda: state["now"])
    monkeypatch.setattr(holdings_service, "_utcnow", lambda: state["now"])
    return state


@pytest.fixture
def client(local_settings, clock):
    cache = StockNameCache(local_settings.meta_dir, FakeProvider())
    cache.refresh()
    return TestClient(create_app(local_settings, stock_names=cache))


def business_days(count: int, start: str = "2026-01-05") -> list[str]:
    day = date.fromisoformat(start)
    days: list[str] = []
    while len(days) < count:
        if day.weekday() < 5:
            days.append(day.isoformat())
        day = date.fromordinal(day.toordinal() + 1)
    return days


def market_row(
    code: str,
    trade_date: str,
    close: float,
    *,
    prev_close: float | None = None,
    open_px: float | None = None,
    high: float | None = None,
    low: float | None = None,
    volume: float = 1000.0,
    is_st: int = 0,
) -> dict:
    preclose = close if prev_close is None else prev_close
    open_value = close if open_px is None else open_px
    high_value = max(open_value, close) if high is None else high
    low_value = min(open_value, close) if low is None else low
    pct = (close - preclose) / preclose * 100 if preclose else 0.0
    return {
        "date": trade_date,
        "code": code,
        "open": open_value,
        "high": high_value,
        "low": low_value,
        "close": close,
        "preclose": preclose,
        "volume": volume,
        "amount": 100_000_000.0,
        "adjustflag": 3,
        "turn": 1.0,
        "tradestatus": 1,
        "pctChg": pct,
        "peTTM": 10.0,
        "pbMRQ": 1.0,
        "psTTM": 1.0,
        "pcfNcfTTM": 1.0,
        "isST": is_st,
        "back_factor": 1.0,
    }


def trend_rows(code: str = CODE, count: int = 30) -> list[dict]:
    """前 18 天 10.0、随后 3 天 10.1；第 22 天（idx21）放量突破 10.6。"""
    days = business_days(count)
    rows: list[dict] = []
    prev: float | None = None
    for index, day in enumerate(days):
        if index < 18:
            close = 10.0
        elif index < 21:
            close = 10.1
        elif index == 21:
            close = 10.6
        elif index == 22:
            close = 10.8
        elif index == 23:
            close = 9.8
        elif index == 24:
            close = 11.0
        else:
            close = 11.0
        volume = 3000.0 if index in (21, 22, 24) else 1000.0
        rows.append(
            market_row(code, day, close, prev_close=prev, volume=volume)
        )
        prev = close
    return rows


def pullback_rows(code: str = CODE, count: int = 25) -> list[dict]:
    """上升趋势中最后一日下探回升触及 MA5。"""
    days = business_days(count)
    rows: list[dict] = []
    prev: float | None = None
    for index, day in enumerate(days):
        if index <= 20:
            close = round(10.0 + 0.1 * index, 2)
            row = market_row(
                code,
                day,
                close,
                prev_close=prev,
                open_px=close,
                high=close + 0.1,
                low=close - 0.1,
            )
        else:
            row = market_row(
                code,
                day,
                12.3,
                prev_close=prev,
                open_px=11.5,
                high=12.4,
                low=11.4,
            )
        rows.append(row)
        prev = row["close"]
    return rows


def oversold_rows(code: str = CODE, count: int = 25) -> list[dict]:
    """前期 12 元跌到 10 元，最后一日低开收阳止跌。"""
    days = business_days(count)
    rows: list[dict] = []
    prev: float | None = None
    path = {16: 11.5, 17: 11.0, 18: 10.5, 19: 10.0}
    for index, day in enumerate(days):
        if index < 16:
            close = 12.0
            row = market_row(
                code, day, close, prev_close=prev, open_px=close,
                high=close + 0.2, low=close - 0.2,
            )
        elif index in path:
            close = path[index]
            row = market_row(
                code, day, close, prev_close=prev, open_px=close,
                high=close + 0.2, low=close - 0.2,
            )
        elif index == 20:
            row = market_row(
                code, day, 10.3, prev_close=prev, open_px=9.7,
                high=10.5, low=9.6,
            )
        else:
            close = 10.3
            row = market_row(code, day, close, prev_close=prev)
        rows.append(row)
        prev = row["close"]
    return rows


def exit_rows(code: str = CODE, count: int = 30) -> list[dict]:
    """前 21 天 10.1；idx21 入场 10.5；idx22/23 小跌；idx24 跌到 9.0。"""
    days = business_days(count)
    rows: list[dict] = []
    prev: float | None = None
    for index, day in enumerate(days):
        if index <= 20:
            close = 10.1
        elif index == 21:
            close = 10.5
        elif index == 22:
            close = 10.4
        elif index == 23:
            close = 10.3
        elif index == 24:
            close = 9.0
        else:
            close = 8.8
        rows.append(market_row(code, day, close, prev_close=prev))
        prev = close
    return rows


def create_plan(client: TestClient, *, code: str = CODE, template: str = "trend_breakout", params=None) -> dict:
    body: dict = {"code": code, "template": template, "params": params or TREND_PARAMS}
    response = client.post("/api/v1/plans", json=body)
    assert response.status_code == 201, response.text
    return response.json()["data"]


def push_snapshot(
    client: TestClient,
    *,
    code: str = CODE,
    generated_at: str = "2026-01-09T00:00:00Z",
    cycle_start: str = "2026-01-05",
) -> None:
    payload = {
        "schemaVersion": 1,
        "snapshotId": f"snap-{code}-{generated_at}",
        "generatedAt": generated_at,
        "dataRevision": 1,
        "holdings": [
            {
                "accountId": "acc-1",
                "accountName": "华泰证券",
                "code": code.split(".")[-1],
                "name": NAMES.get(code, "测试股票"),
                "shares": 100,
                "avgCost": 10.0,
                "cycleCost": -1000.0,
                "cycleStartDate": cycle_start,
            }
        ],
        "unmapped": [],
    }
    response = client.post("/api/v1/holdings/snapshot", json=payload)
    assert response.status_code == 200, response.text


def plan_events(settings, plan_id: int) -> list[sqlite3.Row]:
    conn = meta_db.connect(settings.meta_dir, settings.timezone)
    try:
        return conn.execute(
            "SELECT * FROM plan_event WHERE plan_id = ? ORDER BY trade_date, id",
            (plan_id,),
        ).fetchall()
    finally:
        conn.close()


def alert_events(settings, plan_id: int) -> list[sqlite3.Row]:
    return [
        event
        for event in plan_events(settings, plan_id)
        if event["event_type"] in ("entry_alert", "exit_alert")
    ]


def detail_alert_payload(detail: dict, event_type: str) -> dict:
    return next(
        event["payload"] for event in detail["events"] if event["type"] == event_type
    )


def plan_detail(client: TestClient, plan_id: int) -> dict:
    response = client.get(f"/api/v1/plans/{plan_id}")
    assert response.status_code == 200, response.text
    return response.json()["data"]


def _no_source():
    raise AssertionError("测试数据已入库，不应取数")


def run_day(settings, trade_date: str, notifier=None) -> dict:
    from app.services import pipeline

    return pipeline.run(
        settings,
        trade_date,
        source_factory=_no_source,
        notifier=notifier,
    )


# --- 入场边沿 ---------------------------------------------------------------


def test_entry_edge_same_day_created_triggers_and_continuous_satisfaction_dedupes(
    client, local_settings, clock
):
    days = business_days(30)
    write_market(local_settings, trend_rows())
    clock["today"] = date.fromisoformat(days[22])  # 条件已连续满足的第 2 天
    plan = create_plan(client)

    run_day(local_settings, days[22])

    events = plan_events(local_settings, plan["id"])
    assert [event["event_type"] for event in events] == ["entry_alert"]
    assert events[0]["trade_date"] == days[22]
    payload = plan_detail(client, plan["id"])["events"][0]["payload"]
    assert payload["action"] == "entry"
    assert payload["template"] == "trend_breakout"
    assert payload["priceBasis"] == "后复权"
    assert payload["entryRef"] == 10.8
    assert payload["initialStop"] == 10.6
    assert payload["targetPrice"] == 11.0
    assert any(item["key"] == "breakout" for item in payload["conditions"])
    assert plan_detail(client, plan["id"])["entryEdgeState"] == "triggered"

    # 同日重跑：事件与状态幂等
    run_day(local_settings, days[22])
    assert len(plan_events(local_settings, plan["id"])) == 1
    conn = meta_db.connect(local_settings.meta_dir, local_settings.timezone)
    try:
        assert conn.execute("SELECT COUNT(*) FROM alert_rule").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM rule_state_event").fetchone()[0] == 0
    finally:
        conn.close()


def test_entry_edge_fall_and_re_satisfy_creates_new_edge(client, local_settings, clock):
    days = business_days(30)
    write_market(local_settings, trend_rows())
    clock["today"] = date.fromisoformat(days[21])
    plan = create_plan(client)

    run_day(local_settings, days[21])
    assert [e["event_type"] for e in plan_events(local_settings, plan["id"])] == ["entry_alert"]

    # 持续满足：不产新事件
    run_day(local_settings, days[22])
    assert len(plan_events(local_settings, plan["id"])) == 1

    # 回落：边沿回到 armed，不产事件
    run_day(local_settings, days[23])
    detail = plan_detail(client, plan["id"])
    assert detail["entryEdgeState"] == "armed"
    assert len(plan_events(local_settings, plan["id"])) == 1

    # 回落再满足：新边沿
    run_day(local_settings, days[24])
    events = plan_events(local_settings, plan["id"])
    assert [e["trade_date"] for e in events] == [days[21], days[24]]
    assert plan_detail(client, plan["id"])["entryEdgeState"] == "triggered"


def test_entry_re_satisfy_after_missed_fall_day_counts_new_edge(
    client, local_settings, clock
):
    days = business_days(30)
    write_market(local_settings, trend_rows())
    clock["today"] = date.fromisoformat(days[21])
    plan = create_plan(client)

    run_day(local_settings, days[21])
    # 回落日 days[23] 未跑；直接跑已重新满足的 days[24]（前一交易日实际不满足）
    run_day(local_settings, days[24])
    events = plan_events(local_settings, plan["id"])
    assert [e["trade_date"] for e in events] == [days[21], days[24]]
    assert plan_detail(client, plan["id"])["entryEdgeState"] == "triggered"


def test_ma_pullback_entry_triggers_from_shared_kernel(client, local_settings, clock):
    days = business_days(25)
    write_market(local_settings, pullback_rows())
    clock["today"] = date.fromisoformat(days[21])
    params = {
        "pullbackMaWindow": 5,
        "trendMaWindow": 20,
        "maSlopeLookback": 1,
        "maSlopeFlatPct": 0.0,
        "deviationMaWindow": 5,
        "maxDeviationPct": 50.0,
        "timeStopDays": 3,
        "trailingType": "drawdown",
        "trailingDrawdownPct": 8.0,
    }
    plan = create_plan(client, template="ma_pullback", params=params)

    run_day(local_settings, days[21])

    events = plan_events(local_settings, plan["id"])
    assert [e["event_type"] for e in events] == ["entry_alert"]
    payload = plan_detail(client, plan["id"])["events"][0]["payload"]
    assert payload["template"] == "ma_pullback"
    assert any(item["key"] == "pullback" for item in payload["conditions"])
    assert payload["targetPrice"] > payload["entryRef"] > payload["initialStop"]


def test_oversold_rebound_entry_triggers_from_shared_kernel(
    client, local_settings, clock
):
    days = business_days(25)
    write_market(local_settings, oversold_rows())
    clock["today"] = date.fromisoformat(days[20])
    params = {
        "oversoldWindow": 5,
        "oversoldThreshold": 10.0,
        "atrStopMult": 2.0,
        "deviationMaWindow": 5,
        "maxDeviationPct": 50.0,
        "timeStopDays": 3,
        "trailingType": "drawdown",
        "trailingDrawdownPct": 8.0,
    }
    plan = create_plan(client, template="oversold_rebound", params=params)

    run_day(local_settings, days[20])

    events = plan_events(local_settings, plan["id"])
    assert [e["event_type"] for e in events] == ["entry_alert"]
    payload = plan_detail(client, plan["id"])["events"][0]["payload"]
    assert payload["template"] == "oversold_rebound"
    keys = {item["key"] for item in payload["conditions"]}
    assert {"oversold", "rebound", "deviation"} <= keys
    assert payload["initialStop"] < payload["entryRef"] < payload["targetPrice"]


def test_entry_limit_up_next_open_voids_signal_and_waits_for_new_edge(
    client, local_settings, clock
):
    days = business_days(30)
    rows = trend_rows()
    # days[22] 次日开盘触涨停（主板 10%）：preclose 10.6 → open 11.66
    target = next(row for row in rows if row["date"] == days[22])
    target["preclose"] = 10.6
    target["open"] = 11.66
    target["high"] = 11.7
    target["low"] = 10.7
    write_market(local_settings, rows)
    clock["today"] = date.fromisoformat(days[21])
    plan = create_plan(client)

    run_day(local_settings, days[21])
    assert [e["event_type"] for e in plan_events(local_settings, plan["id"])] == ["entry_alert"]

    # 次日开盘涨停：本次作废、边沿回 armed，不重复推送/不新写事件
    run_day(local_settings, days[22])
    detail = plan_detail(client, plan["id"])
    assert detail["entryEdgeState"] == "armed"
    assert len(plan_events(local_settings, plan["id"])) == 1

    # 条件回落再满足前的持续满足日：仍不产新边沿
    run_day(local_settings, days[23])
    assert len(plan_events(local_settings, plan["id"])) == 1

    # 回落后再满足：新边沿
    run_day(local_settings, days[24])
    events = plan_events(local_settings, plan["id"])
    assert [e["trade_date"] for e in events] == [days[21], days[24]]


# --- 离场边沿 / 持仓依赖 -----------------------------------------------------


def test_exit_edge_lists_all_satisfied_conditions_once_and_detail_shows_triggered(
    client, local_settings, clock
):
    days = business_days(30)
    write_market(local_settings, exit_rows())
    push_snapshot(client, cycle_start=days[21])
    clock["today"] = date.fromisoformat(days[0])
    plan = create_plan(client)
    entry = client.post(
        f"/api/v1/plans/{plan['id']}/entry/confirm",
        json={"entryDate": days[21]},
    )
    assert entry.status_code == 200, entry.text

    # 入场后前两天未满足离场条件
    for index in (22, 23):
        run_day(local_settings, days[index])
        assert alert_events(local_settings, plan["id"]) == []

    run_day(local_settings, days[24])
    events = alert_events(local_settings, plan["id"])
    assert [e["event_type"] for e in events] == ["exit_alert"]
    payload = detail_alert_payload(plan_detail(client, plan["id"]), "exit_alert")
    keys = {item["key"] for item in payload["conditions"]}
    assert keys == {"initial_stop", "trailing_drawdown", "time_stop"}
    for item in payload["conditions"]:
        assert item["price"] is not None
    assert payload["initialStop"] == 10.1
    assert payload["targetPrice"] == 10.9
    assert payload["holdingsAsOf"] == "2026-01-09"

    detail = plan_detail(client, plan["id"])
    assert detail["exitTriggered"] is True
    assert detail["exitAlert"]["tradeDate"] == days[24]
    assert "已触发离场（待确认）" in detail["hints"]
    assert detail["status"] == "holding"

    # 同日重跑 + 随后持续满足：不再产生新的离场提醒
    run_day(local_settings, days[24])
    run_day(local_settings, days[25])
    assert [e["event_type"] for e in alert_events(local_settings, plan["id"])] == [
        "exit_alert"
    ]

    # 手动确认离场后不再标「已触发离场（待确认）」
    exited = client.post(f"/api/v1/plans/{plan['id']}/exit/confirm")
    assert exited.status_code == 200, exited.text
    exited_detail = exited.json()["data"]
    assert exited_detail["exitTriggered"] is False
    assert exited_detail["exitAlert"] is None
    assert "已触发离场（待确认）" not in exited_detail["hints"]


def test_exit_disabled_when_holdings_never_synced_but_entry_still_works(
    client, local_settings, clock
):
    days = business_days(30)
    rows = exit_rows(CODE) + trend_rows(CODE_B)
    write_market(local_settings, rows)
    clock["today"] = date.fromisoformat(days[0])

    held = create_plan(client)
    client.post(
        f"/api/v1/plans/{held['id']}/entry/confirm",
        json={"entryDate": days[21]},
    )
    clock["today"] = date.fromisoformat(days[21])
    pending = create_plan(client, code=CODE_B)

    run_day(local_settings, days[21])  # CODE_B 入场提醒不依赖持仓
    assert [e["event_type"] for e in plan_events(local_settings, pending["id"])] == [
        "entry_alert"
    ]

    run_day(local_settings, days[24])  # 持有中计划离场条件满足，但从未同步持仓
    assert alert_events(local_settings, held["id"]) == []
    detail = plan_detail(client, held["id"])
    assert detail["exitTriggered"] is False
    assert "尚未同步持仓" in detail["hints"]


def test_stale_snapshot_still_used_and_payload_carries_holdings_date(
    client, local_settings, clock
):
    days = business_days(30)
    write_market(local_settings, exit_rows())
    # 相对 clock.now(2026-01-10) 超过 7 天
    push_snapshot(client, generated_at="2025-12-20T00:00:00Z", cycle_start=days[21])
    clock["today"] = date.fromisoformat(days[0])
    plan = create_plan(client)
    client.post(
        f"/api/v1/plans/{plan['id']}/entry/confirm",
        json={"entryDate": days[21]},
    )
    sent: list[dict] = []
    save_notify_config(local_settings, ntfy_topic="topic")
    notifier = AlertNotifier(local_settings, ntfy_sender=lambda config, payload: sent.append(payload))

    run_day(local_settings, days[24], notifier=notifier)

    payload = detail_alert_payload(plan_detail(client, plan["id"]), "exit_alert")
    assert payload["holdingsAsOf"] == "2025-12-20"
    assert payload["holdingsStale"] is True
    alert_messages = [item for item in sent if "离场提醒" in item["subject"]]
    assert len(alert_messages) == 1
    text = alert_messages[0]["text"]
    assert "持仓数据截至 2025-12-20" in text
    assert "不构成投资建议" in text
    assert "离场提醒" in text
    assert "贵州茅台" in text
    assert "趋势突破" in text
    assert "关键价位" in text


# --- 推送、额度与日志 -------------------------------------------------------


def save_notify_config(settings, **fields) -> None:
    conn = meta_db.connect(settings.meta_dir, settings.timezone)
    try:
        notify_store.save_config(conn, fields, timezone=settings.timezone)
    finally:
        conn.close()


def test_plan_alert_text_is_self_contained():
    alert = {
        "kind": "plan",
        "id": 7,
        "action": "exit",
        "code": CODE,
        "name": "贵州茅台",
        "template": "trend_breakout",
        "templateLabel": "趋势突破",
        "tradeDate": "2026-01-09",
        "payload": {
            "entryDate": "2026-01-05",
            "entryRef": 10.5,
            "initialStop": 10.1,
            "targetPrice": 10.9,
            "trailingLine": 9.66,
            "conditions": [
                {"key": "initial_stop", "label": "收盘跌破初始止损", "price": 10.1},
                {"key": "time_stop", "label": "时间止损", "price": 10.9},
            ],
            "holdingsAsOf": "2026-01-09",
            "holdingsStale": False,
        },
    }
    text = notify.plan_alert_text(alert)
    for fragment in (
        "离场提醒",
        CODE,
        "贵州茅台",
        "趋势突破",
        "离场条件",
        "关键价位",
        "数据日期：2026-01-09",
        "持仓数据截至 2026-01-09",
        "不构成投资建议",
    ):
        assert fragment in text


def test_unconfigured_notifier_creates_plan_event_without_delivery(
    client, local_settings, clock
):
    days = business_days(30)
    write_market(local_settings, trend_rows())
    clock["today"] = date.fromisoformat(days[21])
    plan = create_plan(client)

    run_day(local_settings, days[21], notifier=None)

    events = plan_events(local_settings, plan["id"])
    assert [e["event_type"] for e in events] == ["entry_alert"]
    assert events[0]["pushed_at"] is None
    conn = meta_db.connect(local_settings.meta_dir, local_settings.timezone)
    try:
        assert conn.execute("SELECT COUNT(*) FROM notification_log").fetchone()[0] == 0
    finally:
        conn.close()


def test_plan_alerts_take_daily_quota_before_rules(client, local_settings, clock):
    days = business_days(30)
    write_market(local_settings, trend_rows())
    clock["today"] = date.fromisoformat(days[21])
    plan = create_plan(client)

    conn = meta_db.connect(local_settings.meta_dir, local_settings.timezone)
    try:
        rule = rule_store.create_rule(
            conn,
            type="ma_cross",
            name="均线 2 日",
            scope="single",
            scope_code=CODE,
            window=2,
        )
    finally:
        conn.close()
    save_notify_config(local_settings, ntfy_topic="topic", daily_limit=1)
    sent: list[dict] = []
    notifier = AlertNotifier(local_settings, ntfy_sender=lambda config, payload: sent.append(payload))

    run_day(local_settings, days[21], notifier=notifier)

    # 计划提醒先占唯一额度，规则预警留在库里未推送
    plan_event_rows = plan_events(local_settings, plan["id"])
    assert len(plan_event_rows) == 1
    assert plan_event_rows[0]["pushed_at"] is not None
    conn = meta_db.connect(local_settings.meta_dir, local_settings.timezone)
    try:
        rule_rows = conn.execute(
            "SELECT * FROM rule_state_event WHERE rule_id = ?", (rule.id,)
        ).fetchall()
        assert len(rule_rows) == 1
        assert rule_rows[0]["event"] == "enter"
        assert rule_rows[0]["pushed_at"] is None
        logs = conn.execute("SELECT * FROM notification_log").fetchall()
        alert_logs = [
            row
            for row in logs
            if row["event_id"] is not None or row["plan_event_id"] is not None
        ]
        assert len(alert_logs) == 1
        assert alert_logs[0]["plan_event_id"] == plan_event_rows[0]["id"]
        assert alert_logs[0]["event_id"] is None
    finally:
        conn.close()
    alert_messages = [item for item in sent if "收盘日报" not in item["subject"]]
    assert len(alert_messages) == 1
    assert "入场提醒" in alert_messages[0]["subject"]

    # 同日重跑：不重复推送、不重复占额度，规则仍超限
    run_day(local_settings, days[21], notifier=notifier)
    alert_messages = [item for item in sent if "收盘日报" not in item["subject"]]
    assert len(alert_messages) == 1
    assert len(plan_events(local_settings, plan["id"])) == 1


def test_excess_plan_alerts_are_not_marked_pushed(client, local_settings, clock):
    days = business_days(30)
    write_market(local_settings, trend_rows(CODE) + trend_rows(CODE_B))
    clock["today"] = date.fromisoformat(days[21])
    first = create_plan(client, code=CODE)
    second = create_plan(client, code=CODE_B)
    save_notify_config(local_settings, ntfy_topic="topic", daily_limit=1)
    sent: list[dict] = []
    notifier = AlertNotifier(local_settings, ntfy_sender=lambda config, payload: sent.append(payload))

    run_day(local_settings, days[21], notifier=notifier)

    rows = plan_events(local_settings, first["id"]) + plan_events(local_settings, second["id"])
    assert len(rows) == 2
    pushed = [row for row in rows if row["pushed_at"] is not None]
    not_pushed = [row for row in rows if row["pushed_at"] is None]
    assert len(pushed) == 1
    assert len(not_pushed) == 1
    alert_messages = [item for item in sent if "收盘日报" not in item["subject"]]
    assert len(alert_messages) == 1


def test_plan_eval_failure_does_not_block_rules_or_report(
    client, local_settings, clock, monkeypatch
):
    days = business_days(30)
    write_market(local_settings, trend_rows())
    clock["today"] = date.fromisoformat(days[21])
    plan = create_plan(client)

    conn = meta_db.connect(local_settings.meta_dir, local_settings.timezone)
    try:
        rule = rule_store.create_rule(
            conn,
            type="ma_cross",
            name="均线 2 日",
            scope="single",
            scope_code=CODE,
            window=2,
        )
    finally:
        conn.close()

    def boom(*args, **kwargs):
        raise RuntimeError("计划求值炸了")

    monkeypatch.setattr(plan_eval, "evaluate_day", boom)

    record = run_day(local_settings, days[21])

    by_name = {stage["stage"]: stage for stage in record["stages"]}
    assert record["status"] == "failed"
    assert by_name["evaluate"]["status"] == "failed"
    assert "计划求值炸了" in by_name["evaluate"]["error"]
    assert by_name["report"]["status"] == "ok"
    assert plan_events(local_settings, plan["id"]) == []
    conn = meta_db.connect(local_settings.meta_dir, local_settings.timezone)
    try:
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM rule_state_event WHERE rule_id = ? AND event = 'enter'",
                (rule.id,),
            ).fetchone()[0]
            == 1
        )
        assert conn.execute("SELECT COUNT(*) FROM daily_report").fetchone()[0] == 1
    finally:
        conn.close()


def test_old_notification_log_is_migrated_and_old_rows_count_as_rule_source(tmp_path):
    meta_dir = tmp_path / "meta"
    meta_dir.mkdir()
    raw = sqlite3.connect(meta_dir / "meta.db")
    raw.executescript(
        """
        CREATE TABLE notification_log (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            event_id     INTEGER,
            trade_date   TEXT NOT NULL,
            channel      TEXT,
            result       TEXT NOT NULL,
            detail       TEXT,
            attempted_at TEXT NOT NULL
        );
        INSERT INTO notification_log (event_id, trade_date, channel, result, attempted_at)
        VALUES (1, '2026-06-11', 'ntfy', 'ok', '2026-06-11T15:00:00+08:00');
        """
    )
    raw.commit()
    raw.close()

    conn = meta_db.connect(meta_dir, "Asia/Shanghai")
    try:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(notification_log)")}
        assert "plan_event_id" in columns
        assert notify_store.attempted_ids(conn, "2026-06-11") == {1}
        assert notify_store.attempted_keys(conn, "2026-06-11") == {("rule", 1)}
        with pytest.raises(ValueError):
            notify_store.log_attempt(
                conn,
                event_id=2,
                plan_event_id=3,
                trade_date="2026-06-11",
                channel="ntfy",
                result="ok",
            )
    finally:
        conn.close()
