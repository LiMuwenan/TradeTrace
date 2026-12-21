# -*- coding: utf-8 -*-
"""持仓快照接收与读取接口（协议 v1，trade-plan 02）。

覆盖：accepted / duplicate / stale、空持仓清空、校验错误码、代码归一与 skipped、
unmapped 只作提示、跨账户合并公式、新鲜度与从未同步、写入失败回滚。
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.factory import create_app
from app.services import holdings as holdings_service
from app.storage import holdings_store

NOW = datetime(2026, 12, 21, 4, 0, 0, tzinfo=timezone.utc)
URL = "/api/v1/holdings"
SNAPSHOT_URL = "/api/v1/holdings/snapshot"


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
    cycle_start_date: str = "2026-11-03",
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
    snapshot_id: str = "snap-1",
    generated_at: datetime | None = None,
    data_revision: int = 1,
    unmapped: list[dict] | None = None,
) -> dict:
    body = {
        "schemaVersion": 1,
        "snapshotId": snapshot_id,
        "generatedAt": utc_text(generated_at or NOW),
        "dataRevision": data_revision,
        "holdings": list(rows),
    }
    if unmapped is not None:
        body["unmapped"] = unmapped
    return body


@pytest.fixture
def clock(monkeypatch):
    state = {"now": NOW}
    monkeypatch.setattr(holdings_service, "_utcnow", lambda: state["now"])
    return state


@pytest.fixture
def client(local_settings, clock) -> TestClient:
    return TestClient(create_app(local_settings))


def post(client: TestClient, body: dict):
    return client.post(SNAPSHOT_URL, json=body)


def get_data(client: TestClient) -> dict:
    response = client.get(URL)
    assert response.status_code == 200, response.text
    return response.json()["data"]


def test_accept_snapshot_and_read_merged_holdings(client, clock):
    clock["now"] = NOW + timedelta(seconds=1)
    body = payload(
        holding(),
        holding(
            account_id="acc-2",
            account_name="万联证券",
            code="000001",
            name="平安银行",
            shares=200,
            avg_cost=10.5,
            cycle_cost=-2100.0,
            cycle_start_date="2026-10-01",
        ),
    )

    response = post(client, body)

    assert response.status_code == 200, response.text
    assert response.json() == {
        "code": 0,
        "message": "ok",
        "data": {
            "schemaVersion": 1,
            "outcome": "accepted",
            "snapshotId": "snap-1",
            "generatedAt": utc_text(NOW),
            "storedAt": utc_text(NOW + timedelta(seconds=1)),
            "rowCount": 2,
            "codeCount": 2,
            "accountCount": 2,
            "skipped": [],
        },
    }

    data = get_data(client)
    assert data["synced"] is True
    assert data["stale"] is False
    assert data["generatedAt"] == utc_text(NOW)
    assert data["storedAt"] == utc_text(NOW + timedelta(seconds=1))
    assert data["unmapped"] == []
    assert [item["code"] for item in data["items"]] == ["sh.600519", "sz.000001"]
    first = data["items"][0]
    assert first["name"] == "贵州茅台"
    assert first["shares"] == 100
    assert first["avgCost"] == 1520.3456
    assert first["cycleCost"] == -152034.56
    assert first["cycleStartDate"] == "2026-11-03"
    assert first["accounts"] == [
        {
            "accountId": "acc-1",
            "accountName": "浙商证券",
            "name": "贵州茅台",
            "shares": 100,
            "avgCost": 1520.3456,
            "cycleCost": -152034.56,
            "cycleStartDate": "2026-11-03",
        }
    ]


def test_duplicate_snapshot_id_is_idempotent_and_does_not_rewrite(client, clock):
    assert post(client, payload(holding(), snapshot_id="snap-1")).json()["data"][
        "outcome"
    ] == "accepted"

    clock["now"] = NOW + timedelta(minutes=5)
    duplicate = post(
        client,
        payload(
            holding(shares=999),
            snapshot_id="snap-1",
            generated_at=NOW + timedelta(minutes=1),
        ),
    )

    assert duplicate.status_code == 200
    data = duplicate.json()["data"]
    assert data["outcome"] == "duplicate"
    assert data["snapshotId"] == "snap-1"
    assert data["generatedAt"] == utc_text(NOW)
    assert data["storedAt"] == utc_text(NOW)
    assert data["rowCount"] == 1
    assert data["skipped"] == []
    assert get_data(client)["items"][0]["shares"] == 100


def test_older_or_equal_generated_at_is_stale_and_returns_current_snapshot(
    client, clock
):
    post(
        client,
        payload(
            holding(account_id="acc-1", code="600519"),
            holding(account_id="acc-2", code="000001", name="平安银行"),
            snapshot_id="snap-2",
            generated_at=NOW,
        ),
    )
    clock["now"] = NOW + timedelta(minutes=10)

    older = post(
        client,
        payload(
            holding(shares=999),
            snapshot_id="snap-1",
            generated_at=NOW - timedelta(seconds=1),
        ),
    )
    equal = post(
        client,
        payload(
            holding(shares=888),
            snapshot_id="snap-3",
            generated_at=NOW,
        ),
    )

    for response, body_snapshot_id in ((older, "snap-1"), (equal, "snap-3")):
        assert response.status_code == 200
        data = response.json()["data"]
        assert data["outcome"] == "stale"
        # stale 返回的是当前生效快照的信息，不是被忽略的那份
        assert data["snapshotId"] == "snap-2"
        assert data["generatedAt"] == utc_text(NOW)
        assert data["storedAt"] == utc_text(NOW)
        assert data["rowCount"] == 2
        assert data["codeCount"] == 2
        assert data["accountCount"] == 2

    current = get_data(client)
    assert [item["code"] for item in current["items"]] == [
        "sh.600519",
        "sz.000001",
    ]
    assert current["items"][0]["shares"] == 100


def test_newer_snapshot_replaces_current_whole(client, clock):
    post(
        client,
        payload(
            holding(account_id="acc-1", code="600519"),
            holding(account_id="acc-2", code="000001", name="平安银行"),
            snapshot_id="snap-1",
            generated_at=NOW,
        ),
    )

    response = post(
        client,
        payload(
            holding(account_id="acc-1", code="000001", name="平安银行"),
            snapshot_id="snap-2",
            generated_at=NOW + timedelta(minutes=1),
        ),
    )

    data = response.json()["data"]
    assert data["outcome"] == "accepted"
    assert data["snapshotId"] == "snap-2"
    assert data["rowCount"] == 1
    assert data["codeCount"] == 1
    assert data["accountCount"] == 1
    assert [item["code"] for item in get_data(client)["items"]] == ["sz.000001"]


def test_empty_holdings_is_valid_and_clears_snapshot(client, clock):
    post(client, payload(holding(), snapshot_id="snap-1", generated_at=NOW))

    response = post(
        client,
        payload(
            snapshot_id="snap-2",
            generated_at=NOW + timedelta(minutes=1),
        ),
    )

    data = response.json()["data"]
    assert data["outcome"] == "accepted"
    assert data["rowCount"] == 0
    assert data["codeCount"] == 0
    assert data["accountCount"] == 0
    current = get_data(client)
    assert current["synced"] is True
    assert current["generatedAt"] == utc_text(NOW + timedelta(minutes=1))
    assert current["items"] == []


@pytest.mark.parametrize(
    ("mutate", "status", "fragment"),
    [
        (lambda body: body.pop("snapshotId"), 400, "snapshotId"),
        (lambda body: body.update(snapshotId=123), 400, "snapshotId"),
        (lambda body: body.pop("generatedAt"), 400, "generatedAt"),
        (lambda body: body.update(generatedAt="2026-12-20 10:30:05"), 422, "generatedAt"),
        (lambda body: body.pop("dataRevision"), 400, "dataRevision"),
        (lambda body: body.update(dataRevision="1"), 400, "dataRevision"),
        (lambda body: body.update(dataRevision=-1), 422, "dataRevision"),
        (lambda body: body.pop("holdings"), 400, "holdings"),
        (lambda body: body.update(holdings="no"), 400, "holdings"),
        (lambda body: body.update(holdings=["no"]), 400, "holdings[0]"),
        (lambda body: body.update(schemaVersion="1"), 400, "schemaVersion"),
        (lambda body: body.update(schemaVersion=2), 422, "schemaVersion"),
        (lambda body: body.update(unmapped="no"), 400, "unmapped"),
        (lambda body: body.update(unmapped=[{"accountName": "A"}]), 400, "unmapped[0]"),
        (lambda body: body["holdings"][0].pop("accountId"), 400, "accountId"),
        (lambda body: body["holdings"][0].pop("accountName"), 400, "accountName"),
        (lambda body: body["holdings"][0].pop("code"), 400, "code"),
        (lambda body: body["holdings"][0].update(code=600519), 422, "code"),
        (lambda body: body["holdings"][0].pop("name"), 400, "name"),
        (lambda body: body["holdings"][0].update(name="  "), 400, "name"),
        (lambda body: body["holdings"][0].pop("shares"), 400, "shares"),
        (lambda body: body["holdings"][0].update(shares="100"), 400, "shares"),
        (lambda body: body["holdings"][0].update(shares=0), 422, "shares"),
        (lambda body: body["holdings"][0].update(shares=-5), 422, "shares"),
        (lambda body: body["holdings"][0].pop("avgCost"), 400, "avgCost"),
        (lambda body: body["holdings"][0].update(avgCost="1.0"), 400, "avgCost"),
        (lambda body: body["holdings"][0].update(avgCost=-0.01), 422, "avgCost"),
        (lambda body: body["holdings"][0].pop("cycleCost"), 400, "cycleCost"),
        (lambda body: body["holdings"][0].update(cycleCost="1.0"), 400, "cycleCost"),
        (lambda body: body["holdings"][0].pop("cycleStartDate"), 400, "cycleStartDate"),
        (
            lambda body: body["holdings"][0].update(cycleStartDate="2026-02-30"),
            422,
            "cycleStartDate",
        ),
        (
            lambda body: body["holdings"][0].update(cycleStartDate="2026/11/03"),
            422,
            "cycleStartDate",
        ),
    ],
)
def test_bad_request_and_validation_errors_leave_previous_snapshot_untouched(
    client, clock, mutate, status, fragment
):
    assert post(client, payload(holding(), snapshot_id="snap-1")).json()["data"][
        "outcome"
    ] == "accepted"

    bad = payload(
        holding(),
        snapshot_id="snap-2",
        generated_at=NOW + timedelta(minutes=1),
    )
    mutate(bad)
    response = post(client, bad)

    assert response.status_code == status, response.text
    error = response.json()
    assert set(error) == {"code", "message"}
    assert error["code"] == status
    assert fragment in error["message"]
    for leaked in ("meta.db", "Traceback", "C:\\", "F:\\"):
        assert leaked not in error["message"]

    current = get_data(client)
    assert current["synced"] is True
    assert current["generatedAt"] == utc_text(NOW)
    assert current["items"][0]["shares"] == 100
    assert current["items"][0]["cycleStartDate"] == "2026-11-03"


def test_invalid_json_returns_400_envelope(client):
    response = client.post(
        SNAPSHOT_URL,
        content=b"{not json",
        headers={"Content-Type": "application/json"},
    )

    assert response.status_code == 400
    assert response.json() == {"code": 400, "message": "请求体不是合法的 JSON"}


def test_non_finite_json_number_is_rejected(client):
    raw = json.dumps(payload(holding())).replace("1520.3456", "NaN")
    response = client.post(
        SNAPSHOT_URL, content=raw, headers={"Content-Type": "application/json"}
    )

    assert response.status_code == 400
    assert response.json()["code"] == 400


def test_payload_over_1mb_returns_413(client):
    response = client.post(SNAPSHOT_URL, json={"pad": "x" * (1024 * 1024)})

    assert response.status_code == 413
    assert response.json()["code"] == 413


def test_duplicate_account_code_pair_rejects_whole_batch(client, clock):
    post(client, payload(holding(), snapshot_id="snap-1", generated_at=NOW))

    for rows in (
        (
            holding(account_id="acc-1", code="600519"),
            holding(account_id="acc-1", code="600519", shares=200),
        ),
        (
            # 不同写法归一到同一代码，同样算重复
            holding(account_id="acc-1", code="600519"),
            holding(account_id="acc-1", code="sh.600519", shares=200),
        ),
    ):
        response = post(
            client,
            payload(
                *rows,
                snapshot_id="snap-2",
                generated_at=NOW + timedelta(minutes=1),
            ),
        )
        assert response.status_code == 422, response.text
        assert "重复" in response.json()["message"]
        current = get_data(client)
        assert current["generatedAt"] == utc_text(NOW)
        assert current["items"][0]["shares"] == 100


def test_invalid_code_rows_are_skipped_without_rejecting_batch(client, clock):
    body = payload(
        holding(account_id="acc-1", code="600519"),
        holding(account_id="acc-2", code="ABC123"),
        holding(account_id="acc-3", code="123456"),
        holding(account_id="acc-4", code=""),
    )

    response = post(client, body)

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["outcome"] == "accepted"
    assert data["rowCount"] == 1
    assert data["codeCount"] == 1
    assert data["accountCount"] == 1
    assert data["skipped"] == [
        {"accountId": "acc-2", "code": "ABC123", "reason": "invalidCode"},
        {"accountId": "acc-3", "code": "123456", "reason": "invalidCode"},
        {"accountId": "acc-4", "code": "", "reason": "invalidCode"},
    ]
    assert [item["code"] for item in get_data(client)["items"]] == ["sh.600519"]


def test_unmapped_is_only_a_hint_and_never_a_holding(client, clock):
    unmapped = [
        {"accountName": "万联证券", "name": "某某股份", "reason": "missingCode"}
    ]

    response = post(
        client,
        payload(holding(code="600519"), unmapped=unmapped),
    )

    assert response.status_code == 200
    data = response.json()["data"]
    assert data["outcome"] == "accepted"
    assert data["rowCount"] == 1
    current = get_data(client)
    assert [item["code"] for item in current["items"]] == ["sh.600519"]
    assert current["unmapped"] == unmapped


def test_bare_codes_are_normalized_to_exchange_prefix(client, clock):
    body = payload(
        holding(account_id="a", code="600519"),
        holding(account_id="b", code="000001"),
        holding(account_id="c", code="830799"),
        holding(account_id="d", code="920000"),
    )

    assert post(client, body).json()["data"]["outcome"] == "accepted"

    assert [item["code"] for item in get_data(client)["items"]] == [
        "bj.830799",
        "bj.920000",
        "sh.600519",
        "sz.000001",
    ]


def test_merge_by_code_uses_net_cashflow_formula_across_accounts(client, clock):
    body = payload(
        holding(
            account_id="acc-a",
            account_name="A 证券",
            code="600519",
            name="茅台A",
            shares=100,
            avg_cost=10.0,
            cycle_cost=-1000.0,
            cycle_start_date="2026-11-03",
        ),
        holding(
            account_id="acc-b",
            account_name="B 证券",
            code="600519",
            name="茅台B",
            shares=300,
            avg_cost=4.0,
            cycle_cost=200.0,
            cycle_start_date="2026-11-01",
        ),
    )

    response = post(client, body)

    data = response.json()["data"]
    assert data["rowCount"] == 2
    assert data["codeCount"] == 1
    assert data["accountCount"] == 2
    item = get_data(client)["items"][0]
    assert item["code"] == "sh.600519"
    assert item["shares"] == 400
    assert item["cycleCost"] == -800.0
    # |−800| ÷ 400 = 2.0；若按各账户 avgCost 股数加权平均会得到 5.5
    assert item["avgCost"] == 2.0
    assert item["avgCost"] != pytest.approx(5.5)
    assert item["cycleStartDate"] == "2026-11-01"
    assert item["name"] == "茅台B"  # shares 最大那条
    assert [account["accountId"] for account in item["accounts"]] == [
        "acc-a",
        "acc-b",
    ]
    assert item["accounts"][1] == {
        "accountId": "acc-b",
        "accountName": "B 证券",
        "name": "茅台B",
        "shares": 300,
        "avgCost": 4.0,
        "cycleCost": 200.0,
        "cycleStartDate": "2026-11-01",
    }


def test_never_synced_returns_synced_false_and_no_fake_holdings(client):
    assert get_data(client) == {
        "synced": False,
        "generatedAt": None,
        "storedAt": None,
        "stale": False,
        "items": [],
        "unmapped": [],
    }


def test_freshness_marks_stale_only_after_seven_natural_days(client, clock):
    clock["now"] = NOW
    post(
        client,
        payload(
            holding(),
            snapshot_id="snap-1",
            generated_at=NOW - timedelta(days=8),
        ),
    )

    assert get_data(client)["stale"] is True

    # 恰好 7 天不算「超过 7 个自然日」
    clock["now"] = NOW - timedelta(days=1)
    assert get_data(client)["stale"] is False

    clock["now"] = NOW - timedelta(days=1) + timedelta(seconds=1)
    assert get_data(client)["stale"] is True


def test_write_failure_returns_500_and_keeps_previous_snapshot(
    client, clock, monkeypatch
):
    post(client, payload(holding(), snapshot_id="snap-1", generated_at=NOW))

    def boom(conn, rows):
        raise sqlite3.OperationalError("disk I/O error: C:\\secret\\meta.db")

    monkeypatch.setattr(holdings_store, "_write_rows", boom)
    response = post(
        client,
        payload(
            holding(code="000001", name="平安银行"),
            snapshot_id="snap-2",
            generated_at=NOW + timedelta(minutes=1),
        ),
    )

    assert response.status_code == 500
    error = response.json()
    assert error == {"code": 500, "message": "持仓快照保存失败，请稍后重试"}
    assert "meta.db" not in error["message"]
    restored = get_data(client)
    assert restored["generatedAt"] == utc_text(NOW)
    assert [item["code"] for item in restored["items"]] == ["sh.600519"]
    assert restored["items"][0]["shares"] == 100
