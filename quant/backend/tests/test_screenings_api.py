# -*- coding: utf-8 -*-
"""股票筛选 API：元数据、趋势运行、错误码与缓存。"""
from __future__ import annotations

from fastapi.testclient import TestClient

from app.factory import create_app
from app.services import screening
from app.services.screening import TOUCH_LABELS
from app.services.signals import TOUCH_CROSS_DOWN, TOUCH_CROSS_UP, TOUCH_DOWN, TOUCH_UP
from app.storage.parquet_store import MarketDataError, ParquetStore
from app.storage.stock_names import StockNameCache
from factories import market_rows, write_market
CODE = "sh.600000"

EXPLAIN_FIELDS = {"conditions", "filters", "ranking", "notFor", "caveats"}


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
    assert items[3]["defaults"] == {"pct": 20, "scope": "market"}
    # 低估值两个参数的顺序是契约：`pct` 的标签按 scope 变（前 N% / 百分位上限），
    # 页面按数组顺序出控件，范围必须排在分位之前，否则读起来是「先有阈值再选范围」
    assert [param["name"] for param in items[3]["params"]] == ["scope", "pct"]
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
    # 明细随列表一起下发：展开不重新请求接口（06 号票）
    assert [row["label"] for row in data["items"][0]["why"]] == [
        "后复权收盘 vs 前 60 日最高",
        "突破幅度",
        "量比",
        "成交额",
        "换手率",
        "涨跌停",
        "除权日",
    ]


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
    assert data["params"] == {"pct": 20, "scope": "market"}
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


# --- 方案说明元数据（04 号票）-----------------------------------------------
#
# 说明面板是用户判断「这套条件是不是我要的」的唯一依据，所以这些测试不只断言字段
# 存在，还断言说明里的数字与判定代码同源：硬过滤引用常量，排序说明引用 MAX_ITEMS，
# 条件描述与各 `_run_*` 分支的实际门槛一一对应。


def _items(local_settings) -> list[dict]:
    response = make_client(local_settings).get("/api/v1/screenings")
    assert response.status_code == 200, response.text
    return response.json()["data"]["items"]


def _explain_by_id(local_settings) -> dict[str, dict]:
    return {item["id"]: item["explain"] for item in _items(local_settings)}


def test_every_preset_exposes_complete_explain(local_settings):
    items = _items(local_settings)

    assert len(items) == 5
    for item in items:
        explain = item["explain"]
        assert EXPLAIN_FIELDS <= set(explain), f"{item['id']} 缺字段：{EXPLAIN_FIELDS - set(explain)}"
        assert 2 <= len(explain["conditions"]) <= 5, f"{item['id']} 的条件应为 2–5 条"
        assert all(text.strip() for text in explain["conditions"]), f"{item['id']} 有空条件"
        assert 1 <= len(explain["caveats"]) <= 3, f"{item['id']} 的 caveats 应为 1–3 条"
        assert all(text.strip() for text in explain["caveats"]), f"{item['id']} 有空注意事项"
        assert explain["ranking"].strip(), f"{item['id']} 没写排序与截断"
        assert explain["notFor"].strip(), f"{item['id']} 的 notFor 为空"


def test_hard_filters_are_shared_and_cite_constants(local_settings):
    # 五项硬过滤缺一不可，且数值必须来自 screening 的常量：改阈值后说明自动跟着变
    expected = [
        str(screening.MIN_BARS),
        f"{screening.MIN_AMOUNT / 10_000:.0f}",
        f"{screening.MIN_CLOSE:g}",
    ]
    filters = [tuple(explain["filters"]) for explain in _explain_by_id(local_settings).values()]

    assert len(set(filters)) == 1, "五套方案的前置过滤应共用同一份"
    joined = " ".join(filters[0])
    assert len(filters[0]) == 5
    for fragment in expected:
        assert fragment in joined, f"硬过滤里没写常量 {fragment}"
    for word in ("ST", "停牌"):
        assert word in joined


def test_ranking_describes_truncation_by_max_items(local_settings):
    for preset_id, explain in _explain_by_id(local_settings).items():
        assert str(screening.MAX_ITEMS) in explain["ranking"], f"{preset_id} 的排序说明没提截断"


def test_conditions_match_the_actual_branches(local_settings):
    explain = _explain_by_id(local_settings)
    text = {key: " ".join(value["conditions"]) for key, value in explain.items()}

    # 趋势突破：只用收盘价比前 N 日最高收盘，外加量比 ≥ 1.0 排除无量突破
    assert "收盘" in text["trend"] and "不含当日" in text["trend"]
    assert "量比" in text["trend"] and "1.0" in text["trend"]

    # 超跌反弹：止跌确认（涨跌幅 > 0、收阳线）是筛选专属条件
    assert "涨跌幅" in text["oversold"] and "止跌" in text["oversold"]

    # 放量异动：位置取近 20 日区间下 30%，剔除涨跌停与除权
    assert f"{screening.VOLUME_WINDOW}" in text["volume"]
    assert f"{screening.VOLUME_MAX_POSITION * 100:.0f}%" in text["volume"]
    assert f"{screening.VOLUME_MIN_TURN:.1f}%" in text["volume"]
    assert "涨跌停" in text["volume"] and "除权" in text["volume"]

    # 低估值：PE ≥ 3、剔除最小 30% 市值、E/P 取前 20%
    assert "PE" in text["value"] and f"{screening.VALUE_MIN_PE:g}" in text["value"]
    assert f"{screening.VALUE_SHELL_QUANTILE * 100:.0f}%" in text["value"]
    assert f"{screening.VALUE_DEFAULT_PCT}%" in text["value"]

    # 均线到线：四种方向都用 GLOSSARY 的用词，且明说不设阈值
    for touch in (TOUCH_CROSS_UP, TOUCH_CROSS_DOWN, TOUCH_UP, TOUCH_DOWN):
        assert TOUCH_LABELS[touch] in text["ma_touch"]
    # 说明里要出现术语原名，前端 `GlossaryText` 才能把「均线到线」链到 /glossary#ma-touch
    assert "均线到线" in text["ma_touch"]
    assert any("不设阈值" in caveat for caveat in explain["ma_touch"]["caveats"])


def test_cautions_required_by_spec(local_settings):
    explain = _explain_by_id(local_settings)

    assert "无行业分类" in explain["value"]["notFor"]
    assert any("关注度雷达" in caveat for caveat in explain["volume"]["caveats"])


def test_explain_is_a_copy_per_request(local_settings):
    client = make_client(local_settings)

    first = client.get("/api/v1/screenings").json()["data"]["items"]
    first[0]["explain"]["conditions"].append("被调用方改掉的文案")
    second = client.get("/api/v1/screenings").json()["data"]["items"]

    assert "被调用方改掉的文案" not in second[0]["explain"]["conditions"]


def test_value_pct_default_is_single_sourced(local_settings):
    # 分位默认值同时出现在 params.default、defaults.pct 与说明文案里，
    # 三者必须同源，否则改默认值会让说明与下拉对不上
    value = next(item for item in _items(local_settings) if item["id"] == "value")
    pct_param = next(param for param in value["params"] if param["name"] == "pct")

    assert value["defaults"]["pct"] == pct_param["default"] == screening.VALUE_DEFAULT_PCT
    assert pct_param["options"] == list(screening.VALUE_PCT_OPTIONS)
    assert f"放宽到 {screening.VALUE_PCT_OPTIONS[-1]}%" in " ".join(value["explain"]["conditions"])


def test_value_pct_default_is_single_sourced(local_settings):
    # 分位默认值同时出现在 params.default、defaults.pct 与说明文案里，
    # 三者必须同源，否则改默认值会让说明与下拉对不上
    value = next(item for item in _items(local_settings) if item["id"] == "value")
    pct_param = next(param for param in value["params"] if param["name"] == "pct")

    assert value["defaults"]["pct"] == pct_param["default"] == screening.VALUE_DEFAULT_PCT
    assert pct_param["options"] == list(screening.VALUE_PCT_OPTIONS)
    assert f"放宽到 {screening.VALUE_PCT_OPTIONS[-1]}%" in " ".join(value["explain"]["conditions"])
