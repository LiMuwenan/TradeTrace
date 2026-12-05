# -*- coding: utf-8 -*-
"""术语表接口（01 号票）：字段完整性、锚点稳定、术语无死链。

术语正文是规则/筛选说明的最终落点，所以这里断言的不只是「接口能返回」，
还包括：每条都要有「不是…」的反例、锚点是稳定英文 slug、related 只能指向本表已有的词。

禁用词等跨来源的一致性约束在 `test_metadata_integrity.py`（07 号票），本文件不重复维护词表。
"""
from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient

from app.factory import create_app

# PRD 第三节要求覆盖的 12 个术语；少一个，说明面板就无处可链
REQUIRED_TERMS = {
    "规则",
    "预警",
    "边沿触发",
    "筛选",
    "硬过滤",
    "量比",
    "回撤",
    "E/P",
    "后复权价",
    "分位",
    "均线到线",
    "命中",
    # 行业维度（02 / 05 号票）新增：页面出现「行业 PE 百分位 12」时要有地方可点
    "百分位",
    "行业 PE 百分位",
    "亏损股",
}

# 锚点一旦发布就是外部链接的一部分，中文名可改、锚点不可改，这里钉住几个关键锚点
PINNED_ANCHORS = {
    "量比": "volume-ratio",
    "硬过滤": "hard-filter",
    "后复权价": "back-adjusted-price",
    "均线到线": "ma-touch",
    "百分位": "percentile",
    "行业 PE 百分位": "industry-pe-percentile",
    "亏损股": "loss-making-stock",
}

GROUPS = ("判定类", "数据口径类", "流程类")

SLUG = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")

MAX_DEFINITION_CHARS = 120


@pytest.fixture
def items(local_settings) -> list[dict]:
    response = TestClient(create_app(local_settings)).get("/api/v1/glossary")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["code"] == 0
    return body["data"]["items"]


def test_covers_required_terms(items):
    terms = {item["term"] for item in items}
    assert REQUIRED_TERMS <= terms


def test_has_enough_entries(items):
    assert len(items) >= 10


def test_every_item_has_renderable_fields(items):
    for item in items:
        assert set(item) >= {"term", "definition", "related", "anchor", "group"}
        assert item["term"].strip()
        assert item["group"] in GROUPS
        definition = item["definition"].strip()
        assert definition, f"{item['term']} 缺定义"
        assert len(definition) <= MAX_DEFINITION_CHARS, f"{item['term']} 定义超过 {MAX_DEFINITION_CHARS} 字"
        # 术语表的价值在半句反例上：只说「是什么」会让人按字面猜
        assert "不是" in definition, f"{item['term']} 缺少「不是…」反例"
        assert isinstance(item["related"], list)
        assert all(isinstance(term, str) and term.strip() for term in item["related"])


def test_anchors_are_stable_slugs(items):
    anchors = [item["anchor"] for item in items]
    for item in items:
        assert SLUG.match(item["anchor"]), f"{item['term']} 的锚点不是英文 slug：{item['anchor']}"
    assert len(anchors) == len(set(anchors))
    terms = {item["term"]: item["anchor"] for item in items}
    for term, anchor in PINNED_ANCHORS.items():
        assert terms.get(term) == anchor


def test_related_terms_exist(items):
    terms = {item["term"] for item in items}
    for item in items:
        for related in item["related"]:
            assert related in terms, f"{item['term']} 指向了不存在的术语：{related}"
            assert related != item["term"], f"{item['term']} 不应指向自己"


def test_all_three_groups_present(items):
    groups = [item["group"] for item in items]
    assert set(groups) == set(GROUPS)



def test_quantile_and_percentile_point_at_each_other(items):
    """「分位」是截断线、「百分位」是位次：两个词被混用过，读任一条都要能看到另一条。"""
    related = {item["term"]: set(item["related"]) for item in items}
    assert "百分位" in related["分位"]
    assert "分位" in related["百分位"]


def test_percentile_terms_say_what_they_are_not(items):
    definitions = {item["term"]: item["definition"] for item in items}

    assert "历史分位" in definitions["百分位"]
    assert "全市场排名" in definitions["百分位"]
    # 亏损股不是 ST、也不是缺数据：三个概念各自独立
    assert "ST" in definitions["亏损股"]
    assert "缺数据" in definitions["亏损股"]
    assert "PB" in definitions["亏损股"]
    # 行业内百分位有自己的样本门槛，不能读成「取最便宜的两成」
    assert "20 只" in definitions["行业 PE 百分位"]
