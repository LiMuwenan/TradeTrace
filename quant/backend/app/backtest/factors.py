# -*- coding: utf-8 -*-
"""因子内核：16 个因子计算、横截面预处理与策略综合得分（纯计算）。

本模块只接收调用方传入的行情 DataFrame（已按换码合并、含对齐复权序列的窗口数据），
不读 Parquet、不拼 SQL、不 import duckdb。

口径（spec §5）：

- 跨日价格序列用输入的 `adjClose` 复权序列；缺 `adjClose` 列时按 `close × back_factor` 派生。
  `range_pos_60` 与 KDJ 的区间高低点与 `adjClose` 用同一复权比例：优先使用显式
  `adjHigh/adjLow` 列，其次按 `adjClose / close` 比例换算原始 `high/low`，再退回
  `high/low × back_factor`。
- 窗口按输入行情的交易日序列（`date` 去重升序）取前 N 个交易日；计算当日必须
  `tradestatus == 1`、非 ST（`isST != 1`）且输入历史里已累计 ≥60 根 K 线，否则当日因子值为空。
- 窗口内停牌/缺失日不计入分母（波动率与换手/成交额至少 15 个有效日；窗口 <15 日时按窗口长度）；
  估值 ≤0、`turn` 为 0/缺失导致比值无效时置空；缺失一律为 NaN，绝不填 0；**不剔除涨跌停**。
- 横截面预处理（每个信号日独立）：剔除空值 → 样本数 ≥20 时按 1%/99% 分位缩尾（<20 跳过）
  → 升序排名（并列取平均名次）→ `pct = (平均名次 − 1) / max(N − 1, 1)`（单样本或全同值 0.5）
  → 方向 `+1` 得 `pct`、`−1` 得 `1 − pct`。
- 综合得分 `S(code) = Σ(wᵢ·sᵢ) / Σw_eff`（只对权重 > 0 且得分非空的项求和；全部为空则 S 为空）。
"""
from __future__ import annotations

import math
import numbers
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

import numpy as np
import pandas as pd

from app.services import indicators
from app.services.thresholds import MIN_HISTORY_BARS

# 计算当日库内最少 K 线根数：来自 app.services.thresholds（与筛选硬过滤同源）
# 波动率 / 换手 / 成交额在窗口内至少需要的有效交易日数
MIN_VALID_DAYS = 15
# 缩尾门槛：有效样本数少于此值时跳过分位缩尾
WINSORIZE_MIN_SAMPLES = 20
WINSORIZE_LOWER = 0.01
WINSORIZE_UPPER = 0.99

# 因子注册表：16 个因子的元数据。`params` 每项声明默认值与允许范围；
# `lookback` 是产出首个有效值所需的最少 K 线根数（含计算当日）；`direction` 为默认方向。
FACTOR_REGISTRY: dict[str, dict[str, Any]] = {
    "reversal_20": {
        "id": "reversal_20",
        "name": "20 日反转",
        "type": "factor",
        "subtype": "base",
        "direction": -1,
        "lookback": 21,
        "params": {"window": {"default": 20, "min": 1, "max": 250}},
    },
    "momentum_60": {
        "id": "momentum_60",
        "name": "60 日动量",
        "type": "factor",
        "subtype": "base",
        "direction": 1,
        "lookback": 61,
        "params": {"window": {"default": 60, "min": 1, "max": 250}},
    },
    "volatility_20": {
        "id": "volatility_20",
        "name": "20 日低波动",
        "type": "factor",
        "subtype": "base",
        "direction": -1,
        "lookback": 21,
        "params": {"window": {"default": 20, "min": 2, "max": 250}},
    },
    "turnover_mean_20": {
        "id": "turnover_mean_20",
        "name": "20 日均换手",
        "type": "factor",
        "subtype": "base",
        "direction": -1,
        "lookback": 20,
        "params": {"window": {"default": 20, "min": 2, "max": 250}},
    },
    "amount_mean_20": {
        "id": "amount_mean_20",
        "name": "20 日均成交额",
        "type": "factor",
        "subtype": "base",
        "direction": -1,
        "lookback": 20,
        "params": {"window": {"default": 20, "min": 2, "max": 250}},
    },
    "float_mktcap": {
        "id": "float_mktcap",
        "name": "流通市值（近似）",
        "type": "factor",
        "subtype": "base",
        "direction": -1,
        "lookback": 1,
        "params": {},
    },
    "ep": {
        "id": "ep",
        "name": "EP",
        "type": "factor",
        "subtype": "base",
        "direction": 1,
        "lookback": 1,
        "params": {},
    },
    "bp": {
        "id": "bp",
        "name": "BP",
        "type": "factor",
        "subtype": "base",
        "direction": 1,
        "lookback": 1,
        "params": {},
    },
    "sp": {
        "id": "sp",
        "name": "SP",
        "type": "factor",
        "subtype": "base",
        "direction": 1,
        "lookback": 1,
        "params": {},
    },
    "boll_pct_b": {
        "id": "boll_pct_b",
        "name": "布林 %B",
        "type": "factor",
        "subtype": "derived_indicator",
        "direction": 0,
        "lookback": 20,
        "params": {
            "window": {"default": 20, "min": 2, "max": 250},
            "width": {"default": 2.0, "min": 0.1, "max": 10.0},
        },
    },
    "boll_bandwidth": {
        "id": "boll_bandwidth",
        "name": "布林带宽",
        "type": "factor",
        "subtype": "derived_indicator",
        "direction": 0,
        "lookback": 20,
        "params": {
            "window": {"default": 20, "min": 2, "max": 250},
            "width": {"default": 2.0, "min": 0.1, "max": 10.0},
        },
    },
    "rsi_14": {
        "id": "rsi_14",
        "name": "RSI14",
        "type": "factor",
        "subtype": "derived_indicator",
        "direction": 0,
        "lookback": 15,
        "params": {"window": {"default": 14, "min": 2, "max": 250}},
    },
    "macd_hist_ratio": {
        "id": "macd_hist_ratio",
        "name": "MACD 柱/close",
        "type": "factor",
        "subtype": "derived_indicator",
        "direction": 0,
        "lookback": 35,
        "params": {
            "fast": {"default": 12, "min": 1, "max": 100},
            "slow": {"default": 26, "min": 2, "max": 200},
            "signal": {"default": 9, "min": 1, "max": 100},
        },
    },
    "kdj_k": {
        "id": "kdj_k",
        "name": "KDJ 的 K",
        "type": "factor",
        "subtype": "derived_indicator",
        "direction": 0,
        "lookback": 9,
        "params": {
            "window": {"default": 9, "min": 3, "max": 100},
            "k_period": {"default": 3, "min": 1, "max": 20},
            "d_period": {"default": 3, "min": 1, "max": 20},
        },
    },
    "ma_pos": {
        "id": "ma_pos",
        "name": "均线位置",
        "type": "factor",
        "subtype": "derived_indicator",
        "direction": 0,
        "lookback": 20,
        "params": {"window": {"default": 20, "min": 1, "max": 250}},
    },
    "range_pos_60": {
        "id": "range_pos_60",
        "name": "60 日区间位置",
        "type": "factor",
        "subtype": "derived_indicator",
        "direction": 0,
        "lookback": 60,
        "params": {"window": {"default": 60, "min": 2, "max": 250}},
    },
}

FACTOR_IDS: tuple[str, ...] = tuple(FACTOR_REGISTRY)

# 各因子除基础列（date / code / tradestatus / isST / 复权价）外还必需的原始列
_FACTOR_REQUIRED_COLUMNS: dict[str, tuple[str, ...]] = {
    "reversal_20": (),
    "momentum_60": (),
    "volatility_20": (),
    "turnover_mean_20": ("turn",),
    "amount_mean_20": ("amount",),
    "float_mktcap": ("close", "volume", "turn"),
    "ep": ("peTTM",),
    "bp": ("pbMRQ",),
    "sp": ("psTTM",),
    "boll_pct_b": (),
    "boll_bandwidth": (),
    "rsi_14": (),
    "macd_hist_ratio": ("close",),
    "kdj_k": (),
    "ma_pos": (),
    "range_pos_60": (),
}

# 需要与 adjClose 同口径复权高低点的因子
_ADJ_HIGH_LOW_FACTORS = frozenset({"kdj_k", "range_pos_60"})

# 需要复权价序列（adjClose 或 close × back_factor）的因子
_ADJ_FACTORS = frozenset(
    {
        "reversal_20",
        "momentum_60",
        "volatility_20",
        "boll_pct_b",
        "boll_bandwidth",
        "rsi_14",
        "macd_hist_ratio",
        "kdj_k",
        "ma_pos",
        "range_pos_60",
    }
)

# 参与对齐计算的数值列（存在才读取）
_ARRAY_COLUMNS = (
    "close",
    "high",
    "low",
    "volume",
    "amount",
    "turn",
    "peTTM",
    "pbMRQ",
    "psTTM",
    "back_factor",
    "adjClose",
    "adjHigh",
    "adjLow",
    "tradestatus",
    "isST",
)


# ---------------------------------------------------------------------------
# 注册表与参数校验
# ---------------------------------------------------------------------------


def _require_factor(factor_id: str) -> dict[str, Any]:
    spec = FACTOR_REGISTRY.get(factor_id)
    if spec is None:
        raise ValueError(f"未知因子：{factor_id}")
    return spec


def _validate_param(spec: dict[str, Any], name: str, rule: dict[str, Any], value: Any) -> int | float:
    if isinstance(value, bool) or not isinstance(value, numbers.Real):
        raise ValueError(f"因子「{spec['name']}」({spec['id']}) 的参数 {name} 必须为数值，收到 {value!r}")
    number = float(value)
    if not math.isfinite(number) or number < rule["min"] or number > rule["max"]:
        raise ValueError(
            f"因子「{spec['name']}」({spec['id']}) 的参数 {name} 应在 {rule['min']}~{rule['max']} 之间，收到 {value!r}"
        )
    if isinstance(rule["default"], int):
        if not number.is_integer():
            raise ValueError(f"因子「{spec['name']}」({spec['id']}) 的参数 {name} 必须为整数，收到 {value!r}")
        return int(number)
    return number


def resolve_factor_params(factor_id: str, overrides: Mapping[str, Any] | None = None) -> dict[str, int | float]:
    """合并并校验因子参数：默认值取自注册表，`overrides` 覆盖后逐项检查范围。"""
    spec = _require_factor(factor_id)
    schema: dict[str, dict[str, Any]] = spec["params"]
    resolved: dict[str, int | float] = {name: rule["default"] for name, rule in schema.items()}
    if overrides is not None:
        if not isinstance(overrides, Mapping):
            raise ValueError(f"因子「{spec['name']}」({factor_id}) 的参数必须为对象")
        for name, value in overrides.items():
            if name not in schema:
                raise ValueError(f"因子「{spec['name']}」({factor_id}) 不支持参数：{name}")
            resolved[name] = _validate_param(spec, name, schema[name], value)
    if factor_id == "macd_hist_ratio" and resolved["fast"] >= resolved["slow"]:
        raise ValueError(
            f"因子「{spec['name']}」({factor_id}) 需满足 fast < slow，"
            f"收到 fast={resolved['fast']}、slow={resolved['slow']}"
        )
    return resolved


def normalize_factor_configs(factor_configs: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """校验并归一策略因子配置列表。

    每项 `{id, weight, direction?, params?}`：`direction` 省略时取注册表默认方向；
    `direction == 0`（观察方向）且权重 > 0 时报错「该因子需指定方向」；权重全 0 为非法配置。
    """
    if not factor_configs:
        raise ValueError("策略因子配置不能为空")
    normalized: list[dict[str, Any]] = []
    seen: set[str] = set()
    total_weight = 0.0
    for raw in factor_configs:
        if not isinstance(raw, Mapping):
            raise ValueError("策略因子配置项必须为对象")
        factor_id = raw.get("id")
        if not isinstance(factor_id, str) or not factor_id:
            raise ValueError("策略因子配置缺少因子 id")
        spec = _require_factor(factor_id)
        if factor_id in seen:
            raise ValueError(f"策略因子配置中存在重复因子：{factor_id}")
        seen.add(factor_id)

        if "weight" not in raw or raw["weight"] is None:
            raise ValueError(f"因子「{spec['name']}」({factor_id}) 缺少权重 weight")
        weight_raw = raw["weight"]
        if isinstance(weight_raw, bool) or not isinstance(weight_raw, numbers.Real) or not math.isfinite(float(weight_raw)):
            raise ValueError(f"因子「{spec['name']}」({factor_id}) 的权重 weight 必须为数值，收到 {weight_raw!r}")
        weight = float(weight_raw)
        if weight < 0:
            raise ValueError(f"因子「{spec['name']}」({factor_id}) 的权重不能为负数，收到 {weight_raw!r}")

        direction_raw = raw.get("direction")
        if direction_raw is None:
            direction = int(spec["direction"])
        else:
            if isinstance(direction_raw, bool) or direction_raw not in (-1, 0, 1):
                raise ValueError(f"因子「{spec['name']}」({factor_id}) 的 direction 只能为 +1 / 0 / -1")
            direction = int(direction_raw)
        if weight > 0 and direction == 0:
            raise ValueError(
                f"因子「{spec['name']}」({factor_id}) 为观察方向，权重 > 0 时该因子需指定方向（+1 或 -1）"
            )

        params_raw = raw.get("params")
        if params_raw is None:
            params_raw = {}
        if not isinstance(params_raw, Mapping):
            raise ValueError(f"因子「{spec['name']}」({factor_id}) 的 params 必须为对象")
        params = resolve_factor_params(factor_id, params_raw)

        total_weight += weight
        normalized.append({"id": factor_id, "weight": weight, "direction": direction, "params": params})

    if total_weight <= 0:
        raise ValueError("策略因子权重不能全部为 0")
    return normalized


# ---------------------------------------------------------------------------
# 单只标的时序计算工具
# ---------------------------------------------------------------------------


def _ffill(values: np.ndarray) -> np.ndarray:
    """前向填充 NaN：缺失日沿用前值（复权价平盘延续），开头 NaN 保持 NaN。"""
    out = np.asarray(values, dtype=float).copy()
    missing = ~np.isfinite(out)
    if not missing.any():
        return out
    indices = np.where(~missing, np.arange(out.size), 0)
    np.maximum.accumulate(indices, out=indices)
    return out[indices]


def _rolling_mean_valid(
    values: np.ndarray, valid: np.ndarray, window: int, min_valid: int
) -> np.ndarray:
    """窗口内有效值的均值；有效个数不足 `min_valid` 时为空。"""
    size = values.size
    out = np.full(size, np.nan)
    if window <= 0 or size < window:
        return out
    masked = np.where(valid, values, 0.0)
    counts = valid.astype(float)
    sum_prefix = np.concatenate(([0.0], np.cumsum(masked)))
    count_prefix = np.concatenate(([0.0], np.cumsum(counts)))
    window_sum = sum_prefix[window:] - sum_prefix[:-window]
    window_count = count_prefix[window:] - count_prefix[:-window]
    ok = window_count >= max(1, min_valid)
    computed = np.full(window_sum.shape, np.nan)
    computed[ok] = window_sum[ok] / window_count[ok]
    out[window - 1 :] = computed
    return out


def _rolling_std_valid(
    values: np.ndarray, valid: np.ndarray, window: int, min_valid: int
) -> np.ndarray:
    """窗口内有效值的样本标准差（ddof=1）；有效个数不足 `min_valid` 时为空。"""
    size = values.size
    out = np.full(size, np.nan)
    if window <= 0 or size < window:
        return out
    masked = np.where(valid, values, 0.0)
    counts = valid.astype(float)
    sum_prefix = np.concatenate(([0.0], np.cumsum(masked)))
    square_prefix = np.concatenate(([0.0], np.cumsum(masked * masked)))
    count_prefix = np.concatenate(([0.0], np.cumsum(counts)))
    window_sum = sum_prefix[window:] - sum_prefix[:-window]
    window_square = square_prefix[window:] - square_prefix[:-window]
    window_count = count_prefix[window:] - count_prefix[:-window]
    ok = window_count >= max(int(min_valid), 2)
    computed = np.full(window_sum.shape, np.nan)
    mean = window_sum[ok] / window_count[ok]
    variance = (window_square[ok] - window_sum[ok] * mean) / (window_count[ok] - 1.0)
    computed[ok] = np.sqrt(np.maximum(variance, 0.0))
    out[window - 1 :] = computed
    return out


def _adj_filled(ctx: dict[str, Any]) -> np.ndarray:
    filled = ctx.get("adj_filled")
    if filled is None:
        filled = _ffill(ctx["adj"])
        ctx["adj_filled"] = filled
    return filled


def _boll_arrays(ctx: dict[str, Any], params: dict[str, int | float]) -> dict[str, np.ndarray]:
    key = (int(params["window"]), float(params["width"]))
    cache = ctx.setdefault("boll_cache", {})
    if key not in cache:
        raw = indicators.boll_series(_adj_filled(ctx).tolist(), key[0], key[1])
        cache[key] = {name: np.asarray(values, dtype=float) for name, values in raw.items()}
    return cache[key]


def _compute_return(ctx: dict[str, Any], window: int) -> np.ndarray:
    adj = ctx["adj"]
    out = np.full(adj.size, np.nan)
    if window < adj.size:
        current = adj[window:]
        previous = adj[:-window]
        ok = np.isfinite(current) & np.isfinite(previous) & (previous > 0) & (current > 0)
        values = np.full(current.shape, np.nan)
        values[ok] = current[ok] / previous[ok] - 1.0
        out[window:] = values
    return out


def _compute_volatility(ctx: dict[str, Any], window: int) -> np.ndarray:
    adj = ctx["adj"]
    active = ctx["active"]
    size = adj.size
    returns = np.full(size, np.nan)
    if size >= 2:
        current = adj[1:]
        previous = adj[:-1]
        ok = active[1:] & np.isfinite(current) & np.isfinite(previous) & (previous > 0) & (current > 0)
        values = np.full(current.shape, np.nan)
        values[ok] = current[ok] / previous[ok] - 1.0
        returns[1:] = values
    return _rolling_std_valid(returns, np.isfinite(returns), window, min(MIN_VALID_DAYS, window))


def _compute_mean(ctx: dict[str, Any], column: str, window: int) -> np.ndarray:
    values = ctx[column]
    valid = ctx["active"] & np.isfinite(values)
    return _rolling_mean_valid(values, valid, window, min(MIN_VALID_DAYS, window))


def _compute_float_mktcap(ctx: dict[str, Any]) -> np.ndarray:
    close = ctx["close"]
    volume = ctx["volume"]
    turn = ctx["turn"]
    out = np.full(close.size, np.nan)
    ok = np.isfinite(close) & np.isfinite(volume) & np.isfinite(turn) & (turn > 0)
    out[ok] = close[ok] * volume[ok] / (turn[ok] / 100.0)
    return out


def _compute_reciprocal(ctx: dict[str, Any], column: str) -> np.ndarray:
    values = ctx[column]
    out = np.full(values.size, np.nan)
    ok = np.isfinite(values) & (values > 0)
    out[ok] = 1.0 / values[ok]
    return out


def _compute_boll_pct_b(ctx: dict[str, Any], params: dict[str, int | float]) -> np.ndarray:
    boll = _boll_arrays(ctx, params)
    adj = ctx["adj"]
    lower = boll["lower"]
    span = boll["upper"] - lower
    out = np.full(adj.size, np.nan)
    ok = np.isfinite(adj) & np.isfinite(span) & (span > 0)
    out[ok] = (adj[ok] - lower[ok]) / span[ok]
    return out


def _compute_boll_bandwidth(ctx: dict[str, Any], params: dict[str, int | float]) -> np.ndarray:
    boll = _boll_arrays(ctx, params)
    adj = ctx["adj"]
    mid = boll["mid"]
    span = boll["upper"] - boll["lower"]
    out = np.full(mid.size, np.nan)
    ok = np.isfinite(adj) & np.isfinite(mid) & np.isfinite(span) & (mid != 0)
    out[ok] = span[ok] / mid[ok]
    return out


def _compute_rsi(ctx: dict[str, Any], window: int) -> np.ndarray:
    adj = ctx["adj"]
    values = np.asarray(indicators.rsi_series(_adj_filled(ctx).tolist(), window), dtype=float)
    return np.where(np.isfinite(adj), values, np.nan)


def _compute_macd_hist_ratio(ctx: dict[str, Any], params: dict[str, int | float]) -> np.ndarray:
    adj = ctx["adj"]
    close = ctx["close"]
    result = indicators.macd_series(
        _adj_filled(ctx).tolist(),
        int(params["fast"]),
        int(params["slow"]),
        int(params["signal"]),
    )
    hist = np.asarray(result["hist"], dtype=float)
    out = np.full(adj.size, np.nan)
    ok = np.isfinite(adj) & np.isfinite(hist) & np.isfinite(close) & (close > 0)
    out[ok] = hist[ok] / close[ok]
    return out


def _compute_kdj_k(ctx: dict[str, Any], params: dict[str, int | float]) -> np.ndarray:
    adj = ctx["adj"]
    result = indicators.kdj_series(
        _ffill(ctx["adj_high"]).tolist(),
        _ffill(ctx["adj_low"]).tolist(),
        _adj_filled(ctx).tolist(),
        int(params["window"]),
        int(params["k_period"]),
        int(params["d_period"]),
    )
    k_values = np.asarray(result["k"], dtype=float)
    return np.where(np.isfinite(adj), k_values, np.nan)


def _compute_ma_pos(ctx: dict[str, Any], window: int) -> np.ndarray:
    adj = ctx["adj"]
    mean = (
        pd.Series(_adj_filled(ctx))
        .rolling(window, min_periods=window)
        .mean()
        .to_numpy(dtype=float)
    )
    out = np.full(adj.size, np.nan)
    ok = np.isfinite(adj) & np.isfinite(mean) & (mean != 0)
    out[ok] = adj[ok] / mean[ok] - 1.0
    return out


def _compute_range_pos(ctx: dict[str, Any], window: int) -> np.ndarray:
    adj = ctx["adj"]
    adj_low = ctx["adj_low"]
    adj_high = ctx["adj_high"]
    # 窗口内停牌/缺失日不参与高低点比较（不计入分母概念），不因一天缺行整段变空
    lowest = pd.Series(adj_low).rolling(window, min_periods=1).min().to_numpy(dtype=float)
    highest = pd.Series(adj_high).rolling(window, min_periods=1).max().to_numpy(dtype=float)
    span = highest - lowest
    out = np.full(adj.size, np.nan)
    ok = np.isfinite(adj) & np.isfinite(span) & (span > 0)
    out[ok] = (adj[ok] - lowest[ok]) / span[ok]
    return out


def _compute_factor(factor_id: str, ctx: dict[str, Any], params: dict[str, int | float]) -> np.ndarray:
    if factor_id in ("reversal_20", "momentum_60"):
        return _compute_return(ctx, int(params["window"]))
    if factor_id == "volatility_20":
        return _compute_volatility(ctx, int(params["window"]))
    if factor_id == "turnover_mean_20":
        return _compute_mean(ctx, "turn", int(params["window"]))
    if factor_id == "amount_mean_20":
        return _compute_mean(ctx, "amount", int(params["window"]))
    if factor_id == "float_mktcap":
        return _compute_float_mktcap(ctx)
    if factor_id == "ep":
        return _compute_reciprocal(ctx, "peTTM")
    if factor_id == "bp":
        return _compute_reciprocal(ctx, "pbMRQ")
    if factor_id == "sp":
        return _compute_reciprocal(ctx, "psTTM")
    if factor_id == "boll_pct_b":
        return _compute_boll_pct_b(ctx, params)
    if factor_id == "boll_bandwidth":
        return _compute_boll_bandwidth(ctx, params)
    if factor_id == "rsi_14":
        return _compute_rsi(ctx, int(params["window"]))
    if factor_id == "macd_hist_ratio":
        return _compute_macd_hist_ratio(ctx, params)
    if factor_id == "kdj_k":
        return _compute_kdj_k(ctx, params)
    if factor_id == "ma_pos":
        return _compute_ma_pos(ctx, int(params["window"]))
    if factor_id == "range_pos_60":
        return _compute_range_pos(ctx, int(params["window"]))
    raise ValueError(f"未知因子：{factor_id}")  # pragma: no cover - 已在入口校验


# ---------------------------------------------------------------------------
# 因子原始值批量计算
# ---------------------------------------------------------------------------


def compute_factor_values(
    frame: pd.DataFrame,
    factor_ids: Iterable[str] | None = None,
    params: Mapping[str, Mapping[str, Any]] | None = None,
    dates: Iterable[Any] | None = None,
) -> pd.DataFrame:
    """按输入行情计算因子原始值，返回 `date` / `code` / 各因子列（float，无效为 NaN）。

    参数
    ----
    frame
        长表行情，至少含 `date`、`code`、`tradestatus`，以及各因子所需列（见模块说明）；
        `(code, date)` 必须唯一。`date` 的全局去重升序构成交易日序列，窗口都按它取前 N 日。
    factor_ids
        要计算的因子 id；默认全部 16 个。
    params
        `{因子 id: {参数: 值}}` 覆盖默认参数。
    dates
        只对这些日期输出结果行（历史仍用 `frame` 全量数据）；缺省输出所有行。
        输出行与输入 `frame` 中命中的行顺序一致。
    """
    if not isinstance(frame, pd.DataFrame):
        raise ValueError("frame 必须为 pandas DataFrame")
    requested = list(FACTOR_IDS) if factor_ids is None else list(factor_ids)
    unique_ids: list[str] = []
    for factor_id in requested:
        _require_factor(factor_id)
        if factor_id not in unique_ids:
            unique_ids.append(factor_id)
    if not unique_ids:
        raise ValueError("至少需要一个因子 id")

    missing_base = [column for column in ("date", "code", "tradestatus") if column not in frame.columns]
    if missing_base:
        raise ValueError(f"因子计算缺少必需列：{'、'.join(missing_base)}")
    if any(factor_id in _ADJ_FACTORS for factor_id in unique_ids):
        has_adj = "adjClose" in frame.columns or (
            "close" in frame.columns and "back_factor" in frame.columns
        )
        if not has_adj:
            raise ValueError("因子计算缺少复权价：需要 adjClose 列，或同时提供 close 与 back_factor 列")
    columns = set(frame.columns)
    required: list[str] = []
    for factor_id in unique_ids:
        for column in _FACTOR_REQUIRED_COLUMNS[factor_id]:
            if column not in columns and column not in required:
                required.append(column)
    if any(factor_id in _ADJ_HIGH_LOW_FACTORS for factor_id in unique_ids):
        has_explicit_hl = {"adjHigh", "adjLow"} <= columns
        if not has_explicit_hl:
            for column in ("high", "low"):
                if column not in columns and column not in required:
                    required.append(column)
            has_scale = "back_factor" in columns or {"adjClose", "close"} <= columns
            if "high" in columns and "low" in columns and not has_scale and "back_factor" not in required:
                required.append("back_factor")
    if required:
        raise ValueError(f"因子计算缺少必需列：{'、'.join(required)}")

    overrides = {} if params is None else params
    if not isinstance(overrides, Mapping):
        raise ValueError("params 必须为 {因子 id: 参数} 映射")
    for factor_id in overrides:
        _require_factor(factor_id)
    resolved = {factor_id: resolve_factor_params(factor_id, overrides.get(factor_id)) for factor_id in unique_ids}

    if frame.empty:
        return pd.DataFrame(columns=["date", "code", *unique_ids])
    if frame.duplicated(subset=["code", "date"]).any():
        raise ValueError("行情数据存在重复的 (code, date)")

    working = frame if "isST" in frame.columns else frame.assign(isST=0.0)
    row_dates = working["date"].to_numpy()
    row_codes = working["code"].to_numpy()
    total_rows = len(working)

    # 交易日序列（升序去重）与每行所属的交易日下标；日期参数转成交易日下标再匹配
    date_codes, unique_dates = pd.factorize(row_dates, sort=True)
    pos_of_row = np.asarray(date_codes, dtype=np.intp)
    if (pos_of_row < 0).any():
        raise ValueError("行情数据存在缺失日期")
    if dates is None:
        selected = np.ones(total_rows, dtype=bool)
    else:
        wanted = {dates} if isinstance(dates, (str, bytes)) else set(dates)
        date_position = {value: index for index, value in enumerate(unique_dates)}
        wanted_positions = np.array(
            [date_position[value] for value in wanted if value in date_position], dtype=np.intp
        )
        selected = np.isin(pos_of_row, wanted_positions)
    output_positions = np.flatnonzero(selected)
    columns_out = ["date", "code", *unique_ids]
    if output_positions.size == 0:
        return pd.DataFrame(columns=columns_out)

    last_needed = int(pos_of_row[output_positions].max())
    size = last_needed + 1
    keep_row = pos_of_row <= last_needed

    # 数值列一次性转换；按所请求因子裁剪，避免为无关列做逐代码对齐
    available = set(working.columns)
    needed_columns: set[str] = {"tradestatus", "isST"}
    for factor_id in unique_ids:
        needed_columns.update(_FACTOR_REQUIRED_COLUMNS[factor_id])
        if factor_id in _ADJ_FACTORS:
            if "adjClose" in available:
                needed_columns.add("adjClose")
            else:
                needed_columns.update(("close", "back_factor"))
        if factor_id in _ADJ_HIGH_LOW_FACTORS:
            needed_columns.update(("adjHigh", "adjLow", "high", "low", "close", "back_factor", "adjClose"))
    numeric_columns: dict[str, np.ndarray] = {}
    for column in _ARRAY_COLUMNS:
        if column in needed_columns and column in available:
            series = working[column]
            if pd.api.types.is_numeric_dtype(series):
                values = series.to_numpy(dtype=float, na_value=np.nan)
            else:
                values = pd.to_numeric(series, errors="coerce").to_numpy(dtype=float)
            numeric_columns[column] = values

    factor_values = {factor_id: np.full(output_positions.size, np.nan) for factor_id in unique_ids}
    output_lookup = np.full(total_rows, -1, dtype=np.intp)
    output_lookup[output_positions] = np.arange(output_positions.size)

    code_codes, _ = pd.factorize(row_codes, sort=False)
    groups = pd.Series(np.arange(total_rows)).groupby(code_codes, sort=False).indices
    for group_rows in groups.values():
        rows = np.asarray(group_rows)
        rows = rows[keep_row[rows]]
        rows = rows[np.argsort(pos_of_row[rows], kind="stable")]
        positions = pos_of_row[rows]
        selected_outputs = output_lookup[rows]
        hit = selected_outputs >= 0
        if not hit.any():
            continue

        arrays: dict[str, np.ndarray] = {}
        for name, values in numeric_columns.items():
            aligned = np.full(size, np.nan)
            aligned[positions] = values[rows]
            arrays[name] = aligned

        active = arrays["tradestatus"] == 1.0
        is_st = arrays.get("isST")
        st_mask = is_st == 1.0 if is_st is not None else np.zeros(size, dtype=bool)
        present = np.zeros(size, dtype=bool)
        present[positions] = True
        bars_upto = np.cumsum(present)
        eligible = active & ~st_mask & (bars_upto >= MIN_HISTORY_BARS)

        target_dates = positions[hit]
        target_outputs = selected_outputs[hit]
        if not eligible[target_dates].any():
            continue

        if "adjClose" in arrays:
            adj_close = arrays["adjClose"]
        elif "close" in arrays and "back_factor" in arrays:
            adj_close = arrays["close"] * arrays["back_factor"]
        else:
            adj_close = np.full(size, np.nan)

        ctx: dict[str, Any] = {
            "adj": adj_close,
            "active": active,
            "eligible": eligible,
        }
        for name in ("close", "high", "low", "volume", "amount", "turn", "peTTM", "pbMRQ", "psTTM", "back_factor"):
            if name in arrays:
                ctx[name] = arrays[name]
        if "adjHigh" in arrays and "adjLow" in arrays:
            ctx["adj_high"] = arrays["adjHigh"]
            ctx["adj_low"] = arrays["adjLow"]
        elif "high" in arrays and "low" in arrays:
            if "adjClose" in arrays and "close" in arrays:
                # 与 adjClose 同一复权比例（对齐后复权因子），原始 back_factor 仅作缺价兜底
                with np.errstate(divide="ignore", invalid="ignore"):
                    scale = arrays["adjClose"] / arrays["close"]
                invalid = ~np.isfinite(scale)
                if "back_factor" in arrays:
                    scale = np.where(invalid, arrays["back_factor"], scale)
                    invalid = ~np.isfinite(scale)
                if invalid.any():
                    scale = np.where(invalid, np.nan, scale)
            elif "back_factor" in arrays:
                scale = arrays["back_factor"]
            else:  # pragma: no cover - 入口已校验列
                scale = np.full(size, np.nan)
            ctx["adj_high"] = arrays["high"] * scale
            ctx["adj_low"] = arrays["low"] * scale

        for factor_id in unique_ids:
            values = _compute_factor(factor_id, ctx, resolved[factor_id])
            values = np.where(eligible & np.isfinite(values), values, np.nan)
            factor_values[factor_id][target_outputs] = values[target_dates]

    data: dict[str, Any] = {
        "date": row_dates[output_positions],
        "code": row_codes[output_positions],
    }
    for factor_id in unique_ids:
        data[factor_id] = factor_values[factor_id]
    return pd.DataFrame(data, columns=columns_out)


# ---------------------------------------------------------------------------
# 横截面预处理：缩尾 → 位次得分 → 方向
# ---------------------------------------------------------------------------


def _to_float_array(values: pd.Series | Mapping[Any, Any] | Sequence[Any]) -> tuple[np.ndarray, pd.Index]:
    """转成 float ndarray（非有限值统一为 NaN）并保留原 index。"""
    source = values if isinstance(values, pd.Series) else pd.Series(values)
    try:
        data = np.array(source.to_numpy(), dtype=float, copy=True)
    except (TypeError, ValueError):
        numeric = pd.to_numeric(source, errors="coerce").to_numpy(dtype=float)
        data = np.array(numeric, dtype=float, copy=True)
    if not data.flags.writeable:  # pandas 3 的 to_numpy 可能返回只读视图
        data = data.copy()
    data[~np.isfinite(data)] = np.nan
    return data, source.index


def _clip_to_quantiles(data: np.ndarray, lower: float, upper: float, min_samples: int) -> np.ndarray:
    valid = data[np.isfinite(data)]
    if valid.size < min_samples:
        return data
    low_value = float(np.quantile(valid, lower))
    high_value = float(np.quantile(valid, upper))
    return np.clip(data, low_value, high_value)


def winsorize_cross_section(
    values: pd.Series | Mapping[Any, Any] | Sequence[Any],
    lower: float = WINSORIZE_LOWER,
    upper: float = WINSORIZE_UPPER,
    min_samples: int = WINSORIZE_MIN_SAMPLES,
) -> pd.Series:
    """按 1% / 99% 分位缩尾（超出者截断到分位值）；有效样本 <20 时原样返回。

    空值（NaN/None/非数值/非有限）保持为空且不参与分位计算；index 与空值位置不变。
    """
    data, index = _to_float_array(values)
    clipped = _clip_to_quantiles(data, lower, upper, min_samples)
    return pd.Series(clipped, index=index, dtype=float)


def preprocess_cross_section(
    values: pd.Series | Mapping[Any, Any] | Sequence[Any], direction: int
) -> pd.Series:
    """单个信号日单因子的横截面预处理，返回 0~1 位次得分（空值位置为 NaN）。

    顺序：剔除空值 → 缩尾（≥20 样本）→ 升序排名（并列平均名次）
    → `pct = (平均名次 − 1) / max(N − 1, 1)`（单样本或全同值 0.5）
    → `direction = +1` 取 `pct`、`−1` 取 `1 − pct`。`direction` 必须为 ±1。
    """
    if isinstance(direction, bool) or direction not in (1, -1):
        raise ValueError("因子方向必须为 +1 或 -1（观察方向因子需在策略中显式指定方向）")
    data, index = _to_float_array(values)
    result = np.full(data.size, np.nan)
    valid_mask = np.isfinite(data)
    count = int(valid_mask.sum())
    if count == 0:
        return pd.Series(result, index=index, dtype=float)
    if count == 1:
        result[valid_mask] = 0.5
        return pd.Series(result, index=index, dtype=float)

    clipped = _clip_to_quantiles(data, WINSORIZE_LOWER, WINSORIZE_UPPER, WINSORIZE_MIN_SAMPLES)
    ranks = (
        pd.Series(clipped[valid_mask])
        .rank(method="average", ascending=True)
        .to_numpy(dtype=float)
    )
    pct = (ranks - 1.0) / max(count - 1, 1)
    scores = pct if direction == 1 else 1.0 - pct
    result[valid_mask] = np.clip(scores, 0.0, 1.0)
    return pd.Series(result, index=index, dtype=float)


# ---------------------------------------------------------------------------
# 综合得分与批量入口
# ---------------------------------------------------------------------------


def composite_score(scores: pd.DataFrame, factor_configs: Sequence[Mapping[str, Any]]) -> pd.Series:
    """按策略因子配置把各因子得分合成综合得分 `S = Σ(wᵢ·sᵢ) / Σw_eff`。

    `scores` 为横截面得分表（index 为标的、列为因子 id，得分已做方向调整）；
    仅对权重 > 0 且得分非空的项求和，分母取有效项权重之和；全部为空则 S 为空。
    """
    configs = normalize_factor_configs(factor_configs)
    frame = scores if isinstance(scores, pd.DataFrame) else pd.DataFrame(scores)
    index = frame.index
    numerator = np.zeros(len(index), dtype=float)
    denominator = np.zeros(len(index), dtype=float)
    for config in configs:
        weight = config["weight"]
        if weight <= 0:
            continue
        factor_id = config["id"]
        if factor_id not in frame.columns:
            raise ValueError(f"缺少因子得分列：{factor_id}")
        values, _ = _to_float_array(frame[factor_id])
        valid = np.isfinite(values)
        numerator[valid] += weight * values[valid]
        denominator[valid] += weight
    with np.errstate(invalid="ignore", divide="ignore"):
        result = np.where(denominator > 0, numerator / np.where(denominator > 0, denominator, 1.0), np.nan)
    return pd.Series(result, index=index, dtype=float)


def compute_strategy_scores(
    frame: pd.DataFrame,
    factor_configs: Sequence[Mapping[str, Any]],
    signal_dates: Iterable[Any] | None = None,
    candidates: Mapping[str, Iterable[str]] | None = None,
) -> pd.DataFrame:
    """批量入口：窗口行情 + 策略因子配置 → 各信号日各标的的原始值、得分与综合得分。

    返回长表，列为 `date`、`code`、`score`（综合得分 S），之后按配置顺序每个因子一对
    `{factor_id}_raw`（原始因子值）与 `{factor_id}_score`（方向调整后的 0~1 位次得分）。
    输出行 = `frame` 中日期属于信号日的每一行；`signal_dates` 省略时对 `frame` 所有日期求值。

    `candidates` 可选：`{信号日: 候选代码集合}`。提供时每个信号日只在当日候选池内做
    缩尾、位次得分与综合得分合成（候选池外标的的得分列为 NaN，原始值仍保留）；
    不提供时按输入横截面全部标的打分（全市场口径）。
    """
    configs = normalize_factor_configs(factor_configs)
    factor_ids = [config["id"] for config in configs]
    overrides = {config["id"]: config["params"] for config in configs}
    raw = compute_factor_values(frame, factor_ids, params=overrides, dates=signal_dates)

    columns = ["date", "code", "score"]
    for factor_id in factor_ids:
        columns.extend([f"{factor_id}_raw", f"{factor_id}_score"])
    if raw.empty:
        return pd.DataFrame(columns=columns)

    total = len(raw)
    dates = raw["date"].to_numpy()
    codes = raw["code"].to_numpy()
    raw_arrays = {factor_id: raw[factor_id].to_numpy(dtype=float) for factor_id in factor_ids}
    score_arrays = {factor_id: np.full(total, np.nan) for factor_id in factor_ids}
    composite_values = np.full(total, np.nan)

    for date_key, group_positions in raw.groupby("date", sort=False).indices.items():
        positions = np.asarray(group_positions)
        if candidates is not None:
            allowed = {str(code) for code in candidates.get(str(date_key), ())}
            in_pool = np.fromiter(
                (str(code) in allowed for code in codes[positions]),
                dtype=bool,
                count=positions.size,
            )
            positions = positions[in_pool]
        if positions.size == 0:
            continue
        code_index = pd.Index(codes[positions])
        for config in configs:
            factor_id = config["id"]
            if config["direction"] == 0:
                # 权重为 0 的观察方向因子不参与打分（配置校验已保证权重 > 0 时方向必为 ±1）
                continue
            values = pd.Series(raw_arrays[factor_id][positions], index=code_index, dtype=float)
            score_arrays[factor_id][positions] = preprocess_cross_section(
                values, config["direction"]
            ).to_numpy(dtype=float)

        numerator = np.zeros(positions.size)
        denominator = np.zeros(positions.size)
        for config in configs:
            weight = config["weight"]
            if weight <= 0 or config["direction"] == 0:
                continue
            scored = score_arrays[config["id"]][positions]
            valid = np.isfinite(scored)
            numerator[valid] += weight * scored[valid]
            denominator[valid] += weight
        with np.errstate(invalid="ignore", divide="ignore"):
            composite_values[positions] = np.where(
                denominator > 0,
                numerator / np.where(denominator > 0, denominator, 1.0),
                np.nan,
            )

    data: dict[str, Any] = {"date": dates, "code": codes, "score": composite_values}
    for factor_id in factor_ids:
        data[f"{factor_id}_raw"] = raw_arrays[factor_id]
        data[f"{factor_id}_score"] = score_arrays[factor_id]
    return pd.DataFrame(data, columns=columns)
