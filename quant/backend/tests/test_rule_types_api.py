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
from app.services.signals import MA_RULE_TYPES
from app.storage.meta_db import RULE_TYPES, THRESHOLD_RULE_TYPES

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

# 判定式的比较方向必须与 signals.signal_at 的分支一致
DIRECTION = {
    "breakout": ">",
    "oversold": "≥",
    "volume_surge": "≥",
    "volume_shrink": "≤",
}

FORBIDDEN_WORDS = ("最强", "稳赚", "必涨", "保底", "无风险", "高胜率")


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
        assert window["min"] == 2  # rule_store 的校验下限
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


def test_how_matches_signal_direction(items):
    by_type = {item["type"]: item for item in items}
    for rule_type, operator in DIRECTION.items():
        assert operator in by_type[rule_type]["how"], (
            f"{rule_type} 的判定式缺少 {operator}，与 signals.signal_at 的比较方向不一致"
        )
    assert "上穿" in by_type["ma_cross"]["how"] and "下穿" in by_type["ma_cross"]["how"]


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
