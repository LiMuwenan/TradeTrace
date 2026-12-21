# -*- coding: utf-8 -*-
"""网格计划每日求值与格位台账（09 号票）。

覆盖：首档入场与跨多档合并、T+1 虚拟成交（涨停作废、跌停与停牌顺延）、
逐格配对卖出与卖后回待买、满格只留卖单、上沿 completed、三种破网变体、
中途空仓不结束且不被快照消失收口、新周期收口、格位手动修正、同日重跑幂等、
计划提醒先占每日额度与推送文案。
"""
from __future__ import annotations

import math
from datetime import date, datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.factory import create_app
from app.services import holdings as holdings_service
from app.services import notify, plan_eval, plans as plans_service
from app.services.notify import AlertNotifier
from app.storage import meta_db, notify_store, rule_store
from app.storage.stock_names import StockNameCache
from factories import market_rows, write_market

CODE = "sh.600519"
NAME = "贵州茅台"
NAMES = {CODE: NAME, "sz.000001": "平安银行"}
PLANS_URL = "/api/v1/plans"
SNAPSHOT_URL = "/api/v1/holdings/snapshot"
TODAY = date(2026, 1, 5)
NOW = datetime(2026, 1, 10, 4, 0, tzinfo=timezone.utc)


class FakeProvider:
    def fetch_names(self) -> dict[str, str]:
        return dict(NAMES)


@pytest.fixture
def clock(monkeypatch):
    state = {"today": TODAY, "now": NOW}
    monkeypatch.setattr(plans_service, "_today", lambda settings: state["today"])
    monkeypatch.setattr(plan_eval, "_utcnow", lambda: state["now"])
    monkeypatch.setattr(holdings_service, "_utcnow", lambda: state["now"])
    return state


@pytest.fixture
def client(local_settings, clock):
    cache = StockNameCache(local_settings.meta_dir, FakeProvider())
    cache.refresh()
    return TestClient(create_app(local_settings, stock_names=cache))


def historical_days(count: int = 80) -> list[str]:
    day = TODAY
    days: list[str] = []
    while len(days) < count:
        if day.weekday() < 5:
            days.append(day.isoformat())
        day -= timedelta(days=1)
    days.reverse()
    return days


def future_days(count: int, start: str = "2026-01-06") -> list[str]:
    day = date.fromisoformat(start)
    days: list[str] = []
    while len(days) < count:
        if day.weekday() < 5:
            days.append(day.isoformat())
        day += timedelta(days=1)
    return days


def grid_history_rows(code: str = CODE, count: int = 80) -> list[dict]:
    """与 08 号票同一份 80 日震荡行情：上沿 11.85 / 下沿 8.15 / 5 格。"""
    days = historical_days(count)
    closes = [
        round(10 + 1.5 * math.sin(2 * math.pi * ((index + 2) % 20) / 20), 2)
        for index in range(count)
    ]
    highs = [round(close + 0.35, 2) for close in closes]
    lows = [round(close - 0.35, 2) for close in closes]
    return market_rows(code, closes, start=days[0], highs=highs, lows=lows)


def future_row(
    code: str,
    trade_date: str,
    close: float,
    *,
    open_px: float | None = None,
    preclose: float | None = None,
    high: float | None = None,
    low: float | None = None,
    tradestatus: int = 1,
    is_st: int = 0,
    volume: float = 1000.0,
) -> dict:
    open_value = close if open_px is None else open_px
    preclose_value = close if preclose is None else preclose
    high_value = max(open_value, close) if high is None else high
    low_value = min(open_value, close) if low is None else low
    pct = (close - preclose_value) / preclose_value * 100 if preclose_value else 0.0
    return {
        "date": trade_date,
        "code": code,
        "open": open_value,
        "high": high_value,
        "low": low_value,
        "close": close,
        "preclose": preclose_value,
        "volume": volume,
        "amount": 100_000_000.0,
        "adjustflag": 3,
        "turn": 1.0,
        "tradestatus": tradestatus,
        "pctChg": pct,
        "peTTM": 10.0,
        "pbMRQ": 1.0,
        "psTTM": 1.0,
        "pcfNcfTTM": 1.0,
        "isST": is_st,
        "back_factor": 1.0,
    }


def build_rows(specs: list[dict], *, code: str = CODE) -> tuple[list[dict], list[str]]:
    days = future_days(len(specs))
    rows = []
    for day, spec in zip(days, specs):
        spec = dict(spec)
        close = spec.pop("close")
        rows.append(future_row(code, day, close, **spec))
    return rows, days


def prepare_market(settings, specs: list[dict]) -> list[str]:
    rows, days = build_rows(specs)
    write_market(settings, grid_history_rows() + rows)
    return days


def create_grid(
    client: TestClient,
    *,
    params: dict | None = None,
    plan_capital: float = 20000.0,
    code: str = "600519",
) -> dict:
    body: dict = {
        "code": code,
        "template": "grid",
        "planCapital": plan_capital,
        "params": params or {},
    }
    response = client.post(PLANS_URL, json=body)
    assert response.status_code == 201, response.text
    return response.json()["data"]


def plan_detail(client: TestClient, plan_id: int) -> dict:
    response = client.get(f"{PLANS_URL}/{plan_id}")
    assert response.status_code == 200, response.text
    return response.json()["data"]


def level_map(detail: dict) -> dict[int, dict]:
    return {int(level["level"]): level for level in detail["grid"]["levels"]}


def plan_events(settings, plan_id: int) -> list[dict]:
    conn = meta_db.connect(settings.meta_dir, settings.timezone)
    try:
        rows = conn.execute(
            "SELECT * FROM plan_event WHERE plan_id = ? ORDER BY trade_date, id",
            (plan_id,),
        ).fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


def alert_events(settings, plan_id: int) -> list[dict]:
    return [
        event
        for event in plan_events(settings, plan_id)
        if event["event_type"] in ("entry_alert", "exit_alert")
    ]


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


def save_notify_config(settings, **fields) -> None:
    conn = meta_db.connect(settings.meta_dir, settings.timezone)
    try:
        notify_store.save_config(conn, fields, timezone=settings.timezone)
    finally:
        conn.close()


def count_rows(settings, table: str, where: str = "") -> int:
    conn = meta_db.connect(settings.meta_dir, settings.timezone)
    try:
        sql = f"SELECT COUNT(*) AS c FROM {table}"
        if where:
            sql += f" WHERE {where}"
        return int(conn.execute(sql).fetchone()["c"])
    finally:
        conn.close()


def push_snapshot(
    client: TestClient,
    *,
    snapshot_id: str,
    generated_at: str,
    holdings: list[dict] | None = None,
) -> dict:
    payload = {
        "schemaVersion": 1,
        "snapshotId": snapshot_id,
        "generatedAt": generated_at,
        "dataRevision": 1,
        "holdings": holdings or [],
        "unmapped": [],
    }
    response = client.post(SNAPSHOT_URL, json=payload)
    assert response.status_code == 200, response.text
    return response.json()["data"]


# 入场 → 次日开盘虚拟成交 → 持有中的最小场景
HOLDING_SPECS = [
    {"close": 10.3, "open_px": 10.3},
    {"close": 10.5, "open_px": 10.3},
]


# --- 首档入场 / 跨多档合并 / T+1 虚拟成交 ------------------------------------


def test_first_touch_entry_alert_and_next_open_fill_activates(client, local_settings):
    days = prepare_market(local_settings, HOLDING_SPECS)
    plan = create_grid(client)
    plan_id = plan["id"]

    run_day(local_settings, days[0])

    events = alert_events(local_settings, plan_id)
    assert [event["event_type"] for event in events] == ["entry_alert"]
    detail = plan_detail(client, plan_id)
    assert detail["status"] == "pending"
    assert detail["entryEdgeState"] == "triggered"
    payload = detail["events"][0]["payload"]
    assert payload["action"] == "entry"
    assert payload["template"] == "grid"
    assert payload["templateLabel"] == "网格"
    assert "次日开盘买入第 4 格" in payload["summary"]
    assert "合计 300 股" in payload["summary"]
    assert [item["level"] for item in payload["levels"]] == [4]
    assert payload["levels"][0]["shares"] == 300
    assert any(
        condition["label"] == "次日开盘买入第 4 格"
        for condition in payload["conditions"]
    )
    levels = level_map(detail)
    assert all(level["status"] == "pending_buy" for level in levels.values())
    assert detail["grid"]["pendingOrders"][0]["level"] == 4

    # 同一交易日重跑：不重复写事件、不重复挂单
    run_day(local_settings, days[0])
    assert len(alert_events(local_settings, plan_id)) == 1
    again = plan_detail(client, plan_id)
    assert len(again["grid"]["pendingOrders"]) == 1

    # 次日开盘成交：激活为持有中
    run_day(local_settings, days[1])
    detail = plan_detail(client, plan_id)
    assert detail["status"] == "holding"
    assert detail["statusReason"] == "grid"
    assert detail["entryDate"] == days[1]
    levels = level_map(detail)
    assert levels[4]["status"] == "bought_wait_sell"
    assert levels[4]["heldShares"] == 300
    assert all(levels[number]["heldShares"] == 0 for number in (1, 2, 3, 5))
    assert detail["grid"]["pendingOrders"] == []
    assert len(alert_events(local_settings, plan_id)) == 1

    # 列表同样反映最新格位与已买份数
    listing = client.get(PLANS_URL).json()["data"]
    item = listing["items"][0]
    listed_levels = {int(level["level"]): level for level in item["grid"]["levels"]}
    assert listed_levels[4]["status"] == "bought_wait_sell"
    assert listed_levels[4]["heldShares"] == 300


def test_gap_across_multiple_levels_merges_into_one_alert(client, local_settings):
    days = prepare_market(
        local_settings,
        [
            {"close": 9.0, "open_px": 9.0},  # 越过 L4=10.376 与 L3=9.634
            {"close": 9.2, "open_px": 9.0},
        ],
    )
    plan = create_grid(client)
    plan_id = plan["id"]

    run_day(local_settings, days[0])

    events = alert_events(local_settings, plan_id)
    assert [event["event_type"] for event in events] == ["entry_alert"]
    detail = plan_detail(client, plan_id)
    payload = detail["events"][0]["payload"]
    assert [item["level"] for item in payload["levels"]] == [4, 3]
    assert [item["shares"] for item in payload["levels"]] == [300, 400]
    assert "合计 700 股" in payload["summary"]
    labels = [condition["label"] for condition in payload["conditions"]]
    assert labels == ["次日开盘买入第 4 格", "次日开盘买入第 3 格"]
    assert len(detail["grid"]["pendingOrders"]) == 2

    run_day(local_settings, days[1])
    detail = plan_detail(client, plan_id)
    assert detail["status"] == "holding"
    levels = level_map(detail)
    assert levels[4]["status"] == "bought_wait_sell"
    assert levels[4]["heldShares"] == 300
    assert levels[3]["status"] == "bought_wait_sell"
    assert levels[3]["heldShares"] == 400
    assert all(levels[number]["status"] == "pending_buy" for number in (1, 2, 5))
    assert len(alert_events(local_settings, plan_id)) == 1


def test_limit_up_next_open_voids_buy_and_plan_stays_pending(client, local_settings):
    days = prepare_market(
        local_settings,
        [
            {"close": 10.3, "open_px": 10.3},
            {"close": 10.9, "open_px": 11.33, "preclose": 10.3},  # 涨停开盘
            {"close": 10.5, "open_px": 10.5},
            {"close": 10.3, "open_px": 10.5},
            {"close": 10.5, "open_px": 10.3},
        ],
    )
    plan = create_grid(client)
    plan_id = plan["id"]

    run_day(local_settings, days[0])
    assert len(alert_events(local_settings, plan_id)) == 1

    run_day(local_settings, days[1])
    detail = plan_detail(client, plan_id)
    assert detail["status"] == "pending"
    assert detail["entryEdgeState"] == "armed"
    levels = level_map(detail)
    assert levels[4]["status"] == "pending_buy"
    assert levels[4]["heldShares"] == 0
    assert detail["grid"]["pendingOrders"] == []
    assert len(alert_events(local_settings, plan_id)) == 1

    # 条件持续满足（收盘仍低于档位）不产生新边沿
    run_day(local_settings, days[2])
    assert len(alert_events(local_settings, plan_id)) == 1

    # 回落后再触档：新边沿；次日开盘成交激活
    run_day(local_settings, days[3])
    events = alert_events(local_settings, plan_id)
    assert [event["trade_date"] for event in events] == [days[0], days[3]]
    assert plan_detail(client, plan_id)["status"] == "pending"

    run_day(local_settings, days[4])
    detail = plan_detail(client, plan_id)
    assert detail["status"] == "holding"
    assert detail["entryDate"] == days[4]
    assert level_map(detail)[4]["status"] == "bought_wait_sell"
    assert level_map(detail)[4]["heldShares"] == 300


def test_buy_order_defers_on_suspension_then_fills(client, local_settings):
    days = prepare_market(
        local_settings,
        [
            {"close": 10.3, "open_px": 10.3},
            {"close": 10.3, "open_px": 10.3, "tradestatus": 0},
            {"close": 10.5, "open_px": 10.3},
        ],
    )
    plan = create_grid(client)
    plan_id = plan["id"]

    run_day(local_settings, days[0])
    assert len(alert_events(local_settings, plan_id)) == 1

    run_day(local_settings, days[1])  # 停牌顺延
    detail = plan_detail(client, plan_id)
    assert detail["status"] == "pending"
    assert len(detail["grid"]["pendingOrders"]) == 1
    assert level_map(detail)[4]["status"] == "pending_buy"

    run_day(local_settings, days[2])
    detail = plan_detail(client, plan_id)
    assert detail["status"] == "holding"
    assert detail["entryDate"] == days[2]
    assert level_map(detail)[4]["status"] == "bought_wait_sell"
    assert level_map(detail)[4]["heldShares"] == 300


# --- 配对卖出 / 卖后回待买 / 顺延 -------------------------------------------


def test_sell_alert_defers_on_limit_down_and_suspension_then_fills_and_returns_pending(
    client, local_settings
):
    days = prepare_market(
        local_settings,
        [
            {"close": 10.3, "open_px": 10.3},
            {"close": 10.5, "open_px": 10.3},  # 买入 L4 成交，激活
            {"close": 11.118, "open_px": 10.5},  # 触及 L5，卖出提醒
            {"close": 10.2, "open_px": 10.0, "preclose": 11.118},  # 跌停开盘顺延
            {"close": 10.2, "open_px": 10.2, "tradestatus": 0},  # 停牌顺延
            {"close": 10.5, "open_px": 10.5},  # 成交卖出
        ],
    )
    plan = create_grid(client)
    plan_id = plan["id"]

    run_day(local_settings, days[0])
    run_day(local_settings, days[1])
    assert plan_detail(client, plan_id)["status"] == "holding"

    run_day(local_settings, days[2])
    detail = plan_detail(client, plan_id)
    events = alert_events(local_settings, plan_id)
    assert [event["event_type"] for event in events] == ["entry_alert", "exit_alert"]
    sell_event = events[1]
    assert sell_event["trade_date"] == days[2]
    sell_payload = detail["events"][-1]["payload"]
    assert sell_payload["action"] == "sell"
    assert any(
        condition["label"] == "次日开盘卖出第 4 格对应的一份"
        for condition in sell_payload["conditions"]
    )
    assert [item["level"] for item in sell_payload["levels"]] == [4]
    assert sell_payload["levels"][0]["shares"] == 300
    assert detail["exitTriggered"] is False
    levels = level_map(detail)
    assert levels[4]["status"] == "bought_wait_sell"
    assert levels[4]["heldShares"] == 300

    run_day(local_settings, days[3])  # 跌停开盘：卖单顺延
    detail = plan_detail(client, plan_id)
    assert any(order["action"] == "sell" for order in detail["grid"]["pendingOrders"])
    assert level_map(detail)[4]["status"] == "bought_wait_sell"

    run_day(local_settings, days[4])  # 停牌：继续顺延
    detail = plan_detail(client, plan_id)
    assert any(order["action"] == "sell" for order in detail["grid"]["pendingOrders"])
    assert level_map(detail)[4]["heldShares"] == 300

    run_day(local_settings, days[5])  # 可成交：卖出成交，档位回到待买
    detail = plan_detail(client, plan_id)
    levels = level_map(detail)
    assert levels[4]["status"] == "pending_buy"
    assert levels[4]["heldShares"] == 0
    assert detail["grid"]["pendingOrders"] == []
    assert detail["status"] == "holding"
    assert [event["event_type"] for event in alert_events(local_settings, plan_id)] == [
        "entry_alert",
        "exit_alert",
    ]


def test_sell_then_rebuy_same_level_can_trigger_again(client, local_settings):
    days = prepare_market(
        local_settings,
        [
            {"close": 10.3, "open_px": 10.3},
            {"close": 10.5, "open_px": 10.3},  # 买入 L4
            {"close": 11.118, "open_px": 10.5},  # 到 L5 写卖出提醒
            {"close": 11.0, "open_px": 11.118},  # 卖出成交，L4 回待买
            {"close": 10.3, "open_px": 11.0},  # 再次触档
            {"close": 10.5, "open_px": 10.3},  # 再次买入成交
        ],
    )
    plan = create_grid(client)
    plan_id = plan["id"]

    for index in range(4):
        run_day(local_settings, days[index])
    detail = plan_detail(client, plan_id)
    assert level_map(detail)[4]["status"] == "pending_buy"
    assert level_map(detail)[4]["heldShares"] == 0

    run_day(local_settings, days[4])
    events = alert_events(local_settings, plan_id)
    assert [event["trade_date"] for event in events] == [
        days[0],
        days[2],
        days[4],
    ]
    assert detail["status"] == "holding"
    payload = plan_detail(client, plan_id)["events"][-1]["payload"]
    assert payload["action"] == "entry"
    assert [item["level"] for item in payload["levels"]] == [4]

    run_day(local_settings, days[5])
    detail = plan_detail(client, plan_id)
    levels = level_map(detail)
    assert levels[4]["status"] == "bought_wait_sell"
    assert levels[4]["heldShares"] == 300


# --- 满格 / 资金用尽 / 收口 -------------------------------------------------


def test_full_grid_only_produces_sell_alerts(client, local_settings):
    days = prepare_market(
        local_settings,
        HOLDING_SPECS
        + [
            {"close": 9.5, "open_px": 10.5},
        ],
    )
    plan = create_grid(client)
    plan_id = plan["id"]
    run_day(local_settings, days[0])
    run_day(local_settings, days[1])
    # 模拟满格 / 资金用尽：把其余档位补记为已买
    for level in (1, 2, 3, 5):
        response = client.patch(
            f"{PLANS_URL}/{plan_id}/grid-levels/{level}",
            json={"filled": True},
        )
        assert response.status_code == 200, response.text
    detail = plan_detail(client, plan_id)
    levels = level_map(detail)
    assert all(level["status"] == "bought_wait_sell" for level in levels.values())
    assert sum(level["heldShares"] for level in levels.values()) == 1800

    run_day(local_settings, days[2])
    events = alert_events(local_settings, plan_id)
    day3_events = [event for event in events if event["trade_date"] == days[2]]
    assert day3_events
    assert all(event["event_type"] == "exit_alert" for event in day3_events)
    payload = plan_detail(client, plan_id)["events"][-1]["payload"]
    assert payload["action"] == "sell"
    assert plan_detail(client, plan_id)["status"] == "holding"


def test_close_above_upper_clears_holdings_and_exits_completed(client, local_settings):
    days = prepare_market(
        local_settings,
        HOLDING_SPECS
        + [
            {"close": 11.9, "open_px": 11.0},
        ],
    )
    plan = create_grid(client)
    plan_id = plan["id"]
    run_day(local_settings, days[0])
    run_day(local_settings, days[1])

    run_day(local_settings, days[2])
    detail = plan_detail(client, plan_id)
    assert detail["status"] == "exited"
    assert detail["statusReason"] == "completed"
    assert detail["endedAt"] is not None
    levels = level_map(detail)
    assert all(level["heldShares"] == 0 for level in levels.values())
    assert all(level["status"] == "pending_buy" for level in levels.values())
    assert detail["grid"]["pendingOrders"] == []
    events = alert_events(local_settings, plan_id)
    assert [event["event_type"] for event in events] == ["entry_alert", "exit_alert"]
    assert events[1]["trade_date"] == days[2]
    payload = detail["events"][-1]["payload"]
    assert payload["action"] == "exit"
    assert "突破上沿" in payload["summary"]
    assert payload["conditions"][0]["key"] == "grid_upper_breakout"
    assert any(item["level"] == 4 for item in payload["levels"])


# --- 三种破网变体 ------------------------------------------------------------


@pytest.mark.parametrize("variant", ["stop_add"])
def test_breakout_stop_add_stops_buying_and_keeps_holding(client, local_settings, variant):
    days = prepare_market(
        local_settings,
        HOLDING_SPECS
        + [
            {"close": 8.0, "open_px": 8.0},
            {"close": 8.1, "open_px": 8.1},
        ],
    )
    plan = create_grid(client, params={"breakoutVariant": variant})
    plan_id = plan["id"]
    run_day(local_settings, days[0])
    run_day(local_settings, days[1])

    run_day(local_settings, days[2])
    detail = plan_detail(client, plan_id)
    assert detail["status"] == "holding"
    state = detail["grid"]["breakoutState"]
    assert state["active"] is True
    assert state["variant"] == "stop_add"
    assert state["cleared"] is False
    assert level_map(detail)[4]["heldShares"] == 300
    assert [event["event_type"] for event in alert_events(local_settings, plan_id)] == [
        "entry_alert"
    ]

    # 破网后不再产生买入提醒，保持持有中
    run_day(local_settings, days[3])
    events = alert_events(local_settings, plan_id)
    assert [event["event_type"] for event in events] == ["entry_alert"]
    assert plan_detail(client, plan_id)["status"] == "holding"


def test_breakout_stop_and_clear_waits_for_extra_drop_then_clears(client, local_settings):
    days = prepare_market(
        local_settings,
        HOLDING_SPECS
        + [
            {"close": 8.0, "open_px": 8.0},  # 破下沿但未到再跌 5%
            {"close": 7.7, "open_px": 7.7},  # 低于 8.15 × 0.95 = 7.7425
        ],
    )
    plan = create_grid(
        client,
        params={"breakoutVariant": "stop_and_clear", "breakoutDropPct": 5.0},
    )
    plan_id = plan["id"]
    run_day(local_settings, days[0])
    run_day(local_settings, days[1])

    run_day(local_settings, days[2])
    detail = plan_detail(client, plan_id)
    assert detail["status"] == "holding"
    state = detail["grid"]["breakoutState"]
    assert state["active"] is True
    assert state["cleared"] is False
    assert [event["event_type"] for event in alert_events(local_settings, plan_id)] == [
        "entry_alert"
    ]

    run_day(local_settings, days[3])
    detail = plan_detail(client, plan_id)
    assert detail["status"] == "exited"
    assert detail["statusReason"] == "breakout"
    levels = level_map(detail)
    assert all(level["heldShares"] == 0 for level in levels.values())
    events = alert_events(local_settings, plan_id)
    assert [event["event_type"] for event in events] == ["entry_alert", "exit_alert"]
    assert events[1]["trade_date"] == days[3]
    payload = detail["events"][-1]["payload"]
    assert payload["action"] == "exit"
    assert "跌破下沿" in payload["summary"]
    assert payload["conditions"][0]["key"] == "grid_lower_breakout"


def test_breakout_clear_on_break_exits_same_day_with_alert(client, local_settings):
    days = prepare_market(
        local_settings,
        HOLDING_SPECS
        + [
            {"close": 8.0, "open_px": 8.0},
        ],
    )
    plan = create_grid(client, params={"breakoutVariant": "clear_on_break"})
    plan_id = plan["id"]
    run_day(local_settings, days[0])
    run_day(local_settings, days[1])

    run_day(local_settings, days[2])
    detail = plan_detail(client, plan_id)
    assert detail["status"] == "exited"
    assert detail["statusReason"] == "breakout"
    levels = level_map(detail)
    assert all(level["heldShares"] == 0 for level in levels.values())
    events = alert_events(local_settings, plan_id)
    assert [event["event_type"] for event in events] == ["entry_alert", "exit_alert"]
    assert events[1]["trade_date"] == days[2]
    payload = detail["events"][-1]["payload"]
    assert payload["action"] == "exit"
    assert "跌破下沿" in payload["summary"]
    assert "清仓" in payload["summary"]


# --- 快照例外 / 新周期收口 ---------------------------------------------------


def test_sold_out_grid_stays_holding_and_snapshot_disappearance_does_not_close(
    client, local_settings
):
    days = prepare_market(
        local_settings,
        [
            {"close": 10.3, "open_px": 10.3},
            {"close": 10.5, "open_px": 10.3},  # 买入 L4
            {"close": 11.118, "open_px": 10.5},  # 卖出提醒
            {"close": 11.0, "open_px": 11.118},  # 卖出成交，中途空仓
        ],
    )
    plan = create_grid(client)
    plan_id = plan["id"]
    for index in range(4):
        run_day(local_settings, days[index])

    detail = plan_detail(client, plan_id)
    assert detail["status"] == "holding"
    assert all(level["heldShares"] == 0 for level in detail["grid"]["levels"])

    outcome = push_snapshot(
        client,
        snapshot_id="snap-empty",
        generated_at="2026-01-12T00:00:00Z",
    )
    assert outcome["outcome"] == "accepted"
    detail = plan_detail(client, plan_id)
    assert detail["status"] == "holding"
    assert [event["type"] for event in detail["events"] if event["type"] == "auto_exit"] == []


def test_grid_new_cycle_closes_old_plan(client, local_settings):
    days = prepare_market(local_settings, HOLDING_SPECS)
    plan = create_grid(client)
    plan_id = plan["id"]
    run_day(local_settings, days[0])
    run_day(local_settings, days[1])
    entry_date = plan_detail(client, plan_id)["entryDate"]
    assert entry_date == days[1]

    outcome = push_snapshot(
        client,
        snapshot_id="snap-new-cycle",
        generated_at="2026-01-13T00:00:00Z",
        holdings=[
            {
                "accountId": "acc-1",
                "accountName": "华泰证券",
                "code": "600519",
                "name": NAME,
                "shares": 300,
                "avgCost": 10.3,
                "cycleCost": -3090.0,
                "cycleStartDate": "2026-01-13",
            }
        ],
    )
    assert outcome["outcome"] == "accepted"

    detail = plan_detail(client, plan_id)
    assert detail["status"] == "exited"
    assert detail["statusReason"] == "newCycle"
    assert any(event["type"] == "auto_exit" for event in detail["events"])


# --- 格位手动修正 ------------------------------------------------------------


def test_manual_grid_level_fix_reflects_in_detail_and_list_without_push(
    client, local_settings
):
    days = prepare_market(local_settings, HOLDING_SPECS)
    plan = create_grid(client)
    plan_id = plan["id"]
    run_day(local_settings, days[0])
    run_day(local_settings, days[1])

    filled = client.patch(
        f"{PLANS_URL}/{plan_id}/grid-levels/2", json={"filled": True}
    )
    assert filled.status_code == 200, filled.text
    detail = filled.json()["data"]
    level2 = level_map(detail)[2]
    assert level2["status"] == "bought_wait_sell"
    assert level2["heldShares"] == 400
    assert level_map(detail)[4]["heldShares"] == 300
    fix_event = next(event for event in detail["events"] if event["type"] == "grid_level_fix")
    assert fix_event["tradeDate"] == TODAY.isoformat()
    assert fix_event["payload"]["level"] == 2
    assert fix_event["payload"]["filled"] is True
    assert fix_event["pushedAt"] is None
    assert count_rows(local_settings, "notification_log") == 0

    listing = client.get(PLANS_URL).json()["data"]
    listed = {int(item["level"]): item for item in listing["items"][0]["grid"]["levels"]}
    assert listed[2]["status"] == "bought_wait_sell"
    assert listed[2]["heldShares"] == 400

    reverted = client.patch(
        f"{PLANS_URL}/{plan_id}/grid-levels/4", json={"filled": False}
    )
    assert reverted.status_code == 200, reverted.text
    detail = reverted.json()["data"]
    levels = level_map(detail)
    assert levels[4]["status"] == "pending_buy"
    assert levels[4]["heldShares"] == 0
    assert sum(level["heldShares"] for level in levels.values()) == 400

    missing = client.patch(
        f"{PLANS_URL}/{plan_id}/grid-levels/99", json={"filled": True}
    )
    assert missing.status_code == 400, missing.text
    assert set(missing.json()) == {"code", "message"}


def test_manual_fix_rejects_non_grid_or_terminal_plan(client, local_settings):
    days = prepare_market(local_settings, HOLDING_SPECS)
    plan = create_grid(client)
    plan_id = plan["id"]
    run_day(local_settings, days[0])
    run_day(local_settings, days[1])

    exited = client.post(f"{PLANS_URL}/{plan_id}/exit/confirm")
    assert exited.status_code == 200
    response = client.patch(
        f"{PLANS_URL}/{plan_id}/grid-levels/2", json={"filled": True}
    )
    assert response.status_code == 409, response.text

    swing = client.post(
        PLANS_URL,
        json={"code": "000001", "template": "trend_breakout", "params": {}},
    )
    assert swing.status_code == 201, swing.text
    response = client.patch(
        f"{PLANS_URL}/{swing.json()['data']['id']}/grid-levels/1",
        json={"filled": True},
    )
    assert response.status_code == 409, response.text


# --- 待入场到期 --------------------------------------------------------------


def test_pending_grid_expires_after_ten_trading_days_without_touch(
    client, local_settings, clock
):
    specs = [{"close": 10.8, "open_px": 10.8} for _ in range(12)]
    days = prepare_market(local_settings, specs)
    plan = create_grid(client)
    plan_id = plan["id"]

    run_day(local_settings, days[0])
    run_day(local_settings, days[8])  # 第 10 个交易日：仍在有效期
    detail = plan_detail(client, plan_id)
    assert detail["status"] == "pending"
    assert alert_events(local_settings, plan_id) == []

    clock["today"] = date.fromisoformat(days[9])  # 第 11 个交易日：自动失效
    detail = plan_detail(client, plan_id)
    assert detail["status"] == "invalidated"
    assert detail["statusReason"] == "expired"
    assert [event["type"] for event in detail["events"]] == ["expired"]
    assert alert_events(local_settings, plan_id) == []


# --- 提醒、额度、幂等与文案 --------------------------------------------------


def test_grid_alert_takes_daily_quota_and_rerun_is_idempotent(client, local_settings):
    days = prepare_market(local_settings, HOLDING_SPECS)
    plan = create_grid(client)
    plan_id = plan["id"]

    conn = meta_db.connect(local_settings.meta_dir, local_settings.timezone)
    try:
        rule = rule_store.create_rule(
            conn,
            type="oversold",
            name="超跌 5%",
            scope="single",
            scope_code=CODE,
            window=20,
            threshold=5.0,
        )
    finally:
        conn.close()
    save_notify_config(local_settings, ntfy_topic="topic", daily_limit=1)
    sent: list[dict] = []
    notifier = AlertNotifier(
        local_settings, ntfy_sender=lambda config, payload: sent.append(payload)
    )

    record = run_day(local_settings, days[0], notifier=notifier)
    assert record["status"] == "ok", record

    events = plan_events(local_settings, plan_id)
    assert [event["event_type"] for event in events] == ["entry_alert"]
    assert events[0]["pushed_at"] is not None
    assert count_rows(
        local_settings,
        "notification_log",
        "plan_event_id IS NOT NULL",
    ) == 1
    assert count_rows(local_settings, "notification_log", "event_id IS NOT NULL") == 0
    rule_rows = meta_db.connect(local_settings.meta_dir, local_settings.timezone)
    try:
        row = rule_rows.execute(
            "SELECT * FROM rule_state_event WHERE rule_id = ?", (rule.id,)
        ).fetchone()
        assert row is not None and row["event"] == "enter"
        assert row["pushed_at"] is None
    finally:
        rule_rows.close()

    alert_messages = [item for item in sent if "收盘日报" not in item["subject"]]
    assert len(alert_messages) == 1
    text = alert_messages[0]["text"]
    for fragment in (
        "入场提醒",
        CODE,
        NAME,
        "网格",
        "次日开盘买入第 4 格",
        "关键价位",
        "第 4 档 10.376 300 股",
        "不构成投资建议",
    ):
        assert fragment in text

    report = client.get(f"/api/v1/reports/{days[0]}").json()["data"]["report"]
    assert len(report["planAlerts"]) == 1
    alert = report["planAlerts"][0]
    assert alert["action"] == "entry"
    assert alert["template"] == "grid"
    assert [item["level"] for item in alert["levels"]] == [4]
    assert alert["pushed"] is True

    # 同一交易日重跑：不重复写事件、不重复推送、不重复占额度
    run_day(local_settings, days[0], notifier=notifier)
    assert len(plan_events(local_settings, plan_id)) == 1
    assert count_rows(
        local_settings,
        "notification_log",
        "plan_event_id IS NOT NULL",
    ) == 1
    assert len([item for item in sent if "收盘日报" not in item["subject"]]) == 1


def test_grid_sell_alert_text_is_self_contained():
    alert = {
        "kind": "plan",
        "id": 11,
        "action": "sell",
        "code": CODE,
        "name": NAME,
        "template": "grid",
        "templateLabel": "网格",
        "tradeDate": "2026-01-08",
        "payload": {
            "action": "sell",
            "conditions": [
                {
                    "label": "次日开盘卖出第 4 格对应的一份",
                    "detail": "第 4 档 10.376 元买入的一份，卖出目标第 5 档 11.118；收盘 11.12",
                    "price": 11.118,
                }
            ],
            "levels": [
                {"level": 4, "label": "第 4 档", "price": 10.376, "shares": 300}
            ],
            "holdingsAsOf": "2026-01-09",
            "holdingsStale": False,
        },
    }
    text = notify.plan_alert_text(alert)
    for fragment in (
        "卖出提醒",
        CODE,
        NAME,
        "网格",
        "卖出条件",
        "次日开盘卖出第 4 格对应的一份",
        "关键价位",
        "第 4 档 10.376 300 股",
        "数据日期：2026-01-08",
        "持仓数据截至 2026-01-09",
        "不构成投资建议",
    ):
        assert fragment in text
