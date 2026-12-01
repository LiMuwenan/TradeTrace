# -*- coding: utf-8 -*-
"""股票筛选 API：元数据、趋势运行、错误码与缓存。"""
from __future__ import annotations

from fastapi.testclient import TestClient

from app.factory import create_app
from app.services import screening
from app.storage.parquet_store import MarketDataError, ParquetStore
from app.storage.stock_names import StockNameCache
from factories import market_rows, write_market
CODE = "sh.600000"


class FakeProvider:
    def fetch_names(self) -> dict[str, str]:
        return {CODE: "浦发银行"}


def make_client(settings) -> TestClient:
    cache = StockNameCache(settings.meta_dir, FakeProvider())
    cache.refresh()
    return TestClient(create_app(settings, stock_names=cache))


def seed(settings) -> None:
    screening.clear_cache()
    rows = market_rows(CODE, [10.0] * 60 + [12.0], volumes=[1000.0] * 60 + [2000.0])
    write_market(settings, rows)


def test_metadata_lists_five_presets(local_settings):
    response = make_client(local_settings).get("/api/v1/screenings")

    assert response.status_code == 200
    items = response.json()["data"]["items"]
    assert [item["id"] for item in items] == [
        "trend",
        "oversold",
        "volume",
        "value",
        "ma_touch",
    ]
    assert items[0]["defaults"] == {"n": 60}
    assert items[0]["params"][0]["options"] == [20, 60]
    assert items[1]["defaults"] == {"n": 20, "threshold": 15}
    assert items[2]["defaults"] == {"k": 2.5}
    assert items[3]["defaults"] == {"pct": 20}
    assert items[4]["defaults"] == {"window": 20, "side": "any"}
    assert [param["name"] for param in items[4]["params"]] == ["window", "side"]
    assert items[4]["params"][0]["options"] == [5, 20, 60]
    assert items[4]["params"][1]["options"] == ["any", "up", "down"]


def test_trend_run_returns_items_with_names(local_settings):
    seed(local_settings)
    client = make_client(local_settings)

    response = client.get("/api/v1/screenings/trend", params={"n": 60})

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["tradeDate"]
    assert data["preset"] == {"id": "trend", "label": "趋势突破"}
    assert data["params"] == {"n": 60}
    assert data["ranking"]["metric"] == "breakoutPct"
    assert data["universeCount"] == 1
    assert data["total"] == 1
    assert data["returned"] == 1
    assert data["truncated"] is False
    assert data["items"][0]["code"] == CODE
    assert data["items"][0]["name"] == "浦发银行"
    assert data["items"][0]["evidence"] == "60 日新高 +20.0%，量比 2.0"


def test_oversold_run_and_threshold_validation(local_settings):
    screening.clear_cache()
    base = [100.0] * 60
    write_market(
        local_settings,
        market_rows(CODE, base + [80.0], opens=base + [79.0], pct_chgs=[0.0] * 60 + [2.0]),
    )
    client = make_client(local_settings)

    response = client.get(
        "/api/v1/screenings/oversold", params={"n": 20, "threshold": 15}
    )

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["params"] == {"n": 20, "threshold": 15}
    assert data["items"][0]["evidence"] == "20 日回撤 20.0%，今日 +2.0%"

    assert client.get(
        "/api/v1/screenings/oversold", params={"n": 20, "threshold": 9}
    ).status_code == 400
    assert client.get(
        "/api/v1/screenings/oversold", params={"n": 30, "threshold": 15}
    ).status_code == 400


def test_volume_run_and_k_validation(local_settings):
    screening.clear_cache()
    base = [20.0] * 60
    write_market(
        local_settings,
        market_rows(
            CODE,
            base + [10.0],
            opens=base + [9.8],
            volumes=[1000.0] * 60 + [3000.0],
            turns=[1.0] * 60 + [3.0],
            pct_chgs=[0.0] * 60 + [2.0],
        ),
    )
    client = make_client(local_settings)

    response = client.get("/api/v1/screenings/volume", params={"k": 2.5})

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["params"] == {"k": 2.5}
    assert data["items"][0]["evidence"] == "量比 3.0，换手 3.0%"

    assert client.get(
        "/api/v1/screenings/volume", params={"k": 2.2}
    ).status_code == 400


def test_value_run_and_pct_validation(local_settings):
    screening.clear_cache()
    write_market(
        local_settings,
        market_rows(
            CODE,
            [10.0] * 60,
            volumes=[10000.0] * 60,
            turns=[1.0] * 60,
            pe_ttms=[5.0] * 60,
        ),
    )
    client = make_client(local_settings)

    response = client.get("/api/v1/screenings/value", params={"pct": 20})

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["params"] == {"pct": 20}
    assert data["items"][0]["evidence"] == "E/P 20.0%，PE 5.0"

    assert client.get(
        "/api/v1/screenings/value", params={"pct": 25}
    ).status_code == 400


def test_bad_n_is_400(local_settings):
    seed(local_settings)
    client = make_client(local_settings)

    response = client.get("/api/v1/screenings/trend", params={"n": 30})

    assert response.status_code == 400
    assert response.json() == {"code": 400, "message": "时间窗应为 20 或 60"}


def test_non_numeric_n_is_400(local_settings):
    seed(local_settings)
    response = make_client(local_settings).get("/api/v1/screenings/trend", params={"n": "abc"})

    assert response.status_code == 400


def test_unknown_preset_is_404(local_settings):
    response = make_client(local_settings).get("/api/v1/screenings/momentum")

    assert response.status_code == 404
    assert response.json()["code"] == 404


def test_empty_market_is_404(local_settings):
    screening.clear_cache()
    response = make_client(local_settings).get("/api/v1/screenings/trend")

    assert response.status_code == 404


def test_market_read_error_is_503(local_settings, monkeypatch):
    seed(local_settings)

    def boom(self, end_date, lookback):
        raise MarketDataError("broken")

    monkeypatch.setattr(ParquetStore, "window_frame", boom)
    response = make_client(local_settings).get("/api/v1/screenings/trend")

    assert response.status_code == 503


def test_unexpected_error_is_500(local_settings, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("unexpected")

    monkeypatch.setattr(screening, "run_preset", boom)
    client = TestClient(create_app(local_settings), raise_server_exceptions=False)

    response = client.get("/api/v1/screenings/trend")

    assert response.status_code == 500


def test_cache_reuses_same_params_and_recomputes_for_new_n(local_settings, monkeypatch):
    seed(local_settings)
    calls: list[int] = []
    original = screening._run_trend

    def counting(store, trade_date, n):
        calls.append(n)
        return original(store, trade_date, n)

    monkeypatch.setattr(screening, "_run_trend", counting)
    client = make_client(local_settings)

    assert client.get("/api/v1/screenings/trend", params={"n": 60}).status_code == 200
    assert client.get("/api/v1/screenings/trend", params={"n": 60}).status_code == 200
    assert calls == [60]

    assert client.get("/api/v1/screenings/trend", params={"n": 20}).status_code == 200
    assert calls == [60, 20]


def test_ma_touch_run_and_param_validation(local_settings):
    screening.clear_cache()
    write_market(
        local_settings,
        market_rows(
            CODE,
            [10.0] * 60 + [10.5],
            opens=[10.0] * 60 + [9.5],
            highs=[10.0] * 60 + [10.5],
            lows=[10.0] * 60 + [9.4],
        ),
    )
    client = make_client(local_settings)

    response = client.get(
        "/api/v1/screenings/ma_touch", params={"window": 5, "side": "up"}
    )

    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["params"] == {"window": 5, "side": "up"}
    assert data["items"][0]["ma"] == 10.1
    assert data["items"][0]["touchType"] == "cross_up"
    assert data["items"][0]["evidence"] == "MA5 上穿，收盘 +4.0%"

    down = client.get("/api/v1/screenings/ma_touch", params={"window": 5, "side": "down"})
    assert down.json()["data"]["total"] == 0

    assert client.get(
        "/api/v1/screenings/ma_touch", params={"window": 10}
    ).status_code == 400
    bad_side = client.get(
        "/api/v1/screenings/ma_touch", params={"window": 20, "side": "sideways"}
    )
    assert bad_side.status_code == 400
    assert bad_side.json() == {"code": 400, "message": "方向应为 任一 或 上穿 或 下穿"}
