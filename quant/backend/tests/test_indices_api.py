# -*- coding: utf-8 -*-
"""指数清单只读接口：回测页基准下拉从真实指数目录取候选项（08 号票）。

只验证外部行为：种子清单返回 8 条且含沪深300；自定义目录文件以文件为准、不合并种子。
"""
from __future__ import annotations

from fastapi.testclient import TestClient

from app.factory import create_app
from app.storage.index_catalog import SEED_INDICES, save_catalog
from app.storage.stock_names import StockNameCache


class FakeProvider:
    def fetch_names(self) -> dict[str, str]:
        return {}


def make_client(settings) -> TestClient:
    cache = StockNameCache(settings.meta_dir, FakeProvider())
    cache.refresh()
    return TestClient(create_app(settings, stock_names=cache))


def test_indices_returns_seed_catalog(local_settings):
    client = make_client(local_settings)

    response = client.get("/api/v1/indices")

    assert response.status_code == 200
    body = response.json()
    assert body["code"] == 0
    assert body["message"] == "ok"
    items = body["data"]["items"]
    assert len(items) == len(SEED_INDICES)
    assert {"code": "sh.000300", "name": "沪深300"} in items
    for item in items:
        assert set(item) == {"code", "name"}


def test_indices_prefers_custom_catalog_file(local_settings):
    save_catalog(local_settings.meta_dir, {"sh.000300": "沪深300", "sh.000016": "上证50"})
    client = make_client(local_settings)

    items = client.get("/api/v1/indices").json()["data"]["items"]

    assert items == [
        {"code": "sh.000016", "name": "上证50"},
        {"code": "sh.000300", "name": "沪深300"},
    ]
