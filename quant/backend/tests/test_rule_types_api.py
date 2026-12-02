# -*- coding: utf-8 -*-
"""规则类型说明接口（02 号票）：字段完整性、阈值口径与判定方向同源。

说明面板的文案是用户判断参数的唯一依据，所以这里不只断言「接口有返回」，
还断言它没有跟 `signals.py` / `rule_store.py` 的口径分家：无阈值类型必须是
`thresholdRole is null`，判定式的比较方向必须与求值分支一致。
"""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.factory import create_app
from app.services.signals import MA_RULE_TYPES, signal_at
from app.storage.meta_db import RULE_TYPES, THRESHOLD_RULE_TYPES
from app.storage.rule_store import MIN_WINDOW

FIELDS = {
    "type",
    "label",
    "what",
    "how",
    "windowRole",
    "thresholdRole",
    "params",
    "dataNeeded",
    "notFor",
    "caveats",
    "example",
}

PARAM_FIELDS = {"name", "label", "help", "unit", "min", "max", "step", "default"}

FORBIDDEN_WORDS = ("最强", "稳赚", "必涨", "保底", "无风险", "高胜率")


class _Rule:
    """signal_at 只依赖 type / window / threshold 三个字段。"""

    def __init__(self, type: str, window: int, threshold: float | None = None) -> None:
        self.type = type
        self.window = window
        self.threshold = threshold


def _bars(closes: list[float], volumes: list[float] | None = None) -> list[dict]:
    volumes = volumes or [100.0] * len(closes)
    return [
        {"adjClose": close, "volume": volume, "tradestatus": 1}
        for close, volume in zip(closes, volumes)
    ]


@pytest.fixture
def items(local_settings) -> list[dict]:
    response = TestClient(create_app(local_settings)).get("/api/v1/rules/types")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["code"] == 0
    return body["data"]["items"]


def test_returns_every_rule_type(items):
    assert [item["type"] for item in items] == list(RULE_TYPES)


def test_every_item_has_complete_fields(items):
    for item in items:
        assert FIELDS <= set(item), f"{item['type']} 缺字段：{FIELDS - set(item)}"
        for field in ("label", "what", "how", "windowRole", "dataNeeded", "notFor"):
            assert isinstance(item[field], str) and item[field].strip(), f"{item['type']} 的 {field} 为空"
        assert len(item["what"]) <= 24, f"{item['type']} 的 what 超过 24 字"
        assert len(item["how"]) <= 60, f"{item['type']} 的 how 超过 60 字"
        assert 1 <= len(item["caveats"]) <= 3, f"{item['type']} 的 caveats 应为 1–3 条"
        assert all(str(text).strip() for text in item["caveats"])
        assert item["example"]["text"].strip()


def test_threshold_role_matches_validation(items):
    # 阈值有无必须与 rule_store 的校验口径一致，否则表单会让用户填一个后端会丢掉的字段
    for item in items:
        if item["type"] in THRESHOLD_RULE_TYPES:
            assert isinstance(item["thresholdRole"], str) and item["thresholdRole"].strip(), (
                f"{item['type']} 需要阈值，thresholdRole 不能为空"
            )
            assert any(param["name"] == "threshold" for param in item["params"])
        else:
            assert item["thresholdRole"] is None, f"{item['type']} 没有阈值，thresholdRole 应为 null"
            assert all(param["name"] != "threshold" for param in item["params"])


def test_params_declare_usable_bounds(items):
    for item in items:
        assert item["params"], f"{item['type']} 没有参数说明"
        for param in item["params"]:
            assert PARAM_FIELDS <= set(param), f"{item['type']} 的参数缺字段：{PARAM_FIELDS - set(param)}"
            assert param["label"].strip() and param["help"].strip()
            assert param["step"] > 0
            assert param["default"] is not None
            if param["min"] is not None:
                assert param["default"] >= param["min"]
            if param["max"] is not None:
                assert param["default"] <= param["max"]
        window = next(param for param in item["params"] if param["name"] == "window")
        assert window["min"] == MIN_WINDOW  # 与 rule_store.validate_rule 的下限同源
        assert isinstance(window["default"], int)


def test_window_role_says_whether_today_counts(items):
    for item in items:
        role = item["windowRole"]
        assert "含当日" in role or "不含当日" in role, f"{item['type']} 没说清时间窗含不含当日"
        # 均线类窗口含当日，其余都是「前 N 日」口径（signals.first_index 的差异就在这里）
        if item["type"] in MA_RULE_TYPES:
            assert "含当日" in role and "不含当日" not in role
        else:
            assert "不含当日" in role


def test_breakout_needs_n_plus_one_and_compares_strictly():
    rule = _Rule("breakout", 3)
    equal = _bars([10, 10, 10, 10])
    # 前 N 日 + 当日才够判定，所以第一根可判定的是下标 N
    assert signal_at(rule, equal, 2) is None
    assert signal_at(rule, equal, 3).satisfied is False  # 等于最高不算突破
    assert signal_at(rule, _bars([10, 10, 10, 11]), 3).satisfied is True


def test_oversold_threshold_is_inclusive_percentage():
    at_threshold = _Rule("oversold", 3, 50.0)
    assert signal_at(at_threshold, _bars([10, 10, 10, 5]), 3).satisfied is True  # 恰好 50% 算超跌
    above_threshold = _Rule("oversold", 3, 50.1)
    assert signal_at(above_threshold, _bars([10, 10, 10, 5]), 3).satisfied is False


def test_volume_thresholds_are_inclusive_and_use_raw_volume():
    surge = _Rule("volume_surge", 3, 1.5)
    assert signal_at(surge, _bars([10, 10, 10, 10], [100, 100, 100, 150]), 3).satisfied is True
    shrink = _Rule("volume_shrink", 3, 0.5)
    assert signal_at(shrink, _bars([10, 10, 10, 10], [100, 100, 100, 50]), 3).satisfied is True


def test_ma_cross_window_includes_today_and_compares_strictly():
    rule = _Rule("ma_cross", 2)
    assert signal_at(rule, _bars([10, 10, 10]), 1) is not None  # 均线含当日，N 根就够
    assert signal_at(rule, _bars([10, 10, 10]), 2).satisfied is False  # 收盘等于均线不满足
    assert signal_at(rule, _bars([10, 10, 12]), 2).satisfied is True


def test_how_matches_signal_direction(items):
    by_type = {item["type"]: item for item in items}
    # 比较方向与上面 signal_at 的边界行为一一对应：突破/均线严格大于，其余为含等号
    for rule_type in ("breakout", "ma_cross"):
        assert ">" in by_type[rule_type]["how"], f"{rule_type} 的判定式缺少严格大于"
    assert "≥" in by_type["oversold"]["how"]
    assert "≥" in by_type["volume_surge"]["how"]
    assert "≤" in by_type["volume_shrink"]["how"]
    # 下穿在求值里只产生 exit，不产生新预警，说明必须讲清
    assert any("下穿" in caveat for caveat in by_type["ma_cross"]["caveats"]), (
        "均线穿越的注意事项要说明下穿只解除触发态、不产生新的预警"
    )


def test_examples_are_labelled_and_fictional(items):
    for item in items:
        text = item["example"]["text"]
        assert text.startswith("示例数据"), f"{item['type']} 的示例没有标注「示例数据」"
        assert "元" in text or "手" in text, f"{item['type']} 的示例缺少数值"


def test_no_absolute_wording(items):
    for item in items:
        blob = "".join(
            [item["what"], item["how"], item["windowRole"], item["thresholdRole"] or "",
             item["dataNeeded"], item["notFor"], *item["caveats"], item["example"]["text"]]
        )
        for word in FORBIDDEN_WORDS:
            assert word not in blob, f"{item['type']} 含禁用词：{word}"
