# -*- coding: utf-8 -*-
"""均线位置接口（01 票）：响应包装、错误码、单只路径与自选范围。"""
from __future__ import annotations

from fastapi.testclient import TestClient

from app.factory import create_app
from app.services import ma_position
from app.storage.parquet_store import MarketDataError, ParquetStore
from app.storage.stock_names import StockNameCache
from app.storage.watchlist_store import WatchlistEntry, upsert_entry
from factories import market_rows, write_market

CODE = "sh.600000"


class FakeProvider:
    def fetch_names(self) -> dict[str, str]:
        return {CODE: "浦发银行"}


def make_client(settings) -> TestClient:
    cache = StockNameCache(settings.meta_dir, FakeProvider())
    cache.refresh()
    return TestClient(create_app(settings, stock_names=cache))


def seed(settings, codes: list[str] | None = None) -> None:
    ma_position.clear_cache()
    rows: list[dict] = []
    for code in codes or [CODE]:
        rows += market_rows(code, [10.0] * 60 + [12.0])
    write_market(settings, rows)


def watch(settings, code: str, kind: str = "stock") -> None:
    upsert_entry(
        settings.meta_dir,
        WatchlistEntry(code=code, name="", added_at="2026-01-01T00:00:00+08:00", kind=kind),
    )


def test_code_path_works_for_a_stock_outside_the_watchlist(local_settings):
    seed(local_settings)
    response = make_client(local_settings).get("/api/v1/ma-positions", params={"code": CODE})

    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["code"] == 0
    assert payload["message"] == "ok"
    data = payload["data"]
    assert data["tradeDate"] == "2026-03-30"
    assert data["touched"] == [CODE]
    item = data["items"][0]
    assert item["code"] == CODE
    assert item["name"] == "浦发银行"
    assert item["close"] == 12.0
    assert item["alignment"] == "bull"
    assert [row["window"] for row in item["mas"]] == [5, 20, 60]
    assert set(item["mas"][0]) == {
        "window",
        "ma",
        "deviationPct",
        "closeSide",
        "touchType",
        "deltaPp",
        "streakDays",
        "why",
    }


def test_missing_name_is_empty_string_not_invented(local_settings):
    seed(local_settings, ["sz.000001"])

    data = make_client(local_settings).get(
        "/api/v1/ma-positions", params={"code": "sz.000001"}
    ).json()["data"]

    assert data["items"][0]["name"] == ""


def test_without_code_only_watchlist_stocks_are_read(local_settings):
    seed(local_settings, [CODE, "sz.000001", "sh.000001"])
    watch(local_settings, CODE)
    watch(local_settings, "sh.000001", kind="index")

    data = make_client(local_settings).get("/api/v1/ma-positions").json()["data"]

    assert [item["code"] for item in data["items"]] == [CODE]


def test_empty_watchlist_returns_200_with_no_items(local_settings):
    """页面要据此显示「去添加自选」：空自选不是错误，不能掉进「当日无行情」那条错误分支。"""
    seed(local_settings)

    response = make_client(local_settings).get("/api/v1/ma-positions")

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["items"] == []
    assert data["touched"] == []
    assert data["tradeDate"] == "2026-03-30"


def test_watchlist_with_only_index_entries_yields_no_items(local_settings):
    """指数不进这张表：自选里只有指数时同样是 200 + 空列表，不是错误也不是 404。"""
    seed(local_settings, [CODE, "sh.000001"])
    watch(local_settings, "sh.000001", kind="index")

    response = make_client(local_settings).get("/api/v1/ma-positions")

    assert response.status_code == 200, response.text
    assert response.json()["data"]["items"] == []


def test_same_trade_date_gives_identical_result(local_settings):
    seed(local_settings)
    client = make_client(local_settings)

    first = client.get("/api/v1/ma-positions", params={"code": CODE}).json()
    second = client.get("/api/v1/ma-positions", params={"code": CODE}).json()

    assert first == second


def test_empty_market_is_404(local_settings):
    ma_position.clear_cache()
    response = make_client(local_settings).get("/api/v1/ma-positions", params={"code": CODE})

    assert response.status_code == 404
    assert response.json() == {"code": 404, "message": "该交易日没有行情数据"}


def test_date_without_data_is_404(local_settings):
    seed(local_settings)

    response = make_client(local_settings).get(
        "/api/v1/ma-positions", params={"code": CODE, "date": "2020-01-02"}
    )

    assert response.status_code == 404


def test_malformed_date_is_400(local_settings):
    seed(local_settings)

    response = make_client(local_settings).get("/api/v1/ma-positions", params={"date": "2026/03/30"})

    assert response.status_code == 400
    assert response.json()["message"] == "日期格式应为 YYYY-MM-DD"


def test_malformed_code_is_400(local_settings):
    seed(local_settings)

    response = make_client(local_settings).get("/api/v1/ma-positions", params={"code": "abc"})

    assert response.status_code == 400
    assert response.json()["message"] == "标的代码格式应为 sh.600000 / sz.000001"


def test_market_read_error_is_503(local_settings, monkeypatch):
    seed(local_settings)

    def boom(self, end_date, lookback):
        raise MarketDataError("broken")

    monkeypatch.setattr(ParquetStore, "window_frame", boom)
    response = make_client(local_settings).get("/api/v1/ma-positions", params={"code": CODE})

    assert response.status_code == 503


def test_suspended_stock_with_code_returns_empty_items_not_404(local_settings):
    """个股详情卡片「当日无读数」的空态必须可达。

    停牌股走 `code` 路径是 200 + 空列表；404 只留给「该交易日库内没有行情」。
    否则前端只会落到错误分支，卡片里那条空态就是死代码。
    """
    ma_position.clear_cache()
    write_market(local_settings, market_rows(CODE, [10.0] * 61, tradestatus=[1] * 60 + [0]))

    response = make_client(local_settings).get("/api/v1/ma-positions", params={"code": CODE})

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["items"] == []
    assert data["tradeDate"] == "2026-03-30"


def test_suspended_stock_with_code_returns_empty_items_not_404(local_settings):
    """个股详情卡片「当日无读数」的空态必须可达。

    停牌股走 `code` 路径是 200 + 空列表；404 只留给「该交易日库内没有行情」。
    否则前端只会落到错误分支，卡片里那条空态就是死代码。
    """
    ma_position.clear_cache()
    write_market(local_settings, market_rows(CODE, [10.0] * 61, tradestatus=[1] * 60 + [0]))

    response = make_client(local_settings).get("/api/v1/ma-positions", params={"code": CODE})

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["items"] == []
    assert data["tradeDate"] == "2026-03-30"
