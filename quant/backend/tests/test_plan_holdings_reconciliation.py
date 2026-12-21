# -*- coding: utf-8 -*-
"""交易计划与持仓快照对账（trade-plan 07）：快照匹配入场、收口、对照与提示。"""
from __future__ import annotations

import math
from datetime import date, datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.factory import create_app
from app.services import holdings as holdings_service
from app.services import plans as plans_service
from app.storage import meta_db
from factories import market_rows, write_market

PLANS_URL = "/api/v1/plans"
SNAPSHOT_URL = "/api/v1/holdings/snapshot"
TODAY = date(2026, 1, 5)
NOW = datetime(2026, 1, 5, 12, 0, 0, tzinfo=timezone.utc)


def utc_text(moment: datetime) -> str:
    return (
        moment.astimezone(timezone.utc)
        .isoformat(timespec="seconds")
        .replace("+00:00", "Z")
    )


def holding(
    *,
    account_id: str = "acc-1",
    account_name: str = "浙商证券",
    code: str = "600519",
    name: str = "贵州茅台",
    shares: int = 100,
    avg_cost: float = 1520.3456,
    cycle_cost: float = -152034.56,
    cycle_start_date: str = "2026-01-05",
) -> dict:
    return {
        "accountId": account_id,
        "accountName": account_name,
        "code": code,
        "name": name,
        "shares": shares,
        "avgCost": avg_cost,
        "cycleCost": cycle_cost,
        "cycleStartDate": cycle_start_date,
    }


def payload(
    *rows: dict,
    snapshot_id: str,
    generated_at: datetime | None = None,
    data_revision: int = 1,
) -> dict:
    return {
        "schemaVersion": 1,
        "snapshotId": snapshot_id,
        "generatedAt": utc_text(generated_at or NOW),
        "dataRevision": data_revision,
        "holdings": list(rows),
    }


@pytest.fixture
def clock(monkeypatch):
    state = {"today": TODAY, "now": NOW}
    monkeypatch.setattr(plans_service, "_today", lambda settings: state["today"])
    monkeypatch.setattr(holdings_service, "_utcnow", lambda: state["now"])
    return state


@pytest.fixture
def client(local_settings, clock) -> TestClient:
    return TestClient(create_app(local_settings))


def push(
    client: TestClient,
    *rows: dict,
    snapshot_id: str,
    generated_at: datetime | None = None,
) -> dict:
    response = client.post(
        SNAPSHOT_URL,
        json=payload(
            *rows,
            snapshot_id=snapshot_id,
            generated_at=generated_at,
        ),
    )
    assert response.status_code == 200, response.text
    return response.json()["data"]


def create(
    client: TestClient,
    *,
    code: str = "600519",
    template: str = "trend_breakout",
    plan_capital: float | None = None,
) -> dict:
    body: dict = {"code": code, "template": template, "params": {}}
    if plan_capital is not None:
        body["planCapital"] = plan_capital
    response = client.post(PLANS_URL, json=body)
    assert response.status_code == 201, response.text
    return response.json()["data"]


def grid_rows(code: str = "sh.600519", count: int = 80, end: str = "2026-01-05") -> list[dict]:
    """适合网格的震荡区间行情：80 个交易日围绕 10 元上下波动，最后一天为 2026-01-05。"""
    day = date.fromisoformat(end)
    days: list[str] = []
    while len(days) < count:
        if day.weekday() < 5:
            days.append(day.isoformat())
        day -= timedelta(days=1)
    days.reverse()
    closes = [
        round(10 + 1.5 * math.sin(2 * math.pi * ((index + 2) % 20) / 20), 2)
        for index in range(count)
    ]
    highs = [round(close + 0.35, 2) for close in closes]
    lows = [round(close - 0.35, 2) for close in closes]
    return market_rows(code, closes, start=days[0], highs=highs, lows=lows)


def get_plan(client: TestClient, plan_id: int) -> dict:
    response = client.get(f"{PLANS_URL}/{plan_id}")
    assert response.status_code == 200, response.text
    return response.json()["data"]


def count_rows(settings, table: str) -> int:
    conn = meta_db.connect(settings.meta_dir, settings.timezone)
    try:
        return int(conn.execute(f"SELECT COUNT(*) AS c FROM {table}").fetchone()["c"])
    finally:
        conn.close()


# --- 建计划时是否已持有 ------------------------------------------------------


def test_create_records_was_held_and_never_synced_is_unknown(client, local_settings):
    unknown = create(client, code="600000")
    assert unknown["wasHeld"] is None
    assert unknown["hints"] == ["请确认是否已入场", "尚未同步持仓"]

    push(
        client,
        holding(code="600519", cycle_start_date="2026-01-05"),
        snapshot_id="snap-1",
    )

    held = create(client, code="600519")
    assert held["wasHeld"] is True
    assert held["hints"] == ["请确认是否已入场"]

    not_held = create(client, code="000001")
    assert not_held["wasHeld"] is False
    assert not_held["hints"] == []


# --- 快照匹配入场 ------------------------------------------------------------


def test_snapshot_auto_matches_entry_for_plan_created_not_held(client, local_settings):
    push(client, snapshot_id="snap-0")
    plan = create(client, code="600519")
    assert plan["status"] == "pending"
    assert plan["wasHeld"] is False

    outcome = push(
        client,
        holding(code="600519", cycle_start_date="2026-01-05"),
        snapshot_id="snap-1",
        generated_at=NOW + timedelta(minutes=1),
    )

    assert outcome["outcome"] == "accepted"
    detail = get_plan(client, plan["id"])
    assert detail["status"] == "holding"
    assert detail["statusReason"] == "snapshot"
    assert detail["entryDate"] == "2026-01-05"
    assert detail["entrySource"] == "snapshot"
    assert detail["hints"] == []
    assert [(event["type"], event["tradeDate"]) for event in detail["events"]] == [
        ("entry_confirm", "2026-01-05")
    ]
    event = detail["events"][0]
    assert event["payload"] == {"entryDate": "2026-01-05", "source": "snapshot"}
    assert event["pushedAt"] is None
    assert event["pushChannel"] is None
    # 自动匹配入场不产生推送、不占每日额度、不写规则事件表
    assert count_rows(local_settings, "notification_log") == 0
    assert count_rows(local_settings, "alert_rule") == 0
    assert count_rows(local_settings, "rule_state_event") == 0


def test_snapshot_does_not_auto_match_cycle_started_before_plan_created(client):
    push(client, snapshot_id="snap-0")
    plan = create(client, code="600519")

    push(
        client,
        holding(code="600519", cycle_start_date="2026-01-04"),
        snapshot_id="snap-1",
        generated_at=NOW + timedelta(minutes=1),
    )

    detail = get_plan(client, plan["id"])
    assert detail["status"] == "pending"
    assert detail["events"] == []
    assert detail["hints"] == []


def test_never_synced_or_created_while_held_requires_manual_confirmation(client):
    # 从未同步：即使之后快照出现该代码也不自动匹配
    never_synced = create(client, code="600519")
    push(
        client,
        holding(code="600519", cycle_start_date="2026-01-05"),
        snapshot_id="snap-1",
        generated_at=NOW + timedelta(minutes=1),
    )
    detail = get_plan(client, never_synced["id"])
    assert detail["status"] == "pending"
    assert detail["hints"] == ["请确认是否已入场"]

    # 建计划时已持有：同样不自动匹配，等待手动确认
    push(
        client,
        holding(code="600519", cycle_start_date="2026-01-05"),
        holding(code="000001", name="平安银行", cycle_start_date="2026-01-05"),
        snapshot_id="snap-2",
        generated_at=NOW + timedelta(minutes=2),
    )
    held_plan = create(client, code="000001")
    assert held_plan["wasHeld"] is True
    push(
        client,
        holding(code="600519", cycle_start_date="2026-01-05"),
        holding(code="000001", name="平安银行", cycle_start_date="2026-01-05"),
        snapshot_id="snap-3",
        generated_at=NOW + timedelta(minutes=3),
    )
    detail = get_plan(client, held_plan["id"])
    assert detail["status"] == "pending"
    assert detail["hints"] == ["请确认是否已入场"]

    entered = client.post(
        f"{PLANS_URL}/{never_synced['id']}/entry/confirm",
        json={"entryDate": "2026-01-05"},
    )
    assert entered.status_code == 200, entered.text
    data = entered.json()["data"]
    assert data["status"] == "holding"
    assert data["entrySource"] == "manual"


# --- 快照消失 / 新周期 / 数量变化 -------------------------------------------


def test_snapshot_disappearance_closes_snapshot_swing_plan_without_push(
    client, local_settings
):
    push(client, snapshot_id="snap-0")
    plan = create(client, code="600519")
    push(
        client,
        holding(code="600519", cycle_start_date="2026-01-05"),
        snapshot_id="snap-1",
        generated_at=NOW + timedelta(minutes=1),
    )
    assert get_plan(client, plan["id"])["status"] == "holding"

    push(
        client,
        snapshot_id="snap-2",
        generated_at=NOW + timedelta(minutes=2),
    )

    detail = get_plan(client, plan["id"])
    assert detail["status"] == "exited"
    assert detail["statusReason"] == "snapshot"
    assert [(event["type"], event["tradeDate"]) for event in detail["events"]] == [
        ("entry_confirm", "2026-01-05"),
        ("auto_exit", "2026-01-05"),
    ]
    auto_exit = detail["events"][1]
    assert auto_exit["label"] == "自动离场"
    assert auto_exit["payload"] == {"reason": "snapshot"}
    assert auto_exit["pushedAt"] is None
    assert auto_exit["pushChannel"] is None
    assert count_rows(local_settings, "notification_log") == 0


def test_manual_source_plan_is_not_closed_by_missing_snapshot_and_shows_hint(client):
    push(client, snapshot_id="snap-0")
    plan = create(client, code="600519")
    entered = client.post(
        f"{PLANS_URL}/{plan['id']}/entry/confirm",
        json={"entryDate": "2026-01-05"},
    )
    assert entered.status_code == 200

    push(
        client,
        snapshot_id="snap-1",
        generated_at=NOW + timedelta(minutes=1),
    )

    detail = get_plan(client, plan["id"])
    assert detail["status"] == "holding"
    assert [event["type"] for event in detail["events"]] == ["entry_confirm"]
    assert detail["hints"] == ["快照中未找到该持仓，请手动确认离场"]
    assert detail["holdings"]["inSnapshot"] is False
    assert detail["holdings"]["shares"] == 0
    assert detail["holdings"]["avgCost"] is None


def test_grid_plan_is_not_closed_by_snapshot_disappearance(
    client, local_settings
):
    write_market(local_settings, grid_rows())
    push(client, snapshot_id="snap-0")
    plan = create(
        client, code="600519", template="grid", plan_capital=20000.0
    )
    push(
        client,
        holding(code="600519", cycle_start_date="2026-01-06"),
        snapshot_id="snap-1",
        generated_at=NOW + timedelta(minutes=1),
    )
    assert get_plan(client, plan["id"])["status"] == "holding"

    push(client, snapshot_id="snap-2", generated_at=NOW + timedelta(minutes=2))

    detail = get_plan(client, plan["id"])
    assert detail["status"] == "holding"
    assert [event["type"] for event in detail["events"]] == ["entry_confirm"]
    assert detail["hints"] == []


def test_expired_pending_plan_is_not_auto_matched_by_snapshot(
    client, local_settings, clock
):
    write_market(local_settings, market_rows("sh.600519", [10.0] * 15, start="2026-01-05"))
    push(client, snapshot_id="snap-0")
    plan = create(client, code="600519")

    clock["today"] = date(2026, 1, 19)
    clock["now"] = datetime(2026, 1, 19, 12, 0, tzinfo=timezone.utc)
    push(
        client,
        holding(code="600519", cycle_start_date="2026-01-06"),
        snapshot_id="snap-1",
        generated_at=datetime(2026, 1, 19, 4, 0, tzinfo=timezone.utc),
    )

    detail = get_plan(client, plan["id"])
    assert detail["status"] == "invalidated"
    assert detail["statusReason"] == "expired"
    assert [event["type"] for event in detail["events"]] == ["expired"]


def test_new_cycle_closes_old_plan_without_creating_new_plan(client):
    push(client, snapshot_id="snap-0")
    plan = create(client, code="600519")
    client.post(
        f"{PLANS_URL}/{plan['id']}/entry/confirm",
        json={"entryDate": "2026-01-05"},
    )

    push(
        client,
        holding(code="600519", cycle_start_date="2026-01-10"),
        snapshot_id="snap-1",
        generated_at=NOW + timedelta(minutes=1),
    )

    detail = get_plan(client, plan["id"])
    assert detail["status"] == "exited"
    assert detail["statusReason"] == "newCycle"
    assert [(event["type"], event["tradeDate"]) for event in detail["events"]] == [
        ("entry_confirm", "2026-01-05"),
        ("auto_exit", "2026-01-05"),
    ]
    assert detail["events"][1]["payload"] == {
        "reason": "newCycle",
        "entryDate": "2026-01-05",
        "cycleStartDate": "2026-01-10",
    }
    listing = client.get(PLANS_URL).json()["data"]
    assert listing["total"] == 1
    assert listing["items"][0]["status"] == "exited"


def test_share_count_change_and_t_keep_holding_with_same_entry_date(client):
    push(client, snapshot_id="snap-0")
    plan = create(client, code="600519")
    push(
        client,
        holding(code="600519", shares=100, cycle_start_date="2026-01-06"),
        snapshot_id="snap-1",
        generated_at=NOW + timedelta(minutes=1),
    )
    assert get_plan(client, plan["id"])["status"] == "holding"

    push(
        client,
        holding(code="600519", shares=200, cycle_start_date="2026-01-06"),
        snapshot_id="snap-2",
        generated_at=NOW + timedelta(minutes=2),
    )

    detail = get_plan(client, plan["id"])
    assert detail["status"] == "holding"
    assert detail["entryDate"] == "2026-01-06"
    assert detail["holdings"]["shares"] == 200
    assert [event["type"] for event in detail["events"]] == ["entry_confirm"]


def test_manual_exit_takes_priority_and_snapshot_discrepancy_is_reported(client):
    push(
        client,
        holding(code="600519", cycle_start_date="2026-01-05"),
        snapshot_id="snap-0",
    )
    plan = create(client, code="600519")
    assert plan["wasHeld"] is True
    client.post(
        f"{PLANS_URL}/{plan['id']}/entry/confirm",
        json={"entryDate": "2026-01-05"},
    )
    exited = client.post(f"{PLANS_URL}/{plan['id']}/exit/confirm")
    assert exited.status_code == 200

    push(
        client,
        holding(code="600519", cycle_start_date="2026-01-05"),
        snapshot_id="snap-1",
        generated_at=NOW + timedelta(minutes=1),
    )

    detail = get_plan(client, plan["id"])
    assert detail["status"] == "exited"
    assert detail["statusReason"] == "manual"
    assert [event["type"] for event in detail["events"]] == [
        "entry_confirm",
        "exit_confirm",
    ]
    assert detail["holdings"]["inSnapshot"] is True
    assert detail["holdings"]["shares"] == 100
    assert "已手动确认离场，但持仓快照仍显示持有该标的，请核对" in detail["hints"]


# --- 详情持仓对照与新鲜度 ----------------------------------------------------


def test_detail_holdings_comparison_uses_merged_cost_and_reports_stale(
    client, clock
):
    push(
        client,
        holding(
            account_id="acc-a",
            account_name="A 证券",
            code="600519",
            name="茅台A",
            shares=100,
            avg_cost=10.0,
            cycle_cost=-1000.0,
            cycle_start_date="2026-01-05",
        ),
        holding(
            account_id="acc-b",
            account_name="B 证券",
            code="600519",
            name="茅台B",
            shares=300,
            avg_cost=4.0,
            cycle_cost=200.0,
            cycle_start_date="2026-01-03",
        ),
        snapshot_id="snap-1",
        generated_at=NOW,
    )
    plan = create(client, code="600519")

    detail = get_plan(client, plan["id"])
    holdings_view = detail["holdings"]
    assert holdings_view["synced"] is True
    assert holdings_view["generatedAt"] == utc_text(NOW)
    assert holdings_view["asOf"] == "2026-01-05"
    assert holdings_view["stale"] is False
    assert holdings_view["inSnapshot"] is True
    assert holdings_view["shares"] == 400
    assert holdings_view["avgCost"] == 2.0
    assert holdings_view["cycleCost"] == -800.0
    assert holdings_view["cycleStartDate"] == "2026-01-03"
    assert [account["accountId"] for account in holdings_view["accounts"]] == [
        "acc-a",
        "acc-b",
    ]
    assert detail["hints"] == ["请确认是否已入场"]

    # 超过 7 个自然日：继续使用快照，页面提示持仓数据截至日期
    clock["now"] = NOW + timedelta(days=8)
    stale_detail = get_plan(client, plan["id"])
    assert stale_detail["holdings"]["stale"] is True
    assert stale_detail["hints"] == ["请确认是否已入场", "持仓数据截至 2026-01-05"]


def test_duplicate_or_stale_snapshot_does_not_reconcile_plans(client):
    push(client, snapshot_id="snap-0")
    plan = create(client, code="600519")
    push(
        client,
        holding(code="600519", cycle_start_date="2026-01-06"),
        snapshot_id="snap-1",
        generated_at=NOW + timedelta(minutes=1),
    )
    assert get_plan(client, plan["id"])["status"] == "holding"

    duplicate = push(
        client,
        snapshot_id="snap-1",
        generated_at=NOW + timedelta(minutes=2),
    )
    assert duplicate["outcome"] == "duplicate"

    stale = push(
        client,
        snapshot_id="snap-old",
        generated_at=NOW - timedelta(minutes=1),
    )
    assert stale["outcome"] == "stale"

    detail = get_plan(client, plan["id"])
    assert detail["status"] == "holding"
    assert [event["type"] for event in detail["events"]] == ["entry_confirm"]
