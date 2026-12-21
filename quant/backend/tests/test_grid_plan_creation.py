# -*- coding: utf-8 -*-
"""网格计划建档（08 号票）：上下沿 / 格距 / 格数、适用性、计划资金与格位台账。"""
from __future__ import annotations

import math
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from app.factory import create_app
from app.services import plans as plans_service
from app.storage.stock_names import StockNameCache
from factories import market_rows, write_market

URL = "/api/v1/plans"
TODAY = date(2026, 1, 5)
NAMES = {"sh.600519": "贵州茅台", "sz.000001": "平安银行"}
CORE_KEYS = (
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


def business_days(count: int, end: date = TODAY) -> list[str]:
    day = end
    days: list[str] = []
    while len(days) < count:
        if day.weekday() < 5:
            days.append(day.isoformat())
        day -= timedelta(days=1)
    days.reverse()
    return days


def grid_rows(
    code: str = "sh.600519", count: int = 80, end: date = TODAY
) -> list[dict]:
    """80 个交易日围绕 10 元上下震荡的网格适用行情，最后一天为 end。"""
    days = business_days(count, end)
    closes = [
        round(10 + 1.5 * math.sin(2 * math.pi * ((index + 2) % 20) / 20), 2)
        for index in range(count)
    ]
    highs = [round(close + 0.35, 2) for close in closes]
    lows = [round(close - 0.35, 2) for close in closes]
    return market_rows(code, closes, start=days[0], highs=highs, lows=lows)


def seed_grid(client_settings, rows: list[dict]) -> None:
    write_market(client_settings, rows)


def preview(client: TestClient, *, params: dict | None = None, plan_capital: object = 20000.0):
    body: dict = {"code": "600519", "template": "grid", "planCapital": plan_capital}
    if params is not None:
        body["params"] = params
    return client.post(f"{URL}/preview", json=body)


def create_body(params: dict | None = None, plan_capital: object = 20000.0) -> dict:
    body: dict = {"code": "600519", "template": "grid", "planCapital": plan_capital}
    if params is not None:
        body["params"] = params
    return body


# --- 预览计算 ---------------------------------------------------------------


def test_grid_preview_computes_levels_and_capital_without_creating(
    client, local_settings
):
    seed_grid(local_settings, grid_rows())

    response = preview(client)

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["code"] == "sh.600519"
    assert data["template"] == "grid"
    assert data["templateLabel"] == "网格"
    assert data["templateType"] == "grid"
    assert data["params"] == {
        "rangeWindow": 60,
        "atrMultiplier": 1.0,
        "breakoutVariant": "stop_add",
        "breakoutDropPct": 5.0,
    }
    assert data["planCapital"] == 20000.0
    grid = data["grid"]
    assert grid["ok"] is True
    assert grid["errors"] == []
    assert grid["priceBasis"] == "后复权"
    assert grid["asOfDate"] == "2026-01-05"
    assert grid["upper"] == 11.85
    assert grid["lower"] == 8.15
    assert grid["atr"] == 0.742
    assert grid["step"] == 0.742
    assert grid["levelCount"] == 5
    assert len(grid["levels"]) == 5
    assert grid["currentPrice"] == 10.46
    assert grid["totalBudget"] == 20000.0
    assert grid["perLevelBudget"] == 4000.0
    assert grid["perLevelPct"] == 20.0
    assert [item["level"] for item in grid["levels"]] == [1, 2, 3, 4, 5]
    assert [item["price"] for item in grid["levels"]] == [
        8.15,
        8.892,
        9.634,
        10.376,
        11.118,
    ]
    assert [item["shares"] for item in grid["levels"]] == [400, 400, 400, 300, 300]
    assert all(
        item["status"] == "pending_buy" and item["heldShares"] == 0
        for item in grid["levels"]
    )
    # 现价 10.46 下方最近的一档是第 4 档 10.376
    assert grid["firstBuyLevel"] == 4
    assert grid["firstBuyPrice"] == 10.376
    applicability = grid["applicability"]
    assert applicability["ok"] is True
    assert applicability["reasons"] == []
    assert [check["key"] for check in applicability["checks"]] == [
        "trend",
        "round_trips",
        "ma_flat",
        "atr_level",
        "bollinger_bandwidth",
    ]
    assert all(check["passed"] for check in applicability["checks"])
    assert applicability["bonus"]["key"] == "valuation"
    assert "不作硬条件" in applicability["bonus"]["detail"]
    assert grid["gridCount"] == {
        "ok": True,
        "count": 5,
        "min": 4,
        "max": 12,
        "error": None,
    }
    assert grid["capital"] == {"ok": True, "error": None}
    # 预览不落库
    assert client.get(URL).json()["data"]["total"] == 0


def test_grid_first_buy_level_uses_current_level_when_price_falls_on_it(
    client, local_settings
):
    seed_grid(local_settings, grid_rows())

    response = preview(client, params={"atrMultiplier": 1.0377})

    assert response.status_code == 200, response.text
    grid = response.json()["data"]["grid"]
    assert grid["ok"] is True
    assert grid["step"] == 0.77
    assert grid["levelCount"] == 5
    assert grid["currentPrice"] == 10.46
    level4 = next(item for item in grid["levels"] if item["level"] == 4)
    assert level4["price"] == 10.46
    assert grid["firstBuyLevel"] == 4
    assert grid["firstBuyPrice"] == 10.46


# --- 创建与详情 -------------------------------------------------------------


def test_grid_create_persists_levels_and_ledger_same_as_preview(client, local_settings):
    seed_grid(local_settings, grid_rows())
    body = create_body()

    preview_data = client.post(f"{URL}/preview", json=body).json()["data"]
    assert client.get(URL).json()["data"]["total"] == 0

    response = client.post(URL, json=body)

    assert response.status_code == 201, response.text
    data = response.json()["data"]
    assert data["template"] == "grid"
    assert data["templateLabel"] == "网格"
    assert data["templateType"] == "grid"
    assert data["status"] == "pending"
    assert data["params"] == {
        "rangeWindow": 60,
        "atrMultiplier": 1.0,
        "breakoutVariant": "stop_add",
        "breakoutDropPct": 5.0,
    }
    assert data["planCapital"] == 20000.0
    grid = data["grid"]
    for key in CORE_KEYS:
        assert grid[key] == preview_data["grid"][key], key
    assert grid["levels"] == preview_data["grid"]["levels"]
    assert all(item["status"] == "pending_buy" for item in grid["levels"])

    detail = client.get(f"{URL}/{data['id']}").json()["data"]
    assert detail["planCapital"] == 20000.0
    assert detail["params"] == data["params"]
    assert detail["grid"] == grid
    assert detail["grid"]["upper"] == 11.85
    assert detail["grid"]["lower"] == 8.15
    assert detail["grid"]["step"] == 0.742
    assert [item["status"] for item in detail["grid"]["levels"]] == [
        "pending_buy"
    ] * 5

    listing = client.get(URL).json()["data"]
    assert listing["total"] == 1
    assert listing["items"][0]["grid"]["levelCount"] == 5
    assert listing["items"][0]["planCapital"] == 20000.0

    # 与波段计划共用「同一标的同时只允许一张未结束计划」
    duplicate = client.post(URL, json=body)
    assert duplicate.status_code == 409
    assert client.get(URL).json()["data"]["total"] == 1


# --- 格数 4–12 边界 ---------------------------------------------------------


@pytest.mark.parametrize(("multiplier", "expected"), [(1.5, 4), (0.45, 12)])
def test_grid_level_count_accepts_boundaries(
    client, local_settings, multiplier, expected
):
    seed_grid(local_settings, grid_rows())

    response = preview(client, params={"atrMultiplier": multiplier}, plan_capital=20000.0)

    assert response.status_code == 200, response.text
    grid = response.json()["data"]["grid"]
    assert grid["ok"] is True
    assert grid["gridCount"]["ok"] is True
    assert grid["levelCount"] == expected
    assert len(grid["levels"]) == expected
    assert grid["levels"][-1]["price"] <= grid["upper"]


@pytest.mark.parametrize(
    ("multiplier", "fragment"),
    [(0.2, "超过上限 12 格"), (5.0, "少于下限 4 格")],
)
def test_grid_level_count_out_of_range_rejects_preview_and_create(
    client, local_settings, multiplier, fragment
):
    seed_grid(local_settings, grid_rows())
    params = {"atrMultiplier": multiplier}

    response = preview(client, params=params, plan_capital=200000.0)

    assert response.status_code == 200, response.text
    grid = response.json()["data"]["grid"]
    assert grid["ok"] is False
    assert grid["gridCount"]["ok"] is False
    assert grid["levels"] == []
    assert grid["gridCount"]["error"]
    assert "区间宽度与波动不匹配" in grid["gridCount"]["error"]
    assert fragment in grid["gridCount"]["error"]
    assert any("区间宽度与波动不匹配" in item for item in grid["errors"])

    created = client.post(URL, json=create_body(params=params, plan_capital=200000.0))
    assert created.status_code == 400
    error = created.json()
    assert set(error) == {"code", "message"}
    assert error["code"] == 400
    assert "区间宽度与波动不匹配" in error["message"]
    assert fragment in error["message"]
    assert client.get(URL).json()["data"]["total"] == 0


# --- 计划资金与逐档 100 股取整 ----------------------------------------------


def test_grid_shares_round_down_per_level_and_insufficient_capital_rejects(
    client, local_settings
):
    seed_grid(local_settings, grid_rows())

    grid = preview(client, plan_capital=20000.0).json()["data"]["grid"]
    per_level_budget = 20000.0 / grid["levelCount"]
    for level in grid["levels"]:
        expected = math.floor(per_level_budget / level["price"] / 100 + 1e-9) * 100
        assert level["shares"] == expected
        assert level["shares"] % 100 == 0
    assert [level["shares"] for level in grid["levels"]] == [400, 400, 400, 300, 300]

    # 边界：5559 元恰好让最高档买得起 100 股（5 档 × 11.118 × 100）
    boundary = preview(client, plan_capital=5559.0).json()["data"]["grid"]
    assert boundary["ok"] is True
    assert boundary["levels"][-1]["shares"] == 100

    below = preview(client, plan_capital=5558.0)
    assert below.status_code == 200, below.text
    below_grid = below.json()["data"]["grid"]
    assert below_grid["ok"] is False
    assert below_grid["capital"]["ok"] is False
    assert "每格资金不足以买入一手" in below_grid["capital"]["error"]
    assert any("每格资金不足以买入一手" in item for item in below_grid["errors"])

    created = client.post(URL, json=create_body(plan_capital=5558.0))
    assert created.status_code == 400
    assert "每格资金不足以买入一手" in created.json()["message"]
    assert client.get(URL).json()["data"]["total"] == 0


@pytest.mark.parametrize("capital", [None, 0, -100, "10000", True])
def test_grid_requires_valid_plan_capital(client, local_settings, capital):
    seed_grid(local_settings, grid_rows())
    body: dict = {"code": "600519", "template": "grid"}
    if capital is not None:
        body["planCapital"] = capital

    preview_response = client.post(f"{URL}/preview", json=body)
    assert preview_response.status_code == 400
    assert set(preview_response.json()) == {"code", "message"}
    assert "计划资金" in preview_response.json()["message"]

    create_response = client.post(URL, json=body)
    assert create_response.status_code == 400
    assert "计划资金" in create_response.json()["message"]
    assert client.get(URL).json()["data"]["total"] == 0


# --- 网格适用性校验 ---------------------------------------------------------


def test_grid_rejects_bearish_downtrend(client, local_settings):
    days = business_days(80)
    closes = [round(20 - 10 * index / 79, 2) for index in range(80)]
    highs = [round(close + 0.05, 2) for close in closes]
    lows = [round(close - 0.05, 2) for close in closes]
    write_market(
        local_settings,
        market_rows("sh.600519", closes, start=days[0], highs=highs, lows=lows),
    )
    params = {"atrMultiplier": 5.0}
    capital = 200000.0

    response = preview(client, params=params, plan_capital=capital)

    assert response.status_code == 200, response.text
    grid = response.json()["data"]["grid"]
    assert grid["ok"] is False
    applicability = grid["applicability"]
    assert applicability["ok"] is False
    assert any("空头排列" in reason for reason in applicability["reasons"])
    trend = next(
        check for check in applicability["checks"] if check["key"] == "trend"
    )
    assert trend["passed"] is False
    assert any("空头排列" in item for item in grid["errors"])

    created = client.post(URL, json=create_body(params=params, plan_capital=capital))
    assert created.status_code == 400
    assert "空头排列" in created.json()["message"]
    assert client.get(URL).json()["data"]["total"] == 0


def test_grid_rejects_low_volatility_range(client, local_settings):
    days = business_days(80)
    closes = [10.0 + (0.01 if index % 2 else -0.01) for index in range(80)]
    highs = [round(close + 0.005, 4) for close in closes]
    lows = [round(close - 0.005, 4) for close in closes]
    write_market(
        local_settings,
        market_rows("sh.600519", closes, start=days[0], highs=highs, lows=lows),
    )
    params = {"atrMultiplier": 0.2}
    capital = 200000.0

    response = preview(client, params=params, plan_capital=capital)

    assert response.status_code == 200, response.text
    grid = response.json()["data"]["grid"]
    assert grid["ok"] is False
    assert grid["gridCount"]["ok"] is True
    reasons = grid["applicability"]["reasons"]
    assert any("ATR(14)/收盘" in reason for reason in reasons)
    assert any("布林带宽" in reason for reason in reasons)
    assert any("ATR(14)/收盘" in item for item in grid["errors"])
    assert any("布林带宽" in item for item in grid["errors"])

    created = client.post(URL, json=create_body(params=params, plan_capital=capital))
    assert created.status_code == 400
    message = created.json()["message"]
    assert "ATR(14)/收盘" in message
    assert "布林带宽" in message
    assert client.get(URL).json()["data"]["total"] == 0


def test_grid_rejects_insufficient_history(client, local_settings):
    seed_grid(local_settings, grid_rows(count=30))

    response = preview(client)

    assert response.status_code == 200, response.text
    grid = response.json()["data"]["grid"]
    assert grid["ok"] is False
    assert grid["upper"] is None
    assert grid["levels"] == []
    assert any("行情数据不足" in item for item in grid["errors"])

    created = client.post(URL, json=create_body())
    assert created.status_code == 400
    assert "行情数据不足" in created.json()["message"]
    assert client.get(URL).json()["data"]["total"] == 0
