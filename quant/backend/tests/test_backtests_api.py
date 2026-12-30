# -*- coding: utf-8 -*-
"""回测持久化、后台执行与接口（接缝 3，07 号票）：TestClient + 临时目录 Parquet/meta.db。

覆盖：端到端提交内置基准 v1 → done 后详情/列表/分页订单字段完整且与库内一致；
事务原子落库（失败回滚无半截数据）；404/400 校验矩阵（含未知 params 键与每个越界数值）；
执行函数抛错 → failed 且错误截断、不泄堆栈；残留 running 启动恢复为 failed；
并发信号量限制同时计算数 ≤ 2；指数基准缺本地文件时同步补拉（≤5 年分段）、
补拉失败仍 done 且 benchmarkMissing=true；等权基准自算；换码合并与断档检测。
"""
from __future__ import annotations

import json
import math
import sqlite3
import threading
import time
from datetime import date, timedelta

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from app.backtest import analytics
from app.factory import create_app
from app.services import backtest_service
from app.storage import backtest_store
from app.storage.index_store import IndexStore
from app.storage.meta_db import connect
from app.storage.parquet_store import ParquetStore
from app.storage.schema import INDEX_COLUMNS
from app.storage.stock_names import StockNameCache
from app.storage.strategy_store import ensure_builtin_strategy
from tests.factories import write_market

CODES = ("sh.600000", "sh.600001", "sh.600002", "sz.000001", "sz.000002", "sz.000003")
MARKET_START = "2019-01-02"
MARKET_END = "2020-12-31"
RUN_START = "2020-06-01"
RUN_END = "2020-12-31"
BUILTIN_NAME = "内置基准：反转动量价值"
INDEX_NOTE = "基准为价格指数，不含成分股分红再投"
EQUAL_WEIGHT_NOTE = "基准为硬过滤后股票池日收益等权累计"
DISCLAIMER = "历史回测不代表未来收益，不构成投资建议；信号日收盘计算、次日才可执行"

DEFAULT_PARAMS = {
    "initialCapital": 100000,
    "commissionBp": 0.8,
    "minCommission": 0,
    "transferFeeBp": 0,
    "stampDutySellBp": 5,
    "slippageBp": 10,
    "volumeParticipationCap": 0.1,
    "riskFreeRate": 0,
    "splitRatio": 0.7,
    "executionPrice": "open",
}


# ---------------------------------------------------------------------------
# 测试数据与替身
# ---------------------------------------------------------------------------


def weekday_dates(start: str, end: str, *, exclude=()) -> list[str]:
    excluded = set(exclude)
    day = date.fromisoformat(start)
    limit = date.fromisoformat(end)
    out: list[str] = []
    while day <= limit:
        if day.weekday() < 5 and day.isoformat() not in excluded:
            out.append(day.isoformat())
        day += timedelta(days=1)
    return out


def market_rows(codes=CODES, start=MARKET_START, end=MARKET_END, exclude=()):
    """构造连续交易日合成行情：温和波动、高成交额、非停牌非 ST、无换码。"""
    dates = weekday_dates(start, end, exclude=exclude)
    rows: list[dict] = []
    for index, code in enumerate(codes):
        price = 10.0 + index * 0.5
        for pos, day in enumerate(dates):
            preclose = price
            drift = 1.0 + 0.012 * math.sin((pos + 1) * 0.7 + index * 1.3)
            close = round(price * drift, 2)
            open_ = round(preclose * (1.0 + 0.002 * math.cos(pos + index)), 2)
            high = round(max(open_, close) * 1.01, 2)
            low = round(min(open_, close) * 0.99, 2)
            rows.append(
                {
                    "date": day,
                    "code": code,
                    "open": open_,
                    "high": high,
                    "low": low,
                    "close": close,
                    "preclose": preclose,
                    "volume": 5_000_000.0,
                    "amount": 80_000_000.0,
                    "adjustflag": 3,
                    "turn": 1.0,
                    "tradestatus": 1,
                    "pctChg": round((close / preclose - 1) * 100, 4),
                    "peTTM": 10.0 + index,
                    "pbMRQ": 1.5,
                    "psTTM": 2.0,
                    "pcfNcfTTM": 5.0,
                    "isST": 0,
                    "back_factor": 1.0,
                }
            )
            price = close
    return rows


class FakeNames:
    def fetch_names(self) -> dict[str, str]:
        return {}


class EmptyIndexFetcher:
    """默认替身：没有任何指数数据，避免测试触网。"""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str]] = []

    def fetch_index_daily(self, code: str, start_date: str, end_date: str) -> pd.DataFrame:
        self.calls.append((code, start_date, end_date))
        return pd.DataFrame(columns=INDEX_COLUMNS)


class SeriesIndexFetcher:
    """按区间生成连续工作日的合成指数点位，或按需抛错。"""

    def __init__(self, error: str | None = None) -> None:
        self.calls: list[tuple[str, str, str]] = []
        self.error = error

    def fetch_index_daily(self, code: str, start_date: str, end_date: str) -> pd.DataFrame:
        self.calls.append((code, start_date, end_date))
        if self.error:
            raise RuntimeError(self.error)
        rows = []
        for index, day in enumerate(weekday_dates(start_date, end_date)):
            close = 4000.0 + index * 1.5
            rows.append(
                {
                    "date": day,
                    "code": code,
                    "open": close,
                    "high": close,
                    "low": close,
                    "close": close,
                    "preclose": close,
                    "volume": 100_000_000.0,
                    "amount": 100_000_000_000.0,
                    "pctChg": 0.0,
                }
            )
        return pd.DataFrame(rows, columns=INDEX_COLUMNS)


@pytest.fixture(autouse=True)
def _reset_executor():
    backtest_service.reset_executor()
    yield
    backtest_service.reset_executor()


@pytest.fixture
def sync_executor():
    """同步执行器：POST 返回前任务已跑完（不同步等待后台线程）。"""
    backtest_service.set_executor(lambda job: job())


@pytest.fixture
def market_settings(local_settings) -> object:
    write_market(local_settings, market_rows())
    return local_settings


def make_client(settings, fetcher=None) -> TestClient:
    cache = StockNameCache(settings.meta_dir, FakeNames())
    cache.refresh()
    return TestClient(create_app(settings, stock_names=cache, index_fetcher=fetcher or EmptyIndexFetcher()))


def builtin_version_id(client: TestClient) -> int:
    items = client.get("/api/v1/strategies").json()["data"]["items"]
    assert items and items[0]["name"] == BUILTIN_NAME
    return items[0]["latestVersionId"]


def submit(client: TestClient, version_id, **overrides):
    body = {"strategyVersionId": version_id, "startDate": RUN_START, "endDate": RUN_END}
    body.update(overrides)
    return client.post("/api/v1/backtests", json=body)


def assert_error(response, status_code: int, message_part: str | None = None) -> dict:
    assert response.status_code == status_code, response.text
    body = response.json()
    assert body["code"] == status_code
    assert isinstance(body["message"], str) and body["message"]
    if message_part is not None:
        assert message_part in body["message"]
    assert "data" not in body
    return body


def run_days(settings, start: str, end: str) -> list[str]:
    return [d for d in sorted(ParquetStore(settings.parquet_dir).stored_dates()) if start <= d <= end]


# ---------------------------------------------------------------------------
# 端到端：提交 → done → 详情 / 列表 / 订单
# ---------------------------------------------------------------------------


def test_submit_builtin_strategy_runs_and_persists_done_detail(market_settings, sync_executor):
    client = make_client(market_settings)
    version_id = builtin_version_id(client)

    response = submit(client, version_id)

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["code"] == 0
    assert payload["data"]["status"] == "running"
    run_id = payload["data"]["runId"]
    assert isinstance(run_id, int)

    detail = client.get(f"/api/v1/backtests/{run_id}").json()["data"]
    assert set(detail) == {
        "id",
        "strategyVersionId",
        "startDate",
        "endDate",
        "benchmark",
        "params",
        "status",
        "summary",
        "navSeries",
        "boundaries",
        "error",
        "elapsedMs",
        "createdAt",
        "finishedAt",
    }
    assert detail["id"] == run_id
    assert detail["strategyVersionId"] == version_id
    assert detail["startDate"] == RUN_START
    assert detail["endDate"] == RUN_END
    assert detail["benchmark"] == "sh.000300"
    assert detail["status"] == "done"
    assert detail["error"] is None
    assert isinstance(detail["elapsedMs"], int) and detail["elapsedMs"] >= 0
    assert detail["createdAt"] and detail["finishedAt"]
    assert detail["params"] == DEFAULT_PARAMS

    expected_days = run_days(market_settings, RUN_START, RUN_END)
    assert len(expected_days) > 100
    summary = detail["summary"]
    assert summary["tradingDays"] == len(expected_days)
    assert summary["gross"] is None
    assert summary["full"]["startDate"] == expected_days[0]
    assert summary["full"]["endDate"] == expected_days[-1]
    assert summary["full"]["tradingDays"] == len(expected_days)
    assert (
        summary["inSample"]["tradingDays"] + summary["outOfSample"]["tradingDays"]
        == len(expected_days)
    )
    assert summary["full"]["totalReturn"] is not None
    assert summary["full"]["filledOrders"] > 0
    assert summary["full"]["rejectedOrders"] >= 0

    nav = detail["navSeries"]
    assert [row["date"] for row in nav] == expected_days
    assert set(nav[0]) == {"date", "nav", "benchmarkNav", "grossNav", "totalValue", "cashRatio"}
    assert nav[0]["nav"] == pytest.approx(1.0)
    assert all(row["grossNav"] is None for row in nav)
    assert all(row["nav"] > 0 for row in nav)
    assert all(row["cashRatio"] is not None and 0 <= row["cashRatio"] <= 1 for row in nav)

    # 数据边界声明包含 spec §12 全部键
    boundaries = detail["boundaries"]
    assert boundaries["universeScope"] == "沪深 A 股（不含北交所），非官方指数成分股 point-in-time 名单"
    assert (
        boundaries["delistedCoverage"]
        == "退市股票按日横截面数据保留至退市日；退市股名称可能缺失，以代码展示"
    )
    assert boundaries["mergedClusterCount"] == 0
    assert boundaries["mergedAliases"] == []
    assert boundaries["industryPitNote"] == "未使用行业归属做历史因子或过滤条件"
    assert (
        boundaries["adjustmentNote"]
        == "跨日收益基于 preclose 收益链；分红送转按再投资近似，忽略红利差别化税；费用按真实成交价计"
    )
    assert boundaries["benchmarkNote"] == INDEX_NOTE
    assert boundaries["benchmarkMissing"] is True
    assert boundaries["benchmarkMissingReason"]
    assert boundaries["disclaimer"] == DISCLAIMER
    ranges = boundaries["rangeAndGaps"]
    assert ranges["startDate"] == expected_days[0]
    assert ranges["endDate"] == expected_days[-1]
    assert ranges["tradingDays"] == len(expected_days)
    expected_unexecuted = 1 if (len(expected_days) - 1) % 20 == 0 else 0
    assert ranges["unexecutedSignalsCount"] == expected_unexecuted
    assert ranges["suspectedGaps"] == []
    assert ranges["note"] == "若存在未补齐断档请以缺失列表为准"

    # 基准缺失不影响策略指标，基准与超额为 null
    assert summary["benchmarkNav"] is None
    assert summary["full"]["benchmarkReturn"] is None
    assert summary["full"]["excessReturn"] is None

    # 同事务落库：逐日净值与订单明细数量、内容与 API 一致
    conn = connect(market_settings.meta_dir)
    try:
        run_row = conn.execute("SELECT * FROM backtest_run WHERE id = ?", (run_id,)).fetchone()
        assert run_row["status"] == "done"
        assert run_row["engine_version"] == "bt-v1"
        assert run_row["include_gross"] == 0
        assert json.loads(run_row["params_json"]) == detail["params"]
        assert json.loads(run_row["summary_json"])["boundaries"] == boundaries
        daily_rows = conn.execute(
            "SELECT * FROM backtest_daily WHERE run_id = ? ORDER BY trade_date", (run_id,)
        ).fetchall()
        assert len(daily_rows) == len(expected_days)
        assert [row["trade_date"] for row in daily_rows] == expected_days
        for row, point in zip(daily_rows, nav):
            assert row["nav"] == pytest.approx(point["nav"])
            assert row["total_value"] == pytest.approx(point["totalValue"])
        order_count = conn.execute(
            "SELECT COUNT(*) FROM backtest_order WHERE run_id = ?", (run_id,)
        ).fetchone()[0]
        assert order_count == (
            summary["full"]["filledOrders"]
            + summary["full"]["partialOrders"]
            + summary["full"]["rejectedOrders"]
        )
        position_row = conn.execute(
            "SELECT positions_json, position_count FROM backtest_daily "
            "WHERE run_id = ? AND position_count > 0 ORDER BY trade_date LIMIT 1",
            (run_id,),
        ).fetchone()
        assert position_row is not None
        positions = json.loads(position_row["positions_json"])
        assert len(positions) == position_row["position_count"]
        assert set(positions[0]) == {"code", "shares", "price", "marketValue", "weight"}
    finally:
        conn.close()


def test_list_and_orders_are_paginated_and_match_db(market_settings, sync_executor):
    client = make_client(market_settings)
    version_id = builtin_version_id(client)
    first_id = submit(client, version_id).json()["data"]["runId"]
    second_id = submit(client, version_id, includeGross=True).json()["data"]["runId"]

    listed = client.get("/api/v1/backtests").json()["data"]
    assert listed["total"] == 2
    assert listed["page"] == 1 and listed["pageSize"] == 20
    assert [item["id"] for item in listed["items"]] == [second_id, first_id]
    item = listed["items"][0]
    assert set(item) == {
        "id",
        "strategyVersionId",
        "strategyName",
        "startDate",
        "endDate",
        "benchmark",
        "status",
        "summary",
        "error",
        "elapsedMs",
        "createdAt",
    }
    assert item["strategyName"] == BUILTIN_NAME
    assert item["status"] == "done"
    assert item["summary"] is not None
    assert set(item["summary"]) == {
        "initialCapital",
        "riskFreeRate",
        "splitRatio",
        "tradingDays",
        "full",
        "inSample",
        "outOfSample",
        "gross",
    }
    assert item["summary"]["gross"] is not None
    assert "benchmarkNav" not in item["summary"]
    assert "boundaries" not in item["summary"]

    page_two = client.get("/api/v1/backtests", params={"page": 2, "pageSize": 1}).json()["data"]
    assert page_two["total"] == 2 and page_two["page"] == 2 and page_two["pageSize"] == 1
    assert [i["id"] for i in page_two["items"]] == [first_id]
    old_item = page_two["items"][0]
    assert old_item["summary"]["gross"] is None

    orders = client.get(f"/api/v1/backtests/{first_id}/orders").json()["data"]
    assert orders["page"] == 1 and orders["pageSize"] == 50
    assert orders["total"] > 0
    assert len(orders["items"]) == min(50, orders["total"])
    expected_keys = {
        "id",
        "createdDate",
        "executedDate",
        "code",
        "side",
        "requestedShares",
        "filledShares",
        "price",
        "grossAmount",
        "commission",
        "stampDuty",
        "transferFee",
        "status",
        "reason",
        "targetWeight",
        "forceSell",
    }
    for order in orders["items"]:
        assert set(order) == expected_keys
        assert order["side"] in ("buy", "sell")
        assert order["status"] in ("filled", "partial", "rejected")
        assert isinstance(order["forceSell"], bool)

    all_orders = client.get(
        f"/api/v1/backtests/{first_id}/orders", params={"pageSize": 200}
    ).json()["data"]
    assert all_orders["total"] <= 200
    conn = connect(market_settings.meta_dir)
    try:
        db_rows = conn.execute(
            "SELECT id, created_date, executed_date, code, side, requested_shares, filled_shares, "
            "price, gross_amount, commission, stamp_duty, transfer_fee, status, reason, "
            "target_weight, force_sell FROM backtest_order WHERE run_id = ? ORDER BY id",
            (first_id,),
        ).fetchall()
    finally:
        conn.close()
    assert [o["id"] for o in all_orders["items"]] == [row["id"] for row in db_rows]
    for api_order, db_row in zip(all_orders["items"], db_rows):
        assert api_order["createdDate"] == db_row["created_date"]
        assert api_order["executedDate"] == db_row["executed_date"]
        assert api_order["code"] == db_row["code"]
        assert api_order["side"] == db_row["side"]
        assert api_order["requestedShares"] == pytest.approx(float(db_row["requested_shares"]))
        assert api_order["filledShares"] == pytest.approx(float(db_row["filled_shares"]))
        assert api_order["status"] == db_row["status"]
        assert api_order["reason"] == db_row["reason"]
        assert api_order["forceSell"] == bool(db_row["force_sell"])
        assert api_order["commission"] == pytest.approx(float(db_row["commission"]))
        assert api_order["targetWeight"] == pytest.approx(float(db_row["target_weight"]))

    union_total = 0
    for status in ("filled", "partial", "rejected"):
        filtered = client.get(
            f"/api/v1/backtests/{first_id}/orders", params={"status": status, "pageSize": 200}
        ).json()["data"]
        assert filtered["total"] == len(filtered["items"])
        assert all(order["status"] == status for order in filtered["items"])
        union_total += filtered["total"]
    assert union_total == orders["total"]

    first_page = client.get(
        f"/api/v1/backtests/{first_id}/orders", params={"pageSize": 2, "page": 1}
    ).json()["data"]
    second_page = client.get(
        f"/api/v1/backtests/{first_id}/orders", params={"pageSize": 2, "page": 2}
    ).json()["data"]
    assert [o["id"] for o in first_page["items"]] == [o["id"] for o in all_orders["items"][:2]]
    assert [o["id"] for o in second_page["items"]] == [o["id"] for o in all_orders["items"][2:4]]


def test_custom_params_include_gross_and_equal_weight_benchmark(market_settings, sync_executor):
    client = make_client(market_settings)
    version_id = builtin_version_id(client)
    params = {
        "initialCapital": 200000,
        "commissionBp": 2.5,
        "minCommission": 5,
        "transferFeeBp": 0.5,
        "stampDutySellBp": 10,
        "slippageBp": 20,
        "volumeParticipationCap": 0.2,
        "riskFreeRate": 0.02,
        "splitRatio": 0.6,
    }

    response = submit(
        client,
        version_id,
        params=params,
        executionPrice="close",
        includeGross=True,
        benchmark="equal_weight",
    )

    assert response.status_code == 200, response.text
    run_id = response.json()["data"]["runId"]
    detail = client.get(f"/api/v1/backtests/{run_id}").json()["data"]
    assert detail["status"] == "done"
    assert detail["benchmark"] == "equal_weight"
    assert detail["params"] == {**params, "executionPrice": "close"}
    summary = detail["summary"]
    assert summary["initialCapital"] == 200000
    assert summary["riskFreeRate"] == 0.02
    assert summary["splitRatio"] == 0.6
    assert summary["gross"] is not None
    assert set(summary["gross"]) == {"full", "inSample", "outOfSample"}
    assert summary["grossNav"] is not None
    assert len(summary["grossNav"]) == len(detail["navSeries"])
    assert detail["navSeries"][0]["grossNav"] is not None
    assert all(point["grossNav"] is not None for point in detail["navSeries"])
    boundaries = detail["boundaries"]
    assert boundaries["benchmarkNote"] == EQUAL_WEIGHT_NOTE
    assert boundaries["benchmarkMissing"] is False
    assert boundaries["benchmarkMissingReason"] is None
    assert summary["benchmarkNav"] is not None
    assert len(summary["benchmarkNav"]) == len(detail["navSeries"])
    assert summary["full"]["benchmarkReturn"] is not None
    assert summary["full"]["excessReturn"] is not None
    assert detail["navSeries"][0]["benchmarkNav"] == pytest.approx(1.0)
    assert all(point["benchmarkNav"] is not None for point in detail["navSeries"])


def test_default_dates_use_latest_stored_trading_day(market_settings, sync_executor):
    client = make_client(market_settings)
    version_id = builtin_version_id(client)

    response = client.post("/api/v1/backtests", json={"strategyVersionId": version_id})

    assert response.status_code == 200, response.text
    run_id = response.json()["data"]["runId"]
    detail = client.get(f"/api/v1/backtests/{run_id}").json()["data"]
    assert detail["status"] == "done"
    assert detail["startDate"] == "2016-01-01"
    assert detail["endDate"] == MARKET_END
    assert detail["params"] == DEFAULT_PARAMS
    all_days = sorted(ParquetStore(market_settings.parquet_dir).stored_dates())
    assert detail["summary"]["tradingDays"] == len(all_days)
    assert [point["date"] for point in detail["navSeries"]] == all_days


def test_boundary_param_values_are_accepted(market_settings, sync_executor):
    client = make_client(market_settings)
    version_id = builtin_version_id(client)

    response = submit(
        client,
        version_id,
        executionPrice="close",
        includeGross=True,
        benchmark="equal_weight",
        params={
            "initialCapital": 10000,
            "commissionBp": 0,
            "minCommission": 0,
            "transferFeeBp": 0,
            "stampDutySellBp": 0,
            "slippageBp": 0,
            "volumeParticipationCap": 0.01,
            "riskFreeRate": 0,
            "splitRatio": 0.1,
        },
    )

    assert response.status_code == 200, response.text
    run_id = response.json()["data"]["runId"]
    detail = client.get(f"/api/v1/backtests/{run_id}").json()["data"]
    assert detail["status"] == "done"
    assert detail["params"]["initialCapital"] == 10000
    assert detail["params"]["splitRatio"] == 0.1
    assert detail["params"]["executionPrice"] == "close"
    assert detail["summary"]["splitRatio"] == 0.1
    assert detail["summary"]["inSample"]["tradingDays"] == len(detail["navSeries"]) // 10


# ---------------------------------------------------------------------------
# 校验矩阵（400 / 404）
# ---------------------------------------------------------------------------


def test_request_validation_returns_404_and_400(market_settings):
    client = make_client(market_settings)
    version_id = builtin_version_id(client)

    assert_error(submit(client, 99999), 404, "策略版本不存在")
    assert_error(client.post("/api/v1/backtests", json={"startDate": RUN_START}), 400, "strategyVersionId")
    assert_error(submit(client, "1"), 400, "strategyVersionId")
    assert_error(submit(client, version_id, startDate="2020-12-31", endDate="2020-06-01"), 400, "startDate")
    assert_error(submit(client, version_id, startDate="2020/06/01"), 400, "startDate")
    assert_error(submit(client, version_id, endDate="2020-02-30"), 400, "endDate")
    assert_error(submit(client, version_id, startDate=20200601), 400, "startDate")
    assert_error(
        submit(client, version_id, startDate="1990-01-01", endDate="1990-12-31"), 400, "交易日"
    )
    assert_error(submit(client, version_id, benchmark="sh.999999"), 400, "benchmark")
    assert_error(submit(client, version_id, benchmark="600000"), 400, "benchmark")
    assert_error(submit(client, version_id, benchmark="sz.399999"), 400, "benchmark")
    assert_error(submit(client, version_id, benchmark=123), 400, "benchmark")
    assert_error(submit(client, version_id, executionPrice="vwap"), 400, "executionPrice")
    assert_error(submit(client, version_id, includeGross="yes"), 400, "includeGross")
    assert_error(submit(client, version_id, params={"unknownKey": 1}), 400, "unknownKey")
    assert_error(submit(client, version_id, params=[1, 2]), 400, "params")
    assert_error(submit(client, version_id, params={"commissionBp": "0.8"}), 400, "commissionBp")
    assert_error(submit(client, version_id, params={"commissionBp": True}), 400, "commissionBp")
    assert_error(submit(client, version_id, params={"commissionBp": None}), 400, "commissionBp")

    # 全部校验在接口层拦下，没有偷偷插入记录
    listed = client.get("/api/v1/backtests").json()["data"]
    assert listed == {"items": [], "total": 0, "page": 1, "pageSize": 20}


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("initialCapital", 9999),
        ("initialCapital", 1_000_000_001),
        ("commissionBp", -0.01),
        ("commissionBp", 100.01),
        ("minCommission", -1),
        ("minCommission", 101),
        ("transferFeeBp", -0.1),
        ("transferFeeBp", 10.1),
        ("stampDutySellBp", -1),
        ("stampDutySellBp", 20.1),
        ("slippageBp", -1),
        ("slippageBp", 50.1),
        ("volumeParticipationCap", 0.009),
        ("volumeParticipationCap", 0.301),
        ("riskFreeRate", -0.001),
        ("riskFreeRate", 0.201),
        ("splitRatio", 0.09),
        ("splitRatio", 0.91),
    ],
)
def test_out_of_range_params_return_400_without_clamping(market_settings, key, value):
    client = make_client(market_settings)
    version_id = builtin_version_id(client)

    response = submit(client, version_id, params={key: value})

    assert_error(response, 400, key)
    assert client.get("/api/v1/backtests").json()["data"]["total"] == 0


@pytest.mark.parametrize(
    ("path", "params"),
    [
        ("/api/v1/backtests", {"pageSize": 0}),
        ("/api/v1/backtests", {"pageSize": 101}),
        ("/api/v1/backtests", {"page": 0}),
        ("/api/v1/backtests/1/orders", {"pageSize": 0}),
        ("/api/v1/backtests/1/orders", {"pageSize": 201}),
        ("/api/v1/backtests/1/orders", {"page": 0}),
        ("/api/v1/backtests/1/orders", {"status": "bogus"}),
    ],
)
def test_query_param_validation_returns_400(market_settings, path, params):
    client = make_client(market_settings)

    response = client.get(path, params=params)

    assert_error(response, 400)


@pytest.mark.parametrize("run_id", ["99999", "0", "abc"])
def test_unknown_run_returns_404(market_settings, run_id):
    client = make_client(market_settings)

    for path in (f"/api/v1/backtests/{run_id}", f"/api/v1/backtests/{run_id}/orders"):
        response = client.get(path)
        assert_error(response, 404, "回测记录不存在")


# ---------------------------------------------------------------------------
# 失败、事务与恢复
# ---------------------------------------------------------------------------


def test_executor_failure_marks_run_failed_and_truncates_error(market_settings, sync_executor, monkeypatch):
    client = make_client(market_settings)
    version_id = builtin_version_id(client)
    long_message = "计算炸了：" + "x" * 600

    def boom(*args, **kwargs):
        raise RuntimeError(long_message)

    monkeypatch.setattr(analytics, "run_with_analysis", boom)

    response = submit(client, version_id)

    assert response.status_code == 200
    run_id = response.json()["data"]["runId"]
    detail = client.get(f"/api/v1/backtests/{run_id}").json()["data"]
    assert detail["status"] == "failed"
    assert detail["summary"] is None
    assert detail["navSeries"] is None
    assert detail["boundaries"] is None
    assert detail["error"] is not None
    assert len(detail["error"]) == 500
    assert detail["error"].startswith("计算炸了：")
    assert "Traceback" not in detail["error"]
    assert isinstance(detail["elapsedMs"], int) and detail["elapsedMs"] >= 0
    assert detail["finishedAt"]

    conn = connect(market_settings.meta_dir)
    try:
        assert (
            conn.execute("SELECT COUNT(*) FROM backtest_daily WHERE run_id=?", (run_id,)).fetchone()[0]
            == 0
        )
        assert (
            conn.execute("SELECT COUNT(*) FROM backtest_order WHERE run_id=?", (run_id,)).fetchone()[0]
            == 0
        )
        row = conn.execute("SELECT status, error FROM backtest_run WHERE id=?", (run_id,)).fetchone()
        assert row["status"] == "failed"
        assert row["error"] == detail["error"]
    finally:
        conn.close()

    listed = client.get("/api/v1/backtests").json()["data"]["items"][0]
    assert listed["status"] == "failed"
    assert listed["summary"] is None
    assert listed["error"] == detail["error"]
    orders = client.get(f"/api/v1/backtests/{run_id}/orders")
    assert orders.status_code == 200
    assert orders.json()["data"] == {"items": [], "total": 0, "page": 1, "pageSize": 50}


def test_complete_run_is_atomic_and_fail_run_uses_separate_transaction(local_settings):
    ensure_builtin_strategy(local_settings.meta_dir, timezone=local_settings.timezone)
    conn = connect(local_settings.meta_dir)
    try:
        version_id = int(conn.execute("SELECT id FROM strategy_version LIMIT 1").fetchone()[0])
    finally:
        conn.close()
    run_id = backtest_store.insert_run(
        local_settings.meta_dir,
        strategy_version_id=version_id,
        start_date="2020-01-02",
        end_date="2020-01-03",
        benchmark="sh.000300",
        params_json=json.dumps({"initialCapital": 100000}),
        timezone=local_settings.timezone,
    )
    conn = connect(local_settings.meta_dir)
    try:
        row = conn.execute("SELECT status, summary_json FROM backtest_run WHERE id=?", (run_id,)).fetchone()
        assert row["status"] == "running" and row["summary_json"] is None
    finally:
        conn.close()

    duplicate_daily = [
        backtest_store.DailyRow(
            trade_date="2020-01-02",
            nav=1.0,
            benchmark_nav=None,
            gross_nav=None,
            total_value=100000.0,
            cash=100000.0,
            position_count=0,
            positions_json="[]",
        ),
        backtest_store.DailyRow(
            trade_date="2020-01-02",
            nav=1.0,
            benchmark_nav=None,
            gross_nav=None,
            total_value=100000.0,
            cash=100000.0,
            position_count=0,
            positions_json="[]",
        ),
    ]
    order = backtest_store.OrderRow(
        created_date="2020-01-02",
        executed_date="2020-01-03",
        code="sh.600000",
        side="buy",
        requested_shares=100,
        filled_shares=100,
        price=10.0,
        gross_amount=1000.0,
        commission=0.08,
        stamp_duty=0,
        transfer_fee=0,
        status="filled",
        reason=None,
        target_weight=0.5,
    )

    # 明细写入中途违反唯一约束 → 整个事务回滚，运行记录保持 running
    with pytest.raises(sqlite3.IntegrityError):
        backtest_store.complete_run(
            local_settings.meta_dir,
            run_id,
            summary_json="{}",
            daily_rows=duplicate_daily,
            order_rows=[order],
            elapsed_ms=12,
            timezone=local_settings.timezone,
        )

    conn = connect(local_settings.meta_dir)
    try:
        assert (
            conn.execute("SELECT COUNT(*) FROM backtest_daily WHERE run_id=?", (run_id,)).fetchone()[0]
            == 0
        )
        assert (
            conn.execute("SELECT COUNT(*) FROM backtest_order WHERE run_id=?", (run_id,)).fetchone()[0]
            == 0
        )
        row = conn.execute("SELECT status, summary_json FROM backtest_run WHERE id=?", (run_id,)).fetchone()
        assert row["status"] == "running" and row["summary_json"] is None
    finally:
        conn.close()

    # 独立新事务标记失败：error 截断到 500 字
    backtest_store.fail_run(
        local_settings.meta_dir,
        run_id,
        error="e" * 700,
        elapsed_ms=34,
        timezone=local_settings.timezone,
    )
    conn = connect(local_settings.meta_dir)
    try:
        row = conn.execute(
            "SELECT status, error, summary_json, elapsed_ms, finished_at FROM backtest_run WHERE id=?",
            (run_id,),
        ).fetchone()
        assert row["status"] == "failed"
        assert row["error"] == "e" * 500
        assert row["summary_json"] is None
        assert row["elapsed_ms"] == 34
        assert row["finished_at"]
    finally:
        conn.close()


def test_startup_recovery_marks_leftover_running_runs_failed(market_settings):
    client = make_client(market_settings)
    version_id = builtin_version_id(client)
    params_json = json.dumps({key: value for key, value in DEFAULT_PARAMS.items() if key != "executionPrice"})
    first = backtest_store.insert_run(
        market_settings.meta_dir,
        strategy_version_id=version_id,
        start_date=RUN_START,
        end_date=RUN_END,
        benchmark="sh.000300",
        params_json=params_json,
        timezone=market_settings.timezone,
    )
    second = backtest_store.insert_run(
        market_settings.meta_dir,
        strategy_version_id=version_id,
        start_date=RUN_START,
        end_date=RUN_END,
        benchmark="equal_weight",
        params_json=params_json,
        timezone=market_settings.timezone,
    )

    running = client.get(f"/api/v1/backtests/{first}").json()["data"]
    assert running["status"] == "running"
    assert running["summary"] is None
    assert running["navSeries"] is None
    assert running["boundaries"] is None
    assert running["finishedAt"] is None
    assert client.get(f"/api/v1/backtests/{first}/orders").json()["data"] == {
        "items": [],
        "total": 0,
        "page": 1,
        "pageSize": 50,
    }

    # 模拟重启：重新创建应用，启动钩子把残留 running 全部标为 failed
    restarted = make_client(market_settings)
    for run_id in (first, second):
        detail = restarted.get(f"/api/v1/backtests/{run_id}").json()["data"]
        assert detail["status"] == "failed"
        assert detail["error"] == "服务重启中断，请重新运行"
        assert detail["summary"] is None
        assert detail["navSeries"] is None
        assert detail["finishedAt"]
    listed = restarted.get("/api/v1/backtests").json()["data"]["items"]
    assert [item["status"] for item in listed] == ["failed", "failed"]
    # 再次启动幂等：已 failed 的记录不再改动
    assert backtest_store.recover_interrupted_runs(market_settings.meta_dir) == 0


# ---------------------------------------------------------------------------
# 并发上限
# ---------------------------------------------------------------------------


def test_concurrent_calculations_are_limited_to_two(market_settings, monkeypatch):
    client = make_client(market_settings)
    version_id = builtin_version_id(client)

    class ThreadExecutor:
        def __init__(self) -> None:
            self.threads: list[threading.Thread] = []
            self.submitted = 0
            self._lock = threading.Lock()
            self.all_submitted = threading.Event()

        def __call__(self, job) -> None:
            with self._lock:
                self.submitted += 1
                if self.submitted == 3:
                    self.all_submitted.set()
            thread = threading.Thread(target=job, daemon=True)
            self.threads.append(thread)
            thread.start()

    executor = ThreadExecutor()
    backtest_service.set_executor(executor)
    real = analytics.run_with_analysis
    state = {"active": 0, "max": 0, "started": 0, "finished": 0}
    lock = threading.Lock()
    gate = threading.Event()
    reached_two = threading.Event()

    def slow(*args, **kwargs):
        with lock:
            state["active"] += 1
            state["started"] += 1
            state["max"] = max(state["max"], state["active"])
            if state["active"] == 2:
                reached_two.set()
        gate.wait(timeout=10)
        try:
            return real(*args, **kwargs)
        finally:
            with lock:
                state["active"] -= 1
                state["finished"] += 1

    monkeypatch.setattr(analytics, "run_with_analysis", slow)
    run_ids = []
    for _ in range(3):
        response = submit(client, version_id)
        assert response.status_code == 200
        run_ids.append(response.json()["data"]["runId"])

    assert executor.all_submitted.wait(timeout=10)
    assert reached_two.wait(timeout=10)
    # 只有 2 个任务进入计算；第 3 个在信号量外排队，DB 状态仍为 running
    time.sleep(0.2)
    with lock:
        assert state["started"] == 2
        assert state["active"] == 2
        assert state["max"] == 2
    for run_id in run_ids:
        assert client.get(f"/api/v1/backtests/{run_id}").json()["data"]["status"] == "running"

    gate.set()
    for thread in executor.threads:
        thread.join(timeout=20)
        assert not thread.is_alive()
    assert state["finished"] == 3
    assert state["max"] == 2
    for run_id in run_ids:
        detail = client.get(f"/api/v1/backtests/{run_id}").json()["data"]
        assert detail["status"] == "done"
        assert detail["navSeries"]


# ---------------------------------------------------------------------------
# 基准自动补拉与等权
# ---------------------------------------------------------------------------


def test_missing_local_index_is_fetched_in_chunks_then_used(market_settings, sync_executor):
    fetcher = SeriesIndexFetcher()
    client = make_client(market_settings, fetcher=fetcher)
    version_id = builtin_version_id(client)
    index_store = IndexStore(market_settings.index_parquet_dir)
    assert not index_store.path("sh.000300").is_file()

    response = client.post(
        "/api/v1/backtests",
        json={"strategyVersionId": version_id, "startDate": "2016-01-01", "endDate": RUN_END},
    )

    assert response.status_code == 200, response.text
    run_id = response.json()["data"]["runId"]
    detail = client.get(f"/api/v1/backtests/{run_id}").json()["data"]
    assert detail["status"] == "done"
    assert detail["benchmark"] == "sh.000300"
    # 从 startDate 前 30 个自然日补拉到 endDate，按 ≤5 年分段，只拉单只指数
    assert fetcher.calls == [
        ("sh.000300", "2015-12-02", "2019-12-31"),
        ("sh.000300", "2020-01-01", RUN_END),
    ]
    for code, chunk_start, chunk_end in fetcher.calls:
        assert code == "sh.000300"
        assert (date.fromisoformat(chunk_end) - date.fromisoformat(chunk_start)).days <= 5 * 366
    assert index_store.path("sh.000300").is_file()

    boundaries = detail["boundaries"]
    assert boundaries["benchmarkMissing"] is False
    assert boundaries["benchmarkMissingReason"] is None
    assert boundaries["benchmarkNote"] == INDEX_NOTE
    summary = detail["summary"]
    assert summary["benchmarkNav"] is not None
    assert summary["full"]["benchmarkReturn"] is not None
    assert summary["full"]["excessReturn"] is not None
    nav = detail["navSeries"]
    assert all(point["benchmarkNav"] is not None for point in nav)
    assert nav[0]["benchmarkNav"] == pytest.approx(1.0)


def test_existing_local_index_is_reused_without_fetch(market_settings, sync_executor):
    index_dates = weekday_dates("2020-05-01", RUN_END)
    rows = []
    for index, day in enumerate(index_dates):
        close = 3500.0 + index
        rows.append(
            {
                "date": day,
                "code": "sh.000300",
                "open": close,
                "high": close,
                "low": close,
                "close": close,
                "preclose": close,
                "volume": 1e8,
                "amount": 1e11,
                "pctChg": 0.0,
            }
        )
    IndexStore(market_settings.index_parquet_dir).merge(
        "sh.000300", pd.DataFrame(rows, columns=INDEX_COLUMNS)
    )
    fetcher = SeriesIndexFetcher()
    client = make_client(market_settings, fetcher=fetcher)
    version_id = builtin_version_id(client)

    response = submit(client, version_id)

    assert response.status_code == 200, response.text
    detail = client.get(f"/api/v1/backtests/{response.json()['data']['runId']}").json()["data"]
    assert detail["status"] == "done"
    assert fetcher.calls == []
    assert detail["boundaries"]["benchmarkMissing"] is False
    first_day = next(day for day in index_dates if day >= RUN_START)
    expected_return = (3500.0 + index_dates.index(index_dates[-1])) / (
        3500.0 + index_dates.index(first_day)
    ) - 1
    assert detail["summary"]["full"]["benchmarkReturn"] == pytest.approx(expected_return)


def test_index_fetch_failure_still_completes_with_benchmark_missing(market_settings, sync_executor):
    fetcher = SeriesIndexFetcher(error="network down")
    client = make_client(market_settings, fetcher=fetcher)
    version_id = builtin_version_id(client)

    response = submit(client, version_id, includeGross=True)

    assert response.status_code == 200, response.text
    run_id = response.json()["data"]["runId"]
    detail = client.get(f"/api/v1/backtests/{run_id}").json()["data"]
    assert detail["status"] == "done"
    assert fetcher.calls  # 尝试过补拉
    boundaries = detail["boundaries"]
    assert boundaries["benchmarkMissing"] is True
    assert "network down" in boundaries["benchmarkMissingReason"]
    assert boundaries["benchmarkNote"] == INDEX_NOTE
    summary = detail["summary"]
    assert summary["benchmarkNav"] is None
    assert summary["full"]["benchmarkReturn"] is None
    assert summary["full"]["excessReturn"] is None
    assert summary["inSample"]["benchmarkReturn"] is None
    assert summary["outOfSample"]["benchmarkReturn"] is None
    assert all(point["benchmarkNav"] is None for point in detail["navSeries"])
    # 无成本对照与策略指标照常输出
    assert summary["gross"] is not None
    assert summary["full"]["totalReturn"] is not None
    assert detail["navSeries"][0]["grossNav"] is not None


# ---------------------------------------------------------------------------
# 换码合并与断档检测
# ---------------------------------------------------------------------------


def test_manual_alias_is_merged_and_reported_in_boundaries(local_settings, sync_executor):
    rows = market_rows(codes=("sz.302132", "sh.600000", "sh.600001"))
    alias_rows = [dict(row, code="sz.300114") for row in rows if row["code"] == "sz.302132"]
    write_market(local_settings, rows + alias_rows)
    client = make_client(local_settings)
    version_id = builtin_version_id(client)

    response = submit(client, version_id, benchmark="equal_weight")

    assert response.status_code == 200, response.text
    run_id = response.json()["data"]["runId"]
    detail = client.get(f"/api/v1/backtests/{run_id}").json()["data"]
    assert detail["status"] == "done"
    boundaries = detail["boundaries"]
    assert {"aliasCode": "sz.300114", "masterCode": "sz.302132"} in boundaries["mergedAliases"]
    assert boundaries["mergedClusterCount"] == 1
    orders = client.get(
        f"/api/v1/backtests/{run_id}/orders", params={"pageSize": 200}
    ).json()["data"]["items"]
    codes = {order["code"] for order in orders}
    assert "sz.300114" not in codes
    assert "sz.302132" in codes

    # 映射表已落库：后续回测不再全库重扫也能得到同一套合并结果
    conn = connect(local_settings.meta_dir)
    try:
        stored = {
            row["alias_code"]: row["master_code"]
            for row in conn.execute("SELECT alias_code, master_code FROM code_alias").fetchall()
        }
    finally:
        conn.close()
    assert stored["sz.300114"] == "sz.302132"


def test_suspected_gaps_flag_plain_gaps_but_skip_spring_festival(local_settings, sync_executor):
    spring = {f"2020-01-{day:02d}" for day in range(24, 32)} | {
        f"2020-02-{day:02d}" for day in range(1, 3)
    }
    plain = {f"2020-07-{day:02d}" for day in range(6, 18)}
    write_market(local_settings, market_rows(exclude=spring | plain))
    client = make_client(local_settings)
    version_id = builtin_version_id(client)

    response = submit(
        client,
        version_id,
        startDate="2020-01-02",
        endDate="2020-08-31",
        benchmark="equal_weight",
    )

    assert response.status_code == 200, response.text
    run_id = response.json()["data"]["runId"]
    detail = client.get(f"/api/v1/backtests/{run_id}").json()["data"]
    assert detail["status"] == "done"
    ranges = detail["boundaries"]["rangeAndGaps"]
    expected_days = [
        day
        for day in weekday_dates("2020-01-02", "2020-08-31")
        if day not in spring and day not in plain
    ]
    assert ranges["startDate"] == "2020-01-02"
    assert ranges["endDate"] == "2020-08-31"
    assert ranges["tradingDays"] == len(expected_days)
    # 春节窗口（1/23 → 2/3 间隔 11 天）不标记；7 月的非节假日断档被标记
    assert ranges["suspectedGaps"] == [{"fromDate": "2020-07-03", "toDate": "2020-07-20"}]
