# -*- coding: utf-8 -*-
"""策略配置校验与归一（纯函数，spec §5 策略配置 JSON 结构）。

配置为声明式 JSON 对象（`schemaVersion: 1`，camelCase），本模块把调用方传入的
原始配置校验并补齐默认值，返回一份全新的归一配置；任何非法配置抛
`StrategyConfigError`（`ValueError` 子类），错误消息面向用户可直接展示：

- `schemaVersion` 必须为 1；
- `universe`：`type` 仅 `all` / `watchlist`；`hardFilter` 缺省为
  `enabled=true, minAmount=50000000, minClose=2, minBars=60, excludeST=true`；
- `factors`：复用因子内核 `normalize_factor_configs`（未知因子、权重 <0 或全 0、
  观察方向因子权重 >0 未指定 ±1、参数越界等都会报错）；
- `filters`：AND 语义，`field` 必须在指标/行情/估值白名单内，**行业归属字段硬排除**
  （即使不在白名单内也先给出明确的「行业字段禁止使用」错误）；算子仅
  `gt` / `lt` / `gte` / `lte` / `between`（闭区间，需 `max` 且 `max >= value`）；
- `rebalance`：`freq` 仅 `weekly` / `monthly` / `everyNDays`，`n` 取 1~120（默认 20）；
- `portfolio`：`topN` 取 5~100（默认 20），`weightMethod` 仅 `equal` / `score`
  （默认 `equal`），`maxWeight` 为 `null` 或 `(0, 1]`。

本模块只依赖标准库与因子注册表，不读写数据库、不读行情文件。
"""
from __future__ import annotations

import math
import numbers
import re
from collections.abc import Mapping
from typing import Any

from app.backtest.factors import normalize_factor_configs
from app.services.thresholds import MIN_AMOUNT, MIN_BARS, MIN_CLOSE

SCHEMA_VERSION = 1

UNIVERSE_TYPES = ("all", "watchlist")
REBALANCE_FREQS = ("weekly", "monthly", "everyNDays")
WEIGHT_METHODS = ("equal", "score")
FILTER_OPS = ("gt", "lt", "gte", "lte", "between")

TOPN_MIN, TOPN_MAX = 5, 100
REBALANCE_N_MIN, REBALANCE_N_MAX = 1, 120
DEFAULT_TOPN = 20
DEFAULT_REBALANCE_N = 20

# 硬过滤默认参数（spec §5：type="all" 的缺省口径）；阈值常量来自 app.services.thresholds，
# 与筛选硬过滤、因子历史门槛同源；数值保持既有整数写法（50000000 / 2 / 60）
HARD_FILTER_DEFAULTS: dict[str, Any] = {
    "enabled": True,
    "minAmount": int(MIN_AMOUNT),
    "minClose": int(MIN_CLOSE),
    "minBars": MIN_BARS,
    "excludeST": True,
}

# 过滤条件字段白名单：只含行情/估值字段与指标分量（由指标模块声明的列名）。
# 行业归属字段（industry / sw1~3 / 行业 / 申万 等）不在白名单内，且会被单独硬拒绝。
MARKET_VALUATION_FIELDS = (
    "open",
    "high",
    "low",
    "close",
    "preclose",
    "volume",
    "amount",
    "turn",
    "pctChg",
    "peTTM",
    "pbMRQ",
    "psTTM",
    "pcfNcfTTM",
)
INDICATOR_FIELDS = (
    "ma5",
    "ma10",
    "ma20",
    "ma60",
    "ema12",
    "ema26",
    "dif",
    "dea",
    "macd_hist",
    "pdi",
    "mdi",
    "adx",
    "boll_upper",
    "boll_mid",
    "boll_lower",
    "boll_pct_b",
    "kdj_k",
    "kdj_d",
    "kdj_j",
    "rsi",
    "volume_ratio",
    "obv",
    "mfi",
    "atr",
)
FILTER_FIELD_WHITELIST: frozenset[str] = frozenset(MARKET_VALUATION_FIELDS + INDICATOR_FIELDS)

# 行业归属字段识别：中英文命名与申万分类写法都归为行业字段
_INDUSTRY_FIELD_RE = re.compile(r"industry|hangye|shenwan|sector|(^|_)sw")
_INDUSTRY_MARKERS = ("行业", "申万")


class StrategyConfigError(ValueError):
    """策略配置不合格，消息面向用户，可直接展示。"""


def _require_number(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, numbers.Real):
        raise StrategyConfigError(f"{label} 必须为数值，收到 {value!r}")
    number = float(value)
    if not math.isfinite(number):
        raise StrategyConfigError(f"{label} 必须为有限数值，收到 {value!r}")
    return number


def _require_int(value: Any, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, numbers.Integral):
        raise StrategyConfigError(f"{label} 必须为整数，收到 {value!r}")
    return int(value)


def _require_bool(value: Any, label: str) -> bool:
    if not isinstance(value, bool):
        raise StrategyConfigError(f"{label} 必须为布尔值，收到 {value!r}")
    return value


def _reject_industry_field(field: str) -> None:
    lowered = field.strip().lower()
    if any(marker in field for marker in _INDUSTRY_MARKERS) or _INDUSTRY_FIELD_RE.search(lowered):
        raise StrategyConfigError(
            f"过滤条件字段「{field}」属于行业归属字段，策略过滤条件禁止使用行业字段（行业归属为元数据，无历史 point-in-time）"
        )


def _validate_universe(raw: Any) -> dict[str, Any]:
    if raw is None:
        raw = {}
    if not isinstance(raw, Mapping):
        raise StrategyConfigError("universe 必须为对象")
    universe_type = raw.get("type", "all")
    if universe_type not in UNIVERSE_TYPES:
        raise StrategyConfigError(
            f"universe.type 只能为 {' / '.join(UNIVERSE_TYPES)}，收到 {universe_type!r}"
        )

    hard_raw = raw.get("hardFilter", {})
    if hard_raw is None:
        hard_raw = {}
    if not isinstance(hard_raw, Mapping):
        raise StrategyConfigError("universe.hardFilter 必须为对象")
    hard = dict(HARD_FILTER_DEFAULTS)
    if "enabled" in hard_raw:
        hard["enabled"] = _require_bool(hard_raw["enabled"], "hardFilter.enabled")
    if "excludeST" in hard_raw:
        hard["excludeST"] = _require_bool(hard_raw["excludeST"], "hardFilter.excludeST")
    if "minAmount" in hard_raw:
        amount = _require_number(hard_raw["minAmount"], "hardFilter.minAmount")
        if amount < 0:
            raise StrategyConfigError(f"hardFilter.minAmount 不能为负数，收到 {hard_raw['minAmount']!r}")
        hard["minAmount"] = amount
    if "minClose" in hard_raw:
        close = _require_number(hard_raw["minClose"], "hardFilter.minClose")
        if close < 0:
            raise StrategyConfigError(f"hardFilter.minClose 不能为负数，收到 {hard_raw['minClose']!r}")
        hard["minClose"] = close
    if "minBars" in hard_raw:
        bars = _require_int(hard_raw["minBars"], "hardFilter.minBars")
        if bars < 0:
            raise StrategyConfigError(f"hardFilter.minBars 不能为负数，收到 {hard_raw['minBars']!r}")
        hard["minBars"] = bars
    return {"type": universe_type, "hardFilter": hard}


def _validate_factors(raw: Any) -> list[dict[str, Any]]:
    try:
        return normalize_factor_configs(raw)
    except ValueError as exc:
        raise StrategyConfigError(str(exc)) from exc


def _validate_filters(raw: Any) -> list[dict[str, Any]]:
    if raw is None:
        raw = []
    if not isinstance(raw, (list, tuple)):
        raise StrategyConfigError("filters 必须为数组")
    normalized: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, Mapping):
            raise StrategyConfigError("filters 的每一项必须为对象")
        field = item.get("field")
        if not isinstance(field, str) or not field.strip():
            raise StrategyConfigError("过滤条件缺少字段名 field")
        field = field.strip()
        _reject_industry_field(field)
        if field not in FILTER_FIELD_WHITELIST:
            raise StrategyConfigError(
                f"过滤条件字段「{field}」不在白名单内，仅允许指标/行情/估值字段"
            )
        op = item.get("op")
        if op not in FILTER_OPS:
            raise StrategyConfigError(
                f"过滤条件算子 op 只能为 {' / '.join(FILTER_OPS)}，收到 {op!r}"
            )
        value = _require_number(item.get("value"), f"过滤条件 {field} 的 value")
        entry: dict[str, Any] = {"field": field, "op": op, "value": value}
        if op == "between":
            upper = _require_number(item.get("max"), f"过滤条件 {field} 的 max")
            if upper < value:
                raise StrategyConfigError(
                    f"过滤条件 {field} 的 between 需满足 max ≥ value，收到 value={value}、max={upper}"
                )
            entry["max"] = upper
        normalized.append(entry)
    return normalized


def _validate_rebalance(raw: Any) -> dict[str, Any]:
    if raw is None:
        raw = {}
    if not isinstance(raw, Mapping):
        raise StrategyConfigError("rebalance 必须为对象")
    freq = raw.get("freq")
    if freq not in REBALANCE_FREQS:
        raise StrategyConfigError(
            f"rebalance.freq 只能为 {' / '.join(REBALANCE_FREQS)}，收到 {freq!r}"
        )
    n = _require_int(raw.get("n", DEFAULT_REBALANCE_N), "rebalance.n")
    if not REBALANCE_N_MIN <= n <= REBALANCE_N_MAX:
        raise StrategyConfigError(
            f"rebalance.n 应在 {REBALANCE_N_MIN}~{REBALANCE_N_MAX} 之间，收到 {n}"
        )
    return {"freq": freq, "n": n}


def _validate_portfolio(raw: Any) -> dict[str, Any]:
    if raw is None:
        raw = {}
    if not isinstance(raw, Mapping):
        raise StrategyConfigError("portfolio 必须为对象")
    top_n = _require_int(raw.get("topN", DEFAULT_TOPN), "portfolio.topN")
    if not TOPN_MIN <= top_n <= TOPN_MAX:
        raise StrategyConfigError(f"portfolio.topN 应在 {TOPN_MIN}~{TOPN_MAX} 之间，收到 {top_n}")
    method = raw.get("weightMethod", "equal")
    if method not in WEIGHT_METHODS:
        raise StrategyConfigError(
            f"portfolio.weightMethod 只能为 {' / '.join(WEIGHT_METHODS)}，收到 {method!r}"
        )
    max_weight_raw = raw.get("maxWeight")
    max_weight: float | None
    if max_weight_raw is None:
        max_weight = None
    else:
        max_weight = _require_number(max_weight_raw, "portfolio.maxWeight")
        if not 0 < max_weight <= 1:
            raise StrategyConfigError(
                f"portfolio.maxWeight 应在 (0, 1] 区间内或为 null，收到 {max_weight_raw!r}"
            )
    return {"topN": top_n, "weightMethod": method, "maxWeight": max_weight}


def validate_strategy_config(config: Mapping[str, Any]) -> dict[str, Any]:
    """校验策略配置并返回补齐默认值的新配置对象（不修改入参）。

    非法配置抛 `StrategyConfigError`（`ValueError` 子类）。
    """
    if not isinstance(config, Mapping):
        raise StrategyConfigError("策略配置必须为对象")
    schema_version = config.get("schemaVersion")
    if isinstance(schema_version, bool) or schema_version != SCHEMA_VERSION:
        raise StrategyConfigError(
            f"策略配置 schemaVersion 必须为 {SCHEMA_VERSION}，收到 {schema_version!r}"
        )
    name = config.get("name", "")
    if not isinstance(name, str):
        raise StrategyConfigError(f"策略配置 name 必须为字符串，收到 {name!r}")
    return {
        "schemaVersion": SCHEMA_VERSION,
        "name": name,
        "universe": _validate_universe(config.get("universe")),
        "factors": _validate_factors(config.get("factors")),
        "filters": _validate_filters(config.get("filters")),
        "rebalance": _validate_rebalance(config.get("rebalance")),
        "portfolio": _validate_portfolio(config.get("portfolio")),
    }
