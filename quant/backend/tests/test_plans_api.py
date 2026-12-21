# -*- coding: utf-8 -*-
"""交易计划接口（04 号票）：模板、预览、创建、列表/详情、手动生命周期与到期失效。"""
from __future__ import annotations

from datetime import date

import pytest
from fastapi.testclient import TestClient

from app.factory import create_app
from app.services import plans as plans_service
from app.storage import meta_db
from app.storage.stock_names import StockNameCache
from factories import market_rows, write_market

URL = "/api/v1/plans"
TODAY = date(2026, 1, 5)
NAMES = {"sh.600519": "贵州茅台", "sz.000001": "平安银行", "bj.830799": "艾融软件"}


class FakeProvider:
    def fetch_names(self) -> dict[str, str]:
        return dict(NAMES)


@pytest.fixture
def clock(monkeypatch):
    state = {"today": TODAY}
    monkeypatch.setattr(plans_service, "_today", lambda settings: state["today"])
    return state


@pytest.fixture
def client(local_settings, clock) -> TestClient:
    cache = StockNameCache(local_settings.meta_dir, FakeProvider())
    cache.refresh()
    return TestClient(create_app(local_settings, stock_names=cache))


def create(
    client: TestClient,
    *,
    code: str = "600519",
    template: str = "trend_breakout",
    params: dict | None = None,
) -> dict:
    body: dict = {"code": code, "template": template}
    if params is not None:
        body["params"] = params
    response = client.post(URL, json=body)
    assert response.status_code == 201, response.text
    return response.json()["data"]


def get_plan(client: TestClient, plan_id: int) -> dict:
    response = client.get(f"{URL}/{plan_id}")
    assert response.status_code == 200, response.text
    return response.json()["data"]


def seed_trading_days(settings, count: int = 15, start: str = "2026-01-05") -> None:
    rows = market_rows("sh.600519", [10.0] * count, start=start)
    write_market(settings, rows)


# --- 模板元数据与预览 -------------------------------------------------------


def test_templates_expose_three_swing_templates_with_defaults(client):
    data = client.get(f"{URL}/templates").json()["data"]

    items = {item["id"]: item for item in data["items"]}
    assert list(items) == ["trend_breakout", "ma_pullback", "oversold_rebound", "grid"]
    for item in items.values():
        assert item["description"]
        assert item["calibration"] == {
            "status": "uncalibrated",
            "calibratedOn": None,
            "reason": None,
        }
        assert item["defaults"] == {
            spec["name"]: spec["default"] for spec in item["params"]
        }
        for spec in item["params"]:
            assert {
                "name",
                "label",
                "type",
                "default",
                "help",
                "unit",
                "min",
                "max",
                "step",
                "options",
                "optionLabels",
            } <= set(spec)

    for item in items.values():
        if item["id"] == "grid":
            continue
        assert item["type"] == "swing"
        assert item["typeLabel"] == "波段"

    grid = items["grid"]
    assert grid["type"] == "grid"
    assert grid["typeLabel"] == "网格"
    assert grid["defaults"] == {
        "rangeWindow": 60,
        "atrMultiplier": 1.0,
        "breakoutVariant": "stop_add",
        "breakoutDropPct": 5.0,
    }

    trend = items["trend_breakout"]["defaults"]
    assert trend["breakoutWindow"] == 60
    assert trend["minVolumeRatio"] == 1.0
    assert trend["volumeWindow"] == 5
    assert trend["trendMaWindow"] == 60

    pullback = items["ma_pullback"]["defaults"]
    assert pullback["pullbackMaWindow"] == 20
    assert pullback["trendMaWindow"] == 60

    oversold = items["oversold_rebound"]["defaults"]
    assert oversold["oversoldWindow"] == 20
    assert oversold["oversoldThreshold"] == 15.0
    assert oversold["atrStopMult"] == 2.0
    oversold_names = {spec["name"] for spec in items["oversold_rebound"]["params"]}
    assert "trendMaWindow" not in oversold_names
    assert "maSlopeLookback" not in oversold_names

    for defaults in (trend, pullback, oversold):
        assert defaults["maxDeviationPct"] == 10.0
        assert defaults["deviationMaWindow"] == 20
        assert defaults["timeStopDays"] == 10
        assert defaults["trailingType"] == "ma_break"
        assert defaults["trailingMaWindow"] == 20
        assert defaults["chandelierAtrMult"] == 2.5
        assert defaults["trailingDrawdownPct"] == 8.0

    trail_spec = next(
        spec
        for spec in items["trend_breakout"]["params"]
        if spec["name"] == "trailingType"
    )
    assert trail_spec["options"] == ["ma_break", "chandelier", "drawdown"]
    assert trail_spec["optionLabels"] == {
        "ma_break": "跌破均线",
        "chandelier": "吊灯止损",
        "drawdown": "最高收盘回撤",
    }

    # 接口返回的是拷贝：改返回值不影响后续请求
    items["trend_breakout"]["defaults"]["breakoutWindow"] = 1
    fresh = {
        item["id"]: item
        for item in client.get(f"{URL}/templates").json()["data"]["items"]
    }
    assert fresh["trend_breakout"]["defaults"]["breakoutWindow"] == 60


def test_preview_resolves_defaults_and_overrides_without_creating(client):
    response = client.post(
        f"{URL}/preview",
        json={
            "code": "600519",
            "template": "trend_breakout",
            "params": {"minVolumeRatio": 1.5, "timeStopDays": 5},
        },
    )

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["code"] == "sh.600519"
    assert data["template"] == "trend_breakout"
    assert data["templateLabel"] == "趋势突破"
    assert data["templateType"] == "swing"
    assert data["params"]["minVolumeRatio"] == 1.5
    assert data["params"]["timeStopDays"] == 5
    assert data["params"]["breakoutWindow"] == 60
    assert data["calibration"]["status"] == "uncalibrated"
    assert client.get(URL).json()["data"]["total"] == 0


@pytest.mark.parametrize(
    ("body", "status", "fragment"),
    [
        ({"code": "600519", "template": "nope"}, 400, "模板"),
        ({"code": "ABC123", "template": "trend_breakout"}, 400, "代码"),
        ({"code": "", "template": "trend_breakout"}, 400, "代码"),
        ({"code": "sh.000001", "template": "trend_breakout"}, 400, "指数"),
        (
            {"code": "600519", "template": "trend_breakout", "params": []},
            400,
            "params",
        ),
        (
            {"code": "600519", "template": "trend_breakout", "params": {"foo": 1}},
            400,
            "未知参数",
        ),
        (
            {
                "code": "600519",
                "template": "trend_breakout",
                "params": {"breakoutWindow": "60"},
            },
            400,
            "整数",
        ),
        (
            {
                "code": "600519",
                "template": "trend_breakout",
                "params": {"breakoutWindow": 5},
            },
            400,
            "不得小于",
        ),
        (
            {
                "code": "600519",
                "template": "trend_breakout",
                "params": {"minVolumeRatio": "1.0"},
            },
            400,
            "数字",
        ),
        (
            {
                "code": "600519",
                "template": "trend_breakout",
                "params": {"trailingType": "nope"},
            },
            400,
            "之一",
        ),
        (
            {
                "code": "600519",
                "template": "trend_breakout",
                "params": {"trailingMaWindow": 30},
            },
            400,
            "之一",
        ),
        (
            {
                "code": "600519",
                "template": "oversold_rebound",
                "params": {"timeStopDays": True},
            },
            400,
            "整数",
        ),
    ],
)
def test_preview_rejects_invalid_input(client, body, status, fragment):
    response = client.post(f"{URL}/preview", json=body)

    assert response.status_code == status, response.text
    error = response.json()
    assert set(error) == {"code", "message"}
    assert error["code"] == status
    assert fragment in error["message"]


# --- 创建 -------------------------------------------------------------------


def test_create_plan_returns_pending_plan_with_defaults(client):
    plan = create(client)

    assert plan["id"] == 1
    assert plan["code"] == "sh.600519"
    assert plan["name"] == "贵州茅台"
    assert plan["template"] == "trend_breakout"
    assert plan["templateLabel"] == "趋势突破"
    assert plan["templateType"] == "swing"
    assert plan["status"] == "pending"
    assert plan["statusLabel"] == "待入场"
    assert plan["statusReason"] is None
    assert plan["createdDate"] == "2026-01-05"
    assert plan["entryDate"] is None
    assert plan["entrySource"] is None
    assert plan["entryEdgeState"] == "armed"
    assert plan["wasHeld"] is None
    assert plan["planCapital"] is None
    assert plan["grid"] is None
    assert plan["endedAt"] is None
    assert plan["createdAt"] and plan["updatedAt"]
    assert plan["events"] == []
    # 从未同步持仓：提示手动确认入场，并明示尚未同步持仓
    assert plan["hints"] == ["请确认是否已入场", "尚未同步持仓"]
    assert plan["holdings"] == {
        "synced": False,
        "generatedAt": None,
        "storedAt": None,
        "asOf": None,
        "stale": False,
        "inSnapshot": False,
        "shares": None,
        "avgCost": None,
        "cycleCost": None,
        "cycleStartDate": None,
        "accounts": [],
    }
    assert plan["params"]["breakoutWindow"] == 60
    assert plan["params"]["minVolumeRatio"] == 1.0
    assert plan["params"]["trendMaWindow"] == 60
    assert plan["params"]["timeStopDays"] == 10


def test_create_plan_accepts_custom_params(client):
    plan = create(
        client,
        template="oversold_rebound",
        params={"oversoldThreshold": 20, "timeStopDays": 8, "trailingType": "drawdown"},
    )

    assert plan["template"] == "oversold_rebound"
    assert plan["templateLabel"] == "超跌反弹"
    assert plan["params"]["oversoldThreshold"] == 20.0
    assert plan["params"]["timeStopDays"] == 8
    assert plan["params"]["trailingType"] == "drawdown"
    assert plan["params"]["atrStopMult"] == 2.0


def test_create_plan_normalizes_bare_codes(client):
    assert create(client, code="000001")["code"] == "sz.000001"
    assert create(client, code="830799")["code"] == "bj.830799"
    assert create(client, code="sh.600519")["code"] == "sh.600519"


def test_create_rejects_bad_input_and_unknown_template(client):
    for body in (
        {"code": "ABC123", "template": "trend_breakout"},
        {"code": "600519", "template": "nope"},
        {"code": "600519", "template": "ma_pullback", "params": {"foo": 1}},
    ):
        response = client.post(URL, json=body)
        assert response.status_code == 400, response.text
    assert client.get(URL).json()["data"]["total"] == 0


def test_only_one_active_plan_per_code(client):
    first = create(client)

    duplicate = client.post(
        URL, json={"code": "sh.600519", "template": "ma_pullback"}
    )

    assert duplicate.status_code == 409
    assert duplicate.json()["code"] == 409
    assert "未结束" in duplicate.json()["message"]
    listing = client.get(URL).json()["data"]
    assert listing["total"] == 1
    assert listing["items"][0]["id"] == first["id"]

    # 另一只股票不受影响
    other = create(client, code="000001")
    assert other["id"] != first["id"]


def test_create_does_not_touch_rules_or_watchlist(client, local_settings):
    create(client)

    conn = meta_db.connect(local_settings.meta_dir, local_settings.timezone)
    try:
        assert conn.execute("SELECT COUNT(*) AS c FROM alert_rule").fetchone()["c"] == 0
        assert (
            conn.execute("SELECT COUNT(*) AS c FROM rule_state_event").fetchone()["c"]
            == 0
        )
        assert conn.execute("SELECT COUNT(*) AS c FROM watchlist").fetchone()["c"] == 0
        row = conn.execute(
            "SELECT code, template, status, entry_edge_state, was_held FROM trade_plan"
        ).fetchone()
        assert row["code"] == "sh.600519"
        assert row["template"] == "trend_breakout"
        assert row["status"] == "pending"
        assert row["entry_edge_state"] == "armed"
        assert row["was_held"] is None
    finally:
        conn.close()


# --- 列表与详情 -------------------------------------------------------------


def test_list_plans_filters_status_and_paginates(client):
    first = create(client, code="600519")
    second = create(client, code="000001", template="ma_pullback")
    third = create(client, code="830799", template="oversold_rebound")

    listing = client.get(URL).json()["data"]
    assert listing["total"] == 3
    assert listing["page"] == 1
    assert listing["pageSize"] == 20
    assert [item["id"] for item in listing["items"]] == [
        third["id"],
        second["id"],
        first["id"],
    ]
    assert listing["items"][0]["name"] == "艾融软件"

    # 不同状态各一张
    client.post(
        f"{URL}/{first['id']}/entry/confirm", json={"entryDate": "2026-01-05"}
    )
    client.post(f"{URL}/{second['id']}/cancel")
    assert client.get(URL, params={"status": "pending"}).json()["data"]["items"] == [
        next(
            item
            for item in client.get(URL).json()["data"]["items"]
            if item["id"] == third["id"]
        )
    ]
    assert [
        item["id"]
        for item in client.get(URL, params={"status": "holding"}).json()["data"][
            "items"
        ]
    ] == [first["id"]]
    assert [
        item["id"]
        for item in client.get(URL, params={"status": "invalidated"}).json()["data"][
            "items"
        ]
    ] == [second["id"]]
    assert client.get(URL, params={"status": "exited"}).json()["data"]["total"] == 0

    page1 = client.get(URL, params={"page": 1, "pageSize": 2}).json()["data"]
    page2 = client.get(URL, params={"page": 2, "pageSize": 2}).json()["data"]
    assert page1["total"] == 3
    assert len(page1["items"]) == 2
    assert len(page2["items"]) == 1
    assert page1["pageSize"] == 2


@pytest.mark.parametrize(
    "params",
    [
        {"status": "weird"},
        {"page": 0},
        {"pageSize": 0},
        {"pageSize": 101},
    ],
)
def test_list_plans_rejects_bad_query(client, params):
    response = client.get(URL, params=params)
    assert response.status_code == 400
    assert response.json()["code"] == 400


def test_detail_returns_events_and_holdings_without_snapshot(client):
    plan = create(client)

    detail = get_plan(client, plan["id"])

    assert detail["id"] == plan["id"]
    assert detail["events"] == []
    assert detail["hints"] == ["请确认是否已入场", "尚未同步持仓"]
    assert detail["holdings"]["synced"] is False
    assert detail["params"] == plan["params"]

    missing = client.get(f"{URL}/99999")
    assert missing.status_code == 404
    assert missing.json()["code"] == 404


# --- 手动生命周期 -----------------------------------------------------------


def test_manual_entry_exit_flow_and_terminal_guard(client):
    plan = create(client)
    plan_id = plan["id"]

    entered = client.post(
        f"{URL}/{plan_id}/entry/confirm", json={"entryDate": "2026-01-05"}
    )
    assert entered.status_code == 200, entered.text
    data = entered.json()["data"]
    assert data["status"] == "holding"
    assert data["statusLabel"] == "持有中"
    assert data["statusReason"] == "manual"
    assert data["entryDate"] == "2026-01-05"
    assert data["entrySource"] == "manual"
    assert data["endedAt"] is None
    assert [event["type"] for event in data["events"]] == ["entry_confirm"]
    event = data["events"][0]
    assert event["tradeDate"] == "2026-01-05"
    assert event["label"] == "入场确认"
    assert event["payload"] == {"entryDate": "2026-01-05", "source": "manual"}
    assert event["pushedAt"] is None
    assert event["pushChannel"] is None

    exited = client.post(f"{URL}/{plan_id}/exit/confirm")
    assert exited.status_code == 200, exited.text
    data = exited.json()["data"]
    assert data["status"] == "exited"
    assert data["statusLabel"] == "已离场"
    assert data["statusReason"] == "manual"
    assert data["endedAt"] is not None
    assert [event["type"] for event in data["events"]] == [
        "entry_confirm",
        "exit_confirm",
    ]
    assert data["events"][1]["tradeDate"] == "2026-01-05"
    assert data["events"][1]["label"] == "离场确认"

    # 终态不可回退：任何动作都返回 409，状态与事件不变
    assert (
        client.post(
            f"{URL}/{plan_id}/entry/confirm", json={"entryDate": "2026-01-05"}
        ).status_code
        == 409
    )
    assert client.post(f"{URL}/{plan_id}/exit/confirm").status_code == 409
    assert client.post(f"{URL}/{plan_id}/cancel").status_code == 409
    final = get_plan(client, plan_id)
    assert final["status"] == "exited"
    assert len(final["events"]) == 2


def test_cancel_pending_plan_records_event_and_allows_new_plan(client):
    plan = create(client)
    plan_id = plan["id"]

    cancelled = client.post(f"{URL}/{plan_id}/cancel")
    assert cancelled.status_code == 200, cancelled.text
    data = cancelled.json()["data"]
    assert data["status"] == "invalidated"
    assert data["statusLabel"] == "已失效"
    assert data["statusReason"] == "cancelled"
    assert data["endedAt"] is not None
    assert [event["type"] for event in data["events"]] == ["cancelled"]
    assert data["events"][0]["tradeDate"] == "2026-01-05"
    assert data["events"][0]["payload"] == {"reason": "cancelled"}

    assert client.post(f"{URL}/{plan_id}/cancel").status_code == 409
    assert (
        client.post(
            f"{URL}/{plan_id}/entry/confirm", json={"entryDate": "2026-01-05"}
        ).status_code
        == 409
    )
    assert client.post(f"{URL}/{plan_id}/exit/confirm").status_code == 409

    # 终态释放了「同一只票一张未结束计划」的名额，可以新建第二张
    replacement = create(client)
    assert replacement["id"] != plan_id
    assert replacement["status"] == "pending"


def test_invalid_transitions_return_conflict(client):
    plan = create(client)
    plan_id = plan["id"]

    # 待入场不能确认离场
    assert client.post(f"{URL}/{plan_id}/exit/confirm").status_code == 409

    client.post(f"{URL}/{plan_id}/entry/confirm", json={"entryDate": "2026-01-05"})
    # 持有中不能再确认入场、不能取消
    assert (
        client.post(
            f"{URL}/{plan_id}/entry/confirm", json={"entryDate": "2026-01-06"}
        ).status_code
        == 409
    )
    assert client.post(f"{URL}/{plan_id}/cancel").status_code == 409
    assert get_plan(client, plan_id)["status"] == "holding"


@pytest.mark.parametrize("entry_date", ["2026/01/05", "2026-02-30", "", "not-a-date"])
def test_entry_confirm_rejects_invalid_date(client, entry_date):
    plan = create(client)

    response = client.post(
        f"{URL}/{plan['id']}/entry/confirm", json={"entryDate": entry_date}
    )

    assert response.status_code == 400, response.text
    error = response.json()
    assert error["code"] == 400
    assert get_plan(client, plan["id"])["status"] == "pending"


def test_entry_confirm_requires_entry_date(client):
    plan = create(client)

    response = client.post(f"{URL}/{plan['id']}/entry/confirm", json={})

    assert response.status_code == 422
    assert response.json()["code"] == 422


def test_actions_on_missing_plan_return_404(client):
    assert client.post(f"{URL}/999/entry/confirm", json={"entryDate": "2026-01-05"}).status_code == 404
    assert client.post(f"{URL}/999/exit/confirm").status_code == 404
    assert client.post(f"{URL}/999/cancel").status_code == 404


# --- 待入场 10 个交易日到期 ------------------------------------------------


def test_pending_plan_expires_after_ten_trading_days(client, local_settings, clock):
    seed_trading_days(local_settings, count=15)
    plan = create(client)
    plan_id = plan["id"]

    # 第 10 个交易日（2026-01-16）仍在有效期内
    clock["today"] = date(2026, 1, 16)
    assert get_plan(client, plan_id)["status"] == "pending"

    # 第 11 个交易日（2026-01-19）自动转已失效，事件记在到期日
    clock["today"] = date(2026, 1, 19)
    detail = get_plan(client, plan_id)
    assert detail["status"] == "invalidated"
    assert detail["statusLabel"] == "已失效"
    assert detail["statusReason"] == "expired"
    assert detail["endedAt"] is not None
    assert [(event["type"], event["tradeDate"]) for event in detail["events"]] == [
        ("expired", "2026-01-16")
    ]
    assert detail["events"][0]["payload"] == {
        "reason": "expired",
        "createdDate": "2026-01-05",
        "expiryDate": "2026-01-16",
    }

    # 重复读取不重复写事件；列表按失效状态可筛到
    again = get_plan(client, plan_id)
    assert len(again["events"]) == 1
    invalidated = client.get(URL, params={"status": "invalidated"}).json()["data"]
    assert [item["id"] for item in invalidated["items"]] == [plan_id]
    assert client.get(URL, params={"status": "pending"}).json()["data"]["total"] == 0


def test_list_read_also_triggers_expiry(client, local_settings, clock):
    seed_trading_days(local_settings, count=15)
    plan = create(client)
    clock["today"] = date(2026, 1, 19)

    listing = client.get(URL).json()["data"]

    assert listing["items"][0]["status"] == "invalidated"
    assert listing["items"][0]["statusReason"] == "expired"
    assert [e["type"] for e in get_plan(client, plan["id"])["events"]] == ["expired"]
    assert get_plan(client, plan["id"])["events"][0]["tradeDate"] == "2026-01-16"


def test_holding_plan_never_expires(client, local_settings, clock):
    seed_trading_days(local_settings, count=15)
    plan = create(client)
    client.post(
        f"{URL}/{plan['id']}/entry/confirm", json={"entryDate": "2026-01-05"}
    )

    clock["today"] = date(2026, 2, 10)
    detail = get_plan(client, plan["id"])

    assert detail["status"] == "holding"
    assert [event["type"] for event in detail["events"]] == ["entry_confirm"]


def test_confirm_entry_after_expiry_returns_409_and_keeps_expired_state(
    client, local_settings, clock
):
    seed_trading_days(local_settings, count=15)
    plan = create(client)
    clock["today"] = date(2026, 1, 19)

    response = client.post(
        f"{URL}/{plan['id']}/entry/confirm", json={"entryDate": "2026-01-19"}
    )

    assert response.status_code == 409
    detail = get_plan(client, plan["id"])
    assert detail["status"] == "invalidated"
    assert detail["statusReason"] == "expired"
    assert [event["type"] for event in detail["events"]] == ["expired"]


def test_new_plan_for_same_code_allowed_after_expiry(client, local_settings, clock):
    seed_trading_days(local_settings, count=15)
    old = create(client)
    clock["today"] = date(2026, 1, 19)

    new = create(client)

    assert new["id"] != old["id"]
    assert new["status"] == "pending"
    assert get_plan(client, old["id"])["statusReason"] == "expired"


def test_weekend_created_plan_counts_from_next_trading_day(
    client, local_settings, clock
):
    seed_trading_days(local_settings, count=15)
    clock["today"] = date(2026, 1, 10)  # 周六，非交易日
    plan = create(client)
    assert plan["createdDate"] == "2026-01-10"

    # 1/12 起算第 10 个交易日是 1/23
    clock["today"] = date(2026, 1, 23)
    assert get_plan(client, plan["id"])["status"] == "pending"

    clock["today"] = date(2026, 1, 26)
    detail = get_plan(client, plan["id"])
    assert detail["status"] == "invalidated"
    assert detail["events"][0]["tradeDate"] == "2026-01-23"


def test_expiry_needs_ten_trading_days_in_market_data(client, clock):
    # 行情库为空：无法按交易日计数，计划保持待入场（不能误判过期）
    plan = create(client)
    clock["today"] = date(2026, 3, 1)

    assert get_plan(client, plan["id"])["status"] == "pending"
