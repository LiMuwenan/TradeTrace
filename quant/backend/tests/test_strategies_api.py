# -*- coding: utf-8 -*-
"""策略与策略版本只读接口（接缝 3，04 号票）：TestClient + 临时目录 meta.db。

覆盖：启动种子可见、`GET /strategies`、`GET /strategy-versions/{id}` 正常与 404、
不开放任何写策略配置的接口（404/405）。
"""
from __future__ import annotations

import sqlite3

import pytest
from fastapi.testclient import TestClient

from app.factory import create_app
from app.storage.meta_db import connect, now_iso
from app.storage.stock_names import StockNameCache

BUILTIN_NAME = "内置基准：反转动量价值"


class FakeProvider:
    def fetch_names(self) -> dict[str, str]:
        return {}


def make_client(settings) -> TestClient:
    cache = StockNameCache(settings.meta_dir, FakeProvider())
    cache.refresh()
    return TestClient(create_app(settings, stock_names=cache))


def test_list_strategies_returns_seeded_builtin_version(local_settings):
    client = make_client(local_settings)

    response = client.get("/api/v1/strategies")

    assert response.status_code == 200
    body = response.json()
    assert body["code"] == 0
    assert body["message"] == "ok"
    items = body["data"]["items"]
    assert len(items) == 1
    item = items[0]
    assert set(item) == {"id", "name", "builtin", "status", "latestVersionId", "versions"}
    assert item["name"] == BUILTIN_NAME
    assert item["builtin"] is True
    assert item["status"] == "draft"
    assert isinstance(item["id"], int)
    assert len(item["versions"]) == 1
    version = item["versions"][0]
    assert set(version) == {"id", "versionNo", "createdAt"}
    assert version["versionNo"] == 1
    assert item["latestVersionId"] == version["id"]


def test_strategy_version_detail_returns_parsed_config_object(local_settings):
    client = make_client(local_settings)
    listed = client.get("/api/v1/strategies").json()["data"]["items"][0]
    version_id = listed["latestVersionId"]

    response = client.get(f"/api/v1/strategy-versions/{version_id}")

    assert response.status_code == 200
    body = response.json()
    assert body["code"] == 0
    data = body["data"]
    assert set(data) == {"id", "strategyId", "versionNo", "name", "config", "createdAt"}
    assert data["id"] == version_id
    assert data["strategyId"] == listed["id"]
    assert data["versionNo"] == 1
    assert data["name"] == BUILTIN_NAME
    assert isinstance(data["config"], dict)  # 解析后的对象，不是 JSON 字符串
    assert data["config"]["schemaVersion"] == 1
    assert [factor["id"] for factor in data["config"]["factors"]] == [
        "reversal_20",
        "momentum_60",
        "ep",
    ]
    assert data["config"]["rebalance"] == {"freq": "everyNDays", "n": 20}
    assert data["config"]["portfolio"] == {
        "topN": 20,
        "weightMethod": "equal",
        "maxWeight": None,
    }
    assert data["createdAt"] == listed["versions"][0]["createdAt"]


def test_missing_strategy_version_returns_404_with_repo_error_body(local_settings):
    client = make_client(local_settings)

    for version_id in ("99999", "0", "not-a-number"):
        response = client.get(f"/api/v1/strategy-versions/{version_id}")
        assert response.status_code == 404, version_id
        assert response.json() == {"code": 404, "message": "策略版本不存在"}


def test_app_startup_seed_is_idempotent_across_restarts(local_settings):
    first_client = make_client(local_settings)
    first_items = first_client.get("/api/v1/strategies").json()["data"]["items"]
    assert len(first_items) == 1
    assert len(first_items[0]["versions"]) == 1

    second_client = make_client(local_settings)
    second_items = second_client.get("/api/v1/strategies").json()["data"]["items"]
    assert second_items == first_items
    assert len(second_items) == 1
    assert len(second_items[0]["versions"]) == 1

    # 直接核对库内行数：重启两次仍只有 1 个内置策略与 1 个 v1 版本
    conn = connect(local_settings.meta_dir)
    try:
        assert conn.execute("SELECT COUNT(*) FROM strategy WHERE builtin = 1").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM strategy_version").fetchone()[0] == 1
    finally:
        conn.close()


def test_versions_are_listed_descending_and_detail_reads_later_version(local_settings):
    client = make_client(local_settings)
    listed = client.get("/api/v1/strategies").json()["data"]["items"][0]
    strategy_id = listed["id"]
    db_file = local_settings.meta_dir / "meta.db"
    raw = sqlite3.connect(db_file)
    try:
        cursor = raw.execute(
            "INSERT INTO strategy_version (strategy_id, version_no, config_json, note, created_at) VALUES (?, 2, ?, ?, ?)",
            (strategy_id, '{"schemaVersion":1,"name":"v2"}', "第二版", now_iso()),
        )
        v2_id = int(cursor.lastrowid)
        raw.commit()
    finally:
        raw.close()

    items = client.get("/api/v1/strategies").json()["data"]["items"]
    versions = items[0]["versions"]
    assert [version["versionNo"] for version in versions] == [2, 1]
    assert versions[0]["id"] == v2_id
    assert items[0]["latestVersionId"] == v2_id

    detail = client.get(f"/api/v1/strategy-versions/{v2_id}").json()["data"]
    assert detail["versionNo"] == 2
    assert detail["config"] == {"schemaVersion": 1, "name": "v2"}


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("post", "/api/v1/strategies"),
        ("put", "/api/v1/strategies"),
        ("patch", "/api/v1/strategies"),
        ("delete", "/api/v1/strategies"),
        ("post", "/api/v1/strategies/1"),
        ("put", "/api/v1/strategies/1"),
        ("delete", "/api/v1/strategies/1"),
        ("post", "/api/v1/strategy-versions/1"),
        ("put", "/api/v1/strategy-versions/1"),
        ("patch", "/api/v1/strategy-versions/1"),
        ("delete", "/api/v1/strategy-versions/1"),
    ],
)
def test_strategy_config_write_endpoints_are_not_exposed(local_settings, method, path):
    client = make_client(local_settings)

    response = client.request(method.upper(), path, json={"name": "不应写入"})

    assert response.status_code in (404, 405)
    body = response.json()
    assert body["code"] == response.status_code
    assert isinstance(body["message"], str) and body["message"]
