# -*- coding: utf-8 -*-
"""说明元数据完整性断言（07 号票）：说明文案不许腐化。

说明文案与判定代码分处两个文件，加规则类型、调筛选方案、改硬过滤阈值时人一定会忘；
这里把「忘了」变成红灯，并且每次失败都指明是哪一条（类型 / 方案 / 术语）的哪个字段，
而不是一句泛化的断言失败。

只读元数据：全部通过 TestClient 走接口，不写行情、不依赖真实数据、不覆盖埋点。
"""
from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient

from app.factory import create_app
from app.services import screening
from app.storage.meta_db import THRESHOLD_RULE_TYPES
from app.storage.stock_names import StockNameCache

RULE_TYPE_COUNT = 5
PRESET_COUNT = 5

# 绝对化与承诺收益的措辞：说明是给人看的判断依据，不允许出现
FORBIDDEN_WORDS = ("最强", "第一", "稳赚", "必涨", "保底", "无风险", "高胜率")

# 长度上限（字）：超过说明开始堆砌，用户读不完也就用不上
MAX_WHAT = 24
MAX_HOW = 60
MAX_CAVEAT = 120
MAX_DEFINITION = 120

# 票面点名的四个术语：说明里用到了，就必须能链到术语表
TERMS_MUST_BE_DEFINED = ("量比", "回撤", "后复权价", "边沿触发")

ANCHOR_PATTERN = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")

_EXPLAIN_RULE_FIELDS = ("what", "how", "windowRole", "dataNeeded", "notFor")


class FakeProvider:
    """只给名称字典占位，避免用例联网。"""

    def fetch_names(self) -> dict[str, str]:
        return {}


@pytest.fixture
def client(local_settings) -> TestClient:
    cache = StockNameCache(local_settings.meta_dir, FakeProvider())
    return TestClient(create_app(local_settings, stock_names=cache))


def _get(client: TestClient, path: str) -> dict:
    response = client.get(path)
    assert response.status_code == 200, f"{path} 返回 {response.status_code}：{response.text}"
    body = response.json()
    assert body["code"] == 0, f"{path} 业务码非 0：{body}"
    return body["data"]


def rule_types(client: TestClient) -> list[dict]:
    return _get(client, "/api/v1/rules/types")["items"]


def presets(client: TestClient) -> list[dict]:
    return _get(client, "/api/v1/screenings")["items"]


def glossary_items(client: TestClient) -> list[dict]:
    return _get(client, "/api/v1/glossary")["items"]


def _text_leaves(value: object, path: str) -> list[tuple[str, str]]:
    """把任意嵌套结构摊成 (路径, 文本) 列表，供禁用词与术语检索复用。"""
    if isinstance(value, str):
        return [(path, value)]
    if isinstance(value, dict):
        leaves: list[tuple[str, str]] = []
        for key, item in value.items():
            leaves.extend(_text_leaves(item, f"{path}.{key}"))
        return leaves
    if isinstance(value, (list, tuple)):
        leaves = []
        for index, item in enumerate(value):
            leaves.extend(_text_leaves(item, f"{path}[{index}]"))
        return leaves
    return []


def preset_explain_variants(preset: dict) -> list[tuple[str, dict]]:
    """一套方案的说明可能按参数分叉（低估值的「比较范围」全市场 / 行业内两套文案）。

    返回 `(路径后缀, 说明对象)`：默认说明路径为空串，分叉说明带上 `explainByScope.<值>`，
    报错时能直接指出是哪一套文案。
    """
    variants = [("", preset.get("explain") or {})]
    for scope, explain in (preset.get("explainByScope") or {}).items():
        variants.append((f".explainByScope.{scope}", explain or {}))
    return variants


def preset_explain_text(preset: dict) -> str:
    return "\n".join(
        text
        for suffix, explain in preset_explain_variants(preset)
        for _, text in _text_leaves(explain, preset["id"] + suffix)
    )


def fail(issues: list[str], headline: str) -> None:
    """把收集到的违规一次性报出来；逐条 assert 只会让后面的问题被前一条挡住。"""
    assert not issues, headline + "\n- " + "\n- ".join(issues)


def test_rule_type_explanations_are_complete(client):
    issues: list[str] = []
    items = rule_types(client)
    assert len(items) == RULE_TYPE_COUNT, f"规则类型应为 {RULE_TYPE_COUNT} 条，实际 {len(items)}"

    for item in items:
        type_id = item.get("type", "?")
        for field in _EXPLAIN_RULE_FIELDS:
            value = item.get(field)
            if not isinstance(value, str) or not value.strip():
                issues.append(f"rules/types[{type_id}].{field} 缺失或为空")
        caveats = item.get("caveats") or []
        if not 1 <= len(caveats) <= 3:
            issues.append(f"rules/types[{type_id}].caveats 应为 1–3 条，实际 {len(caveats)}")
        issues.extend(
            f"rules/types[{type_id}].caveats[{index}] 为空"
            for index, caveat in enumerate(caveats)
            if not str(caveat).strip()
        )
        example = item.get("example") or {}
        if not str(example.get("text", "")).strip():
            issues.append(f"rules/types[{type_id}].example.text 缺失或为空")

    fail(issues, "规则类型说明不完整：")


def test_screening_explanations_are_complete(client):
    issues: list[str] = []
    items = presets(client)
    assert len(items) == PRESET_COUNT, f"筛选方案应为 {PRESET_COUNT} 套，实际 {len(items)}"

    for preset in items:
        preset_id = preset.get("id", "?")
        for suffix, explain in preset_explain_variants(preset):
            path = f"screenings[{preset_id}]{suffix}.explain"
            conditions = explain.get("conditions") or []
            filters = explain.get("filters") or []
            caveats = explain.get("caveats") or []

            if not 2 <= len(conditions) <= 5:
                issues.append(f"{path}.conditions 应为 2–5 条，实际 {len(conditions)}")
            if len(filters) < 1:
                issues.append(f"{path}.filters 至少 1 条，实际 {len(filters)}")
            if not str(explain.get("notFor", "")).strip():
                issues.append(f"{path}.notFor 缺失或为空")
            if not 1 <= len(caveats) <= 3:
                issues.append(f"{path}.caveats 应为 1–3 条，实际 {len(caveats)}")
            for section, texts in (
                ("conditions", conditions),
                ("filters", filters),
                ("caveats", caveats),
            ):
                issues.extend(
                    f"{path}.{section}[{index}] 为空"
                    for index, text in enumerate(texts)
                    if not str(text).strip()
                )

    fail(issues, "筛选方案说明不完整：")


def test_explanation_lengths_are_within_limits(client):
    issues: list[str] = []

    for item in rule_types(client):
        type_id = item.get("type", "?")
        if len(item.get("what", "")) > MAX_WHAT:
            issues.append(
                f"rules/types[{type_id}].what {len(item['what'])} 字 > {MAX_WHAT}：{item['what']}"
            )
        if len(item.get("how", "")) > MAX_HOW:
            issues.append(
                f"rules/types[{type_id}].how {len(item['how'])} 字 > {MAX_HOW}：{item['how']}"
            )
        for index, caveat in enumerate(item.get("caveats") or []):
            if len(caveat) > MAX_CAVEAT:
                issues.append(
                    f"rules/types[{type_id}].caveats[{index}] {len(caveat)} 字 > {MAX_CAVEAT}"
                )

    for preset in presets(client):
        for suffix, explain in preset_explain_variants(preset):
            for index, caveat in enumerate(explain.get("caveats") or []):
                if len(caveat) > MAX_CAVEAT:
                    issues.append(
                        f"screenings[{preset['id']}]{suffix}.explain.caveats[{index}] "
                        f"{len(caveat)} 字 > {MAX_CAVEAT}"
                    )

    for item in glossary_items(client):
        definition = item.get("definition", "")
        if len(definition) > MAX_DEFINITION:
            issues.append(
                f"glossary[{item.get('term', '?')}].definition {len(definition)} 字 > {MAX_DEFINITION}"
            )

    fail(issues, "说明文案超长：")


def test_no_absolute_wording_anywhere(client):
    """路径一律带 id（类型 / 方案 / 术语），不写数组下标：报错要能直接定位到那一条。"""
    sources: list[tuple[str, object]] = [
        (f"rules/types[{item['type']}]", item) for item in rule_types(client)
    ]
    sources += [(f"screenings[{preset['id']}]", preset) for preset in presets(client)]
    sources += [(f"glossary[{entry['term']}]", entry) for entry in glossary_items(client)]

    issues: list[str] = []
    for name, payload in sources:
        for path, text in _text_leaves(payload, name):
            hits = [word for word in FORBIDDEN_WORDS if word in text]
            if hits:
                issues.append(f"{path} 含禁用词 {hits}：{text}")

    fail(issues, "说明出现绝对化用语：")


def test_hard_filter_numbers_match_constants(client):
    """说明里的数值必须等于常量格式化后的值：改阈值而文案没跟上时这里变红。

    文案本身是用常量拼的，所以这条断言真正拦的是「有人把数字写死」——写死的旧值
    不会随常量变，这里就会报出来并指出常量来源。
    """
    bars = f"{screening.MIN_BARS} 根 K 线"
    amount = f"{int(screening.MIN_AMOUNT / 10_000):.0f} 万元"
    close = f"{screening.MIN_CLOSE:g} 元"
    max_items = f"{screening.MAX_ITEMS} 只"

    issues: list[str] = []
    for preset in presets(client):
        preset_id = preset["id"]
        for suffix, explain in preset_explain_variants(preset):
            text = "\n".join(text for _, text in _text_leaves(explain, preset_id + suffix))
            for label, expected, source in (
                ("最少 K 线", bars, "screening.MIN_BARS"),
                ("成交额门槛", amount, "screening.MIN_AMOUNT"),
                ("最低收盘价", close, "screening.MIN_CLOSE"),
                ("截断条数", max_items, "screening.MAX_ITEMS"),
            ):
                if expected not in text:
                    issues.append(
                        f"screenings[{preset_id}]{suffix} 的说明缺少 {label}「{expected}」"
                        f"（常量来源：{source}）"
                    )
            # 量比的均量窗口：文案里的数字必须与 `VOLUME_AVG_WINDOW` 一致
            if preset_id in ("trend", "volume"):
                issues.extend(
                    _avg_window_issues(
                        f"screenings[{preset_id}]{suffix}",
                        text,
                        expected=screening.VOLUME_AVG_WINDOW,
                        source="screening.VOLUME_AVG_WINDOW",
                    )
                )

    hard_filter = next(
        (item for item in glossary_items(client) if item.get("term") == "硬过滤"), None
    )
    if hard_filter is None:
        issues.append("glossary 缺少「硬过滤」条目，说明面板无处可链")
    else:
        definition = hard_filter["definition"]
        for label, expected, source in (
            ("上市天数", f"{screening.MIN_BARS} 个交易日", "screening.MIN_BARS"),
            ("成交额门槛", f"{int(screening.MIN_AMOUNT / 10_000):.0f} 万", "screening.MIN_AMOUNT"),
            ("最低收盘价", f"{screening.MIN_CLOSE:g} 元", "screening.MIN_CLOSE"),
        ):
            if expected not in definition:
                issues.append(
                    f"glossary[硬过滤].definition 缺少 {label}「{expected}」（常量来源：{source}）"
                )

    fail(issues, "说明里的数值与常量不一致：")


def _avg_window_issues(path: str, text: str, *, expected: int, source: str) -> list[str]:
    """从文案里读「前 N 日均量」的 N，与常量比对；读不到也报出来。"""
    matched = re.search(r"前 (\d+) 日均量", text)
    if matched is None:
        return [f"{path} 缺少「前 N 日均量」（来源：{source}）"]
    if int(matched.group(1)) != expected:
        return [
            f"{path} 写的是「前 {matched.group(1)} 日均量」，"
            f"应等于 {expected}（来源：{source}）"
        ]
    return []


def test_comparison_direction_matches_the_engine(client):
    items = {item["type"]: item for item in rule_types(client)}
    required = ("breakout", "oversold", "volume_surge", "volume_shrink", "ma_cross")
    missing = [type_id for type_id in required if type_id not in items]
    assert not missing, f"rules/types 缺少类型：{missing}（判定式方向无从校验）"
    issues: list[str] = []

    for type_id in ("breakout", "ma_cross"):
        if items[type_id]["thresholdRole"] is not None:
            issues.append(
                f"rules/types[{type_id}].thresholdRole 应为 null：该类型没有阈值，"
                "给了阈值会让表单收下一个后端会丢掉的字段"
            )
    for type_id, symbol in (("volume_surge", "≥"), ("volume_shrink", "≤")):
        if symbol not in items[type_id]["how"]:
            issues.append(
                f"rules/types[{type_id}].how 缺少比较方向「{symbol}」：{items[type_id]['how']}"
            )
    # 超跌是百分比口径：判定式要有「× 100 ≥ 阈值」，单位由 thresholdRole 说明。
    # 分开断言，任一字段单独丢失都会被抓到（合并成一段会互相兜住）
    oversold = items["oversold"]
    if "× 100" not in oversold["how"]:
        issues.append(f"rules/types[oversold].how 缺少百分比换算「× 100」：{oversold['how']}")
    if "阈值" not in oversold["how"]:
        issues.append(f"rules/types[oversold].how 没有与阈值比较：{oversold['how']}")
    if "%" not in oversold["thresholdRole"]:
        issues.append(
            f"rules/types[oversold].thresholdRole 没写单位「%」：{oversold['thresholdRole']}"
        )
    # 有无阈值必须与求值侧同一份名单一致
    declared = {item["type"] for item in items.values() if item["thresholdRole"] is not None}
    if declared != set(THRESHOLD_RULE_TYPES):
        issues.append(
            f"thresholdRole 与 THRESHOLD_RULE_TYPES 不一致："
            f"说明里有阈值 {sorted(declared)}，求值侧 {sorted(THRESHOLD_RULE_TYPES)}"
        )

    fail(issues, "判定式方向与求值口径不一致：")


@pytest.mark.parametrize("type_id", ["volume_surge", "volume_shrink"])
def test_volume_example_window_matches_param_default(client, type_id):
    """示例里写死的「前 5 日均量」必须等于该类型 window 参数的默认值。

    示例是给人看的，容易在改默认值后留在旧数字上；参数元数据是表单真正发出的值，
    两边对不上时用户会照着示例填一个后端按另一口径判定的窗口。
    """
    item = {entry["type"]: entry for entry in rule_types(client)}.get(type_id)
    assert item is not None, f"rules/types 缺少类型 {type_id}"

    window_param = next(
        (param for param in item["params"] if param["name"] == "window"), None
    )
    assert window_param is not None, f"rules/types[{type_id}] 没有 window 参数"

    fail(
        _avg_window_issues(
            f"rules/types[{type_id}].example.text",
            item["example"]["text"],
            expected=int(window_param["default"]),
            source=f"rules/types[{type_id}].params[window].default",
        ),
        "规则示例里的均量窗口与参数默认值不一致：",
    )


def test_glossary_terms_used_in_explanations_resolve(client):
    """说明里点到的术语要能落到 `/glossary` 的 anchor 上；锚点唯一且是合法 slug。

    局限：说明里出现、术语表却没有的新词，机器认不出来（没有词典）。新增领域词时
    把它登记进 `TERMS_MUST_BE_DEFINED`，这条用例才会替你盯着它。
    """
    items = glossary_items(client)
    by_term = {item["term"]: item for item in items}
    anchors = [item["anchor"] for item in items]
    anchor_set = set(anchors)

    issues: list[str] = []
    for item in items:
        anchor = item.get("anchor", "")
        if anchor not in anchor_set:
            issues.append(f"glossary[{item['term']}].anchor 缺失，链不进去")
        elif not ANCHOR_PATTERN.match(anchor):
            issues.append(f"glossary[{item['term']}].anchor「{anchor}」不是合法 slug")

    duplicated = {anchor for anchor in anchors if anchors.count(anchor) > 1}
    issues.extend(f"glossary 锚点重复：{anchor}" for anchor in sorted(duplicated))

    for item in items:
        for related in item.get("related") or []:
            if related not in by_term:
                issues.append(f"glossary[{item['term']}].related 指向不存在的术语「{related}」")

    explanation_text = (
        "\n".join(preset_explain_text(preset) for preset in presets(client))
        + "\n"
        + "\n".join(
            text for item in rule_types(client) for _, text in _text_leaves(item, item["type"])
        )
    )
    # 说明里用到的、术语表认得的词，逐个查它能不能链出去
    for term, entry in by_term.items():
        if term in explanation_text and not entry.get("anchor"):
            issues.append(f"说明用到「{term}」，但术语表里这条没有 anchor")

    for term in TERMS_MUST_BE_DEFINED:
        if term not in by_term:
            issues.append(f"glossary 缺少术语「{term}」，说明面板里的该词无处可链")
        if term not in explanation_text:
            issues.append(f"说明里没有用到术语「{term}」：要么补进说明，要么从必查清单里去掉")

    fail(issues, "术语引用无法解析：")
