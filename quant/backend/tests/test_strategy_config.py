# -*- coding: utf-8 -*-
"""策略配置校验纯函数（04 号票）：合法配置归一与各类非法配置拒绝。"""
from __future__ import annotations

import copy

import pytest

from app.backtest.strategy_config import (
    FILTER_FIELD_WHITELIST,
    HARD_FILTER_DEFAULTS,
    StrategyConfigError,
    validate_strategy_config,
)


def base_config() -> dict:
    return {
        "schemaVersion": 1,
        "name": "测试策略",
        "universe": {
            "type": "all",
            "hardFilter": {
                "enabled": True,
                "minAmount": 50_000_000,
                "minClose": 2,
                "minBars": 60,
                "excludeST": True,
            },
        },
        "factors": [
            {"id": "reversal_20", "weight": 1, "direction": -1, "params": {"window": 20}},
            {"id": "ep", "weight": 0.5, "direction": 1},
        ],
        "filters": [{"field": "close", "op": "gte", "value": 5}],
        "rebalance": {"freq": "everyNDays", "n": 20},
        "portfolio": {"topN": 20, "weightMethod": "equal", "maxWeight": None},
    }


def validate(config: dict) -> dict:
    return validate_strategy_config(config)


# ---------------------------------------------------------------------------
# 合法配置与归一
# ---------------------------------------------------------------------------


def test_valid_config_is_normalized_with_defaults():
    config = {
        "schemaVersion": 1,
        "name": "最小配置",
        "universe": {"type": "all"},
        "factors": [{"id": "reversal_20", "weight": 1}],
        "filters": [],
        "rebalance": {"freq": "weekly"},
        "portfolio": {},
    }
    normalized = validate(config)

    assert normalized["schemaVersion"] == 1
    assert normalized["name"] == "最小配置"
    assert normalized["universe"]["hardFilter"] == HARD_FILTER_DEFAULTS
    assert normalized["factors"] == [
        {"id": "reversal_20", "weight": 1.0, "direction": -1, "params": {"window": 20}}
    ]
    assert normalized["filters"] == []
    assert normalized["rebalance"] == {"freq": "weekly", "n": 20}
    assert normalized["portfolio"] == {"topN": 20, "weightMethod": "equal", "maxWeight": None}


def test_builtin_like_config_passes_and_filter_between_is_normalized():
    config = base_config()
    config["filters"] = [{"field": "close", "op": "between", "value": 3, "max": 8}]
    config["portfolio"] = {"topN": 5, "weightMethod": "score", "maxWeight": 1}
    normalized = validate(config)

    assert normalized["filters"] == [{"field": "close", "op": "between", "value": 3.0, "max": 8.0}]
    assert normalized["portfolio"] == {"topN": 5, "weightMethod": "score", "maxWeight": 1.0}
    assert normalized["factors"][0]["params"] == {"window": 20}
    assert normalized["factors"][1]["params"] == {}


def test_boundary_values_are_accepted():
    for top_n in (5, 100):
        config = base_config()
        config["portfolio"]["topN"] = top_n
        assert validate(config)["portfolio"]["topN"] == top_n
    for n in (1, 120):
        config = base_config()
        config["rebalance"]["n"] = n
        assert validate(config)["rebalance"]["n"] == n
    for method in ("equal", "score"):
        config = base_config()
        config["portfolio"]["weightMethod"] = method
        assert validate(config)["portfolio"]["weightMethod"] == method
    for freq in ("weekly", "monthly", "everyNDays"):
        config = base_config()
        config["rebalance"]["freq"] = freq
        assert validate(config)["rebalance"]["freq"] == freq
    for cap in (None, 0.0001, 0.5, 1, 1.0):
        config = base_config()
        config["portfolio"]["maxWeight"] = cap
        expected = None if cap is None else float(cap)
        assert validate(config)["portfolio"]["maxWeight"] == expected
    for op in ("gt", "lt", "gte", "lte"):
        config = base_config()
        config["filters"] = [{"field": "turn", "op": op, "value": 1}]
        assert validate(config)["filters"][0]["op"] == op
    config = base_config()
    config["filters"] = [{"field": "turn", "op": "between", "value": 1, "max": 1}]
    assert validate(config)["filters"][0]["max"] == 1.0


def test_observe_factor_with_zero_weight_is_allowed():
    config = base_config()
    config["factors"] = [
        {"id": "reversal_20", "weight": 1, "direction": -1},
        {"id": "rsi_14", "weight": 0},
    ]
    normalized = validate(config)
    assert normalized["factors"][1]["direction"] == 0
    assert normalized["factors"][1]["weight"] == 0.0


def test_error_is_value_error_subclass():
    assert issubclass(StrategyConfigError, ValueError)
    with pytest.raises(ValueError):
        validate({"schemaVersion": 2})


# ---------------------------------------------------------------------------
# 顶层、因子、组合、调仓区间
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad", [None, 2, 0, "1", True, 1.5])
def test_schema_version_must_be_exactly_one(bad):
    config = base_config()
    config["schemaVersion"] = bad
    with pytest.raises(StrategyConfigError, match="schemaVersion"):
        validate(config)


def test_missing_schema_version_is_rejected():
    config = base_config()
    del config["schemaVersion"]
    with pytest.raises(StrategyConfigError, match="schemaVersion"):
        validate(config)


@pytest.mark.parametrize(
    ("mutate", "keyword"),
    [
        (lambda c: c["factors"].__setitem__(0, {"id": "no_such", "weight": 1}), "未知因子"),
        (lambda c: c["factors"].__setitem__(0, {"id": "reversal_20", "weight": -0.1}), "权重"),
        (
            lambda c: c.__setitem__(
                "factors",
                [{"id": "reversal_20", "weight": 0}, {"id": "ep", "weight": 0}],
            ),
            "全部为 0",
        ),
        (
            lambda c: c["factors"].append({"id": "reversal_20", "weight": 1}),
            "重复因子",
        ),
        (
            lambda c: c["factors"].__setitem__(0, {"id": "rsi_14", "weight": 1}),
            "该因子需指定方向",
        ),
        (
            lambda c: c["factors"].__setitem__(0, {"id": "rsi_14", "weight": 1, "direction": 0}),
            "该因子需指定方向",
        ),
        (
            lambda c: c["factors"].__setitem__(0, {"id": "reversal_20", "weight": 1, "direction": 2}),
            "direction",
        ),
        (
            lambda c: c["factors"].__setitem__(0, {"id": "reversal_20", "weight": 1, "params": {"window": 0}}),
            "window",
        ),
        (lambda c: c.__setitem__("factors", []), "不能为空"),
    ],
)
def test_invalid_factor_configs_are_rejected(mutate, keyword):
    config = base_config()
    mutate(config)
    with pytest.raises(StrategyConfigError, match=keyword):
        validate(config)


@pytest.mark.parametrize("bad", [4, 101, 0, -1, 20.5, "20", True])
def test_top_n_out_of_range_is_rejected(bad):
    config = base_config()
    config["portfolio"]["topN"] = bad
    with pytest.raises(StrategyConfigError, match="topN"):
        validate(config)


@pytest.mark.parametrize("bad", [0, 121, -5, 2.5, "20", True])
def test_rebalance_n_out_of_range_is_rejected(bad):
    config = base_config()
    config["rebalance"]["n"] = bad
    with pytest.raises(StrategyConfigError, match="rebalance.n"):
        validate(config)


@pytest.mark.parametrize("bad", ["daily", "yearly", "", None, 20])
def test_illegal_rebalance_freq_is_rejected(bad):
    config = base_config()
    config["rebalance"]["freq"] = bad
    with pytest.raises(StrategyConfigError, match="rebalance.freq"):
        validate(config)


def test_missing_rebalance_freq_is_rejected():
    config = base_config()
    del config["rebalance"]["freq"]
    with pytest.raises(StrategyConfigError, match="rebalance.freq"):
        validate(config)


@pytest.mark.parametrize("bad", ["vwap", "", None, 1])
def test_illegal_weight_method_is_rejected(bad):
    config = base_config()
    config["portfolio"]["weightMethod"] = bad
    with pytest.raises(StrategyConfigError, match="weightMethod"):
        validate(config)


@pytest.mark.parametrize("bad", [0, 0.0, -0.1, 1.0001, 2, "0.5", True, float("nan"), float("inf")])
def test_illegal_max_weight_is_rejected(bad):
    config = base_config()
    config["portfolio"]["maxWeight"] = bad
    with pytest.raises(StrategyConfigError, match="maxWeight"):
        validate(config)


def test_invalid_universe_is_rejected():
    config = base_config()
    config["universe"]["type"] = "custom"
    with pytest.raises(StrategyConfigError, match="universe.type"):
        validate(config)

    config = base_config()
    config["universe"]["hardFilter"]["enabled"] = "yes"
    with pytest.raises(StrategyConfigError, match="hardFilter.enabled"):
        validate(config)

    config = base_config()
    config["universe"]["hardFilter"]["excludeST"] = 1
    with pytest.raises(StrategyConfigError, match="hardFilter.excludeST"):
        validate(config)

    config = base_config()
    config["universe"]["hardFilter"]["minBars"] = -1
    with pytest.raises(StrategyConfigError, match="hardFilter.minBars"):
        validate(config)

    config = base_config()
    config["universe"]["hardFilter"]["minBars"] = 60.5
    with pytest.raises(StrategyConfigError, match="hardFilter.minBars"):
        validate(config)

    config = base_config()
    config["universe"]["hardFilter"]["minAmount"] = -1
    with pytest.raises(StrategyConfigError, match="hardFilter.minAmount"):
        validate(config)

    config = base_config()
    config["universe"]["hardFilter"]["minClose"] = "2"
    with pytest.raises(StrategyConfigError, match="hardFilter.minClose"):
        validate(config)


# ---------------------------------------------------------------------------
# 过滤条件：算子、白名单与行业字段硬排除
# ---------------------------------------------------------------------------


def test_filter_operator_and_value_validation():
    config = base_config()
    config["filters"] = [{"field": "close", "op": "eq", "value": 5}]
    with pytest.raises(StrategyConfigError, match="op"):
        validate(config)

    config = base_config()
    config["filters"] = [{"field": "close", "op": "between", "value": 5}]
    with pytest.raises(StrategyConfigError, match="max"):
        validate(config)

    config = base_config()
    config["filters"] = [{"field": "close", "op": "between", "value": 8, "max": 5}]
    with pytest.raises(StrategyConfigError, match="max"):
        validate(config)

    config = base_config()
    config["filters"] = [{"field": "close", "op": "gt", "value": None}]
    with pytest.raises(StrategyConfigError, match="value"):
        validate(config)

    config = base_config()
    config["filters"] = [{"field": "close", "op": "gt", "value": True}]
    with pytest.raises(StrategyConfigError, match="value"):
        validate(config)

    config = base_config()
    config["filters"] = [{"field": "close", "op": "gt", "value": float("nan")}]
    with pytest.raises(StrategyConfigError, match="value"):
        validate(config)


def test_whitelist_covers_indicator_market_and_valuation_fields_only():
    for field in ("ma20", "dif", "macd_hist", "boll_pct_b", "rsi", "atr", "close", "pctChg", "amount", "peTTM"):
        assert field in FILTER_FIELD_WHITELIST
    assert all("industry" not in field.lower() and not field.startswith("sw") for field in FILTER_FIELD_WHITELIST)


def test_unknown_filter_field_is_rejected():
    config = base_config()
    config["filters"] = [{"field": "not_a_field", "op": "gt", "value": 1}]
    with pytest.raises(StrategyConfigError, match="白名单"):
        validate(config)


@pytest.mark.parametrize(
    "field",
    [
        "industry",
        "industryCode",
        "industryName",
        "industry_l1",
        "sw",
        "sw1",
        "sw2",
        "sw3",
        "sw3_code",
        "sw_l1",
        "SW1",
        "行业",
        "所属行业",
        "申万一级",
        "sector",
        "hangye",
    ],
)
def test_industry_fields_are_hard_rejected_with_clear_message(field):
    config = base_config()
    config["filters"] = [{"field": field, "op": "eq", "value": 1}]
    with pytest.raises(StrategyConfigError, match="行业"):
        validate(config)


def test_filters_must_be_list_of_objects():
    for bad in ("close", {"field": "close"}, [["close"]], [None]):
        config = base_config()
        config["filters"] = bad
        with pytest.raises(StrategyConfigError):
            validate(config)


def test_validate_does_not_mutate_input_config():
    config = base_config()
    original = copy.deepcopy(config)
    normalized = validate(config)
    normalized["factors"][0]["weight"] = 99
    assert config == original
