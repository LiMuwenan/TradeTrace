# -*- coding: utf-8 -*-
"""交易计划的模板定义与默认参数（后端代码常量，不放 `config.toml`）。

口径来源：spec《quant 买卖闭环》「交易计划模板与默认参数」与
`.scratch/trade-plan/02-swing-plan-template.md`、`.scratch/trade-plan/03-grid-scope-and-metrics.md`、
`09-grid-levels-and-capital.md`。三套波段模板与网格模板都在本模块定义；
网格的上下沿 / 格距 / 适用性阈值与计算实现见 `app.services.grid`。

`calibration` 是发布元数据（不是数据库用户数据）：初始为 `uncalibrated`，
回测通过后由 13 号票按带日期校准报告回写默认值并更新为 `calibrated` / `failed`；
判定与原因分类统一由 `app.services.calibration` 负责。
"""
from __future__ import annotations

import copy
import math

from app.services import calibration
from app.services import grid as grid_rules

TEMPLATE_TYPE_SWING = "swing"
TEMPLATE_TYPE_GRID = "grid"
TEMPLATE_TYPE_LABELS = {TEMPLATE_TYPE_SWING: "波段", TEMPLATE_TYPE_GRID: "网格"}

CALIBRATED = calibration.CALIBRATED
UNCALIBRATED = calibration.UNCALIBRATED
FAILED = calibration.FAILED

TRAILING_MA_BREAK = "ma_break"
TRAILING_CHANDELIER = "chandelier"
TRAILING_DRAWDOWN = "drawdown"
TRAILING_TYPES = (TRAILING_MA_BREAK, TRAILING_CHANDELIER, TRAILING_DRAWDOWN)
TRAILING_TYPE_LABELS = {
    TRAILING_MA_BREAK: "跌破均线",
    TRAILING_CHANDELIER: "吊灯止损",
    TRAILING_DRAWDOWN: "最高收盘回撤",
}

TREND_BREAKOUT = "trend_breakout"
MA_PULLBACK = "ma_pullback"
OVERSOLD_REBOUND = "oversold_rebound"
GRID = "grid"


def _uncalibrated() -> dict:
    return calibration.uncalibrated()


def _param(
    name: str,
    label: str,
    kind: str,
    default: object,
    *,
    help_text: str,
    unit: str | None = None,
    minimum: float | None = None,
    maximum: float | None = None,
    step: float | None = None,
    options: tuple | list | None = None,
    option_labels: dict | None = None,
) -> dict:
    return {
        "name": name,
        "label": label,
        "type": kind,
        "default": default,
        "help": help_text,
        "unit": unit,
        "min": minimum,
        "max": maximum,
        "step": step,
        "options": list(options) if options is not None else None,
        "optionLabels": dict(option_labels) if option_labels is not None else None,
    }


def _shared_params() -> list[dict]:
    """全模板共用的不追高、时间止损与移动止盈参数。"""
    return [
        _param(
            "maxDeviationPct",
            "不追高偏离阈值",
            "number",
            10.0,
            unit="%",
            minimum=0.0,
            maximum=50.0,
            step=0.5,
            help_text="收盘偏离参照均线超过该百分比时本次不入场",
        ),
        _param(
            "deviationMaWindow",
            "偏离参照均线",
            "int",
            20,
            unit="交易日",
            minimum=5,
            maximum=60,
            step=1,
            help_text="计算收盘偏离度所用的均线窗口（默认 MA20）",
        ),
        _param(
            "timeStopDays",
            "时间止损天数",
            "int",
            10,
            unit="交易日",
            minimum=1,
            maximum=60,
            step=1,
            help_text="入场后 N 个交易日未达 +1R 离场",
        ),
        _param(
            "trailingType",
            "移动止盈口径",
            "enum",
            TRAILING_MA_BREAK,
            help_text="回测比较三种口径后定默认；建计划时可改",
            options=TRAILING_TYPES,
            option_labels=TRAILING_TYPE_LABELS,
        ),
        _param(
            "trailingMaWindow",
            "移动止盈均线",
            "enum",
            20,
            unit="交易日",
            help_text="收盘跌破 MA10 或 MA20 离场（口径为跌破均线时生效）",
            options=(10, 20),
        ),
        _param(
            "chandelierAtrMult",
            "吊灯止损 ATR 倍数",
            "number",
            2.5,
            unit="倍",
            minimum=1.0,
            maximum=5.0,
            step=0.1,
            help_text="持仓后最高收盘 − k × ATR(14)（口径为吊灯止损时生效）",
        ),
        _param(
            "trailingDrawdownPct",
            "最高收盘回撤比例",
            "number",
            8.0,
            unit="%",
            minimum=8.0,
            maximum=10.0,
            step=0.5,
            help_text="从持仓后最高收盘回撤该比例离场（口径为最高收盘回撤时生效）",
        ),
    ]


def _trend_params() -> list[dict]:
    """趋势过滤相关参数：仅趋势突破与均线到线回踩使用。"""
    return [
        _param(
            "trendMaWindow",
            "趋势过滤均线",
            "int",
            60,
            unit="交易日",
            minimum=20,
            maximum=120,
            step=1,
            help_text="收盘需在该均线上方且该均线不走下行",
        ),
        _param(
            "maSlopeLookback",
            "趋势均线斜率回看",
            "int",
            5,
            unit="交易日",
            minimum=1,
            maximum=20,
            step=1,
            help_text="今日趋势均线对比 N 个交易日前",
        ),
        _param(
            "maSlopeFlatPct",
            "趋势均线走平阈值",
            "number",
            0.0,
            unit="%",
            minimum=0.0,
            maximum=5.0,
            step=0.1,
            help_text="趋势均线相对变化不超过该百分比算走平；0 表示完全不变才算走平",
        ),
    ]


TEMPLATES: dict[str, dict] = {
    TREND_BREAKOUT: {
        "id": TREND_BREAKOUT,
        "label": "趋势突破",
        "type": TEMPLATE_TYPE_SWING,
        "typeLabel": TEMPLATE_TYPE_LABELS[TEMPLATE_TYPE_SWING],
        "description": (
            "收盘创 N 日新高且量比达标，趋势过滤要求收盘在 MA60 上方且 MA60 走平或上行；"
            "初始止损为收盘跌回前高下方。"
        ),
        "params": [
            _param(
                "breakoutWindow",
                "突破时间窗",
                "int",
                60,
                unit="交易日",
                minimum=10,
                maximum=120,
                step=1,
                help_text="收盘创 N 日新高（比较前 N 个交易日的最高收盘）",
            ),
            _param(
                "volumeWindow",
                "量比均量窗口",
                "int",
                5,
                unit="交易日",
                minimum=2,
                maximum=20,
                step=1,
                help_text="量比 = 当日成交量 ÷ 前 N 日均量（均值不含当日）",
            ),
            _param(
                "minVolumeRatio",
                "量比下限",
                "number",
                1.0,
                unit="倍",
                minimum=0.5,
                maximum=3.0,
                step=0.1,
                help_text="量比低于该值不入场",
            ),
            *_trend_params(),
            *_shared_params(),
        ],
        "calibration": _uncalibrated(),
    },
    MA_PULLBACK: {
        "id": MA_PULLBACK,
        "label": "均线到线回踩",
        "type": TEMPLATE_TYPE_SWING,
        "typeLabel": TEMPLATE_TYPE_LABELS[TEMPLATE_TYPE_SWING],
        "description": (
            "上升趋势中盘中触及 MA20 且为下探回升或上穿；趋势过滤同上，"
            "初始止损为收盘跌破 MA20。"
        ),
        "params": [
            _param(
                "pullbackMaWindow",
                "回踩均线窗口",
                "int",
                20,
                unit="交易日",
                minimum=5,
                maximum=60,
                step=1,
                help_text="盘中触及该均线且方向为下探回升或上穿",
            ),
            *_trend_params(),
            *_shared_params(),
        ],
        "calibration": _uncalibrated(),
    },
    OVERSOLD_REBOUND: {
        "id": OVERSOLD_REBOUND,
        "label": "超跌反弹",
        "type": TEMPLATE_TYPE_SWING,
        "typeLabel": TEMPLATE_TYPE_LABELS[TEMPLATE_TYPE_SWING],
        "description": (
            "N 日回撤达到阈值且当日收阳止跌；不加趋势过滤，"
            "初始止损用 k × ATR(14) 兜底。"
        ),
        "params": [
            _param(
                "oversoldWindow",
                "回撤时间窗",
                "int",
                20,
                unit="交易日",
                minimum=5,
                maximum=60,
                step=1,
                help_text="从前 N 个交易日的最高收盘算回撤（窗口不含当日）",
            ),
            _param(
                "oversoldThreshold",
                "回撤阈值",
                "number",
                15.0,
                unit="%",
                minimum=5.0,
                maximum=50.0,
                step=1.0,
                help_text="回撤达到该百分比才满足入场",
            ),
            _param(
                "atrStopMult",
                "初始止损 ATR 倍数",
                "number",
                2.0,
                unit="倍",
                minimum=0.5,
                maximum=5.0,
                step=0.1,
                help_text="初始止损 = 入场价 − k × ATR(14)",
            ),
            *_shared_params(),
        ],
        "calibration": _uncalibrated(),
    },
    GRID: {
        "id": GRID,
        "label": "网格",
        "type": TEMPLATE_TYPE_GRID,
        "typeLabel": TEMPLATE_TYPE_LABELS[TEMPLATE_TYPE_GRID],
        "description": (
            "以建计划时近 N 交易日最高价为上沿、最低价为下沿，格距 = k × ATR(14) "
            "自下沿等距排档（4–12 格）；计划资金等分每格并按 100 股向下取整，"
            "空仓起步逐格低买高卖。"
        ),
        "params": [
            _param(
                "rangeWindow",
                "上下沿统计窗口",
                "int",
                grid_rules.GRID_UPPER_LOWER_WINDOW,
                unit="交易日",
                minimum=20,
                maximum=120,
                step=1,
                help_text="上沿 = 近 N 交易日最高价，下沿 = 近 N 交易日最低价；与适用性区间判定同窗口",
            ),
            _param(
                "atrMultiplier",
                "格距系数 k（ATR 倍数）",
                "number",
                grid_rules.GRID_STEP_ATR_MULT,
                unit="倍",
                minimum=0.1,
                maximum=5.0,
                step=0.1,
                help_text="格距 = k × ATR(14)，自下沿起等距向上排档；格数超出 4–12 格时调整该系数",
            ),
            _param(
                "breakoutVariant",
                "破网变体",
                "enum",
                grid_rules.GRID_BREAKOUT_STOP_ADD,
                help_text="收盘跌破下沿后的处理：只停止加仓 / 停止加仓并在再跌 X% 时清仓 / 破下沿清仓",
                options=grid_rules.GRID_BREAKOUT_VARIANTS,
                option_labels=grid_rules.GRID_BREAKOUT_VARIANT_LABELS,
            ),
            _param(
                "breakoutDropPct",
                "破网再跌清仓比例 X",
                "number",
                grid_rules.GRID_BREAKOUT_DEFAULT_DROP_PCT,
                unit="%",
                minimum=0.5,
                maximum=50.0,
                step=0.5,
                help_text="变体为停止加仓并在再跌 X% 时清仓时生效：收盘跌破下沿 ×（1 − X%）清仓",
            ),
        ],
        "calibration": _uncalibrated(),
    },
}


def get_template(template_id: object) -> dict | None:
    if not isinstance(template_id, str):
        return None
    return TEMPLATES.get(template_id)


def public_templates() -> list[dict]:
    """可选的模板元数据（`failed` 的模板不出现）；返回深拷贝，调用方改不到常量。"""
    items: list[dict] = []
    for template in TEMPLATES.values():
        if template["calibration"]["status"] == FAILED:
            continue
        params = copy.deepcopy(template["params"])
        items.append(
            {
                "id": template["id"],
                "label": template["label"],
                "type": template["type"],
                "typeLabel": template["typeLabel"],
                "description": template["description"],
                "params": params,
                "defaults": {spec["name"]: spec["default"] for spec in params},
                "calibration": copy.deepcopy(template["calibration"]),
            }
        )
    return items


def _validate_value(spec: dict, value: object) -> object:
    name = spec["name"]
    label = spec["label"]
    kind = spec["type"]

    if kind == "enum":
        options = spec["options"] or []
        matched = next(
            (
                option
                for option in options
                if not isinstance(value, bool) and value == option
            ),
            None,
        )
        if matched is None:
            allowed = " / ".join(str(option) for option in options)
            raise ValueError(f"{label}（{name}）应为 {allowed} 之一")
        return matched

    if kind == "int":
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f"{label}（{name}）必须是整数")
        number: float | int = value
    elif kind == "number":
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(float(value))
        ):
            raise ValueError(f"{label}（{name}）必须是数字")
        number = float(value)
    else:  # pragma: no cover - 模板常量写错类型才会走到
        raise ValueError(f"参数 {name} 的类型不合法")

    minimum, maximum = spec["min"], spec["max"]
    if minimum is not None and number < minimum:
        raise ValueError(f"{label}（{name}）不得小于 {minimum:g}")
    if maximum is not None and number > maximum:
        raise ValueError(f"{label}（{name}）不得大于 {maximum:g}")
    return number


_GRID_PARAM_ALIASES = {
    "breakoutMode": "breakoutVariant",
    "breakoutRule": "breakoutVariant",
    "breakdownAction": "breakoutVariant",
    "breakdownVariant": "breakoutVariant",
    "breakoutClearPct": "breakoutDropPct",
    "breakoutExtraDropPct": "breakoutDropPct",
    "breakdownClearPct": "breakoutDropPct",
    "extraDropPct": "breakoutDropPct",
}
_GRID_VARIANT_ALIASES = {
    "stop": grid_rules.GRID_BREAKOUT_STOP_ADD,
    "stop_adding": grid_rules.GRID_BREAKOUT_STOP_ADD,
    "stop_add_only": grid_rules.GRID_BREAKOUT_STOP_ADD,
    "stop_clear": grid_rules.GRID_BREAKOUT_STOP_AND_CLEAR,
    "stop_then_clear": grid_rules.GRID_BREAKOUT_STOP_AND_CLEAR,
    "stop_add_and_clear": grid_rules.GRID_BREAKOUT_STOP_AND_CLEAR,
    "clear": grid_rules.GRID_BREAKOUT_CLEAR_ON_BREAK,
    "clear_at_break": grid_rules.GRID_BREAKOUT_CLEAR_ON_BREAK,
    "breakout_clear": grid_rules.GRID_BREAKOUT_CLEAR_ON_BREAK,
}


def resolve_params(template: dict, overrides: object) -> dict:
    """补全默认值并校验参数；未知参数、类型不符、越界都抛 `ValueError`（消息可展示）。"""
    if overrides is None:
        overrides = {}
    if not isinstance(overrides, dict):
        raise ValueError("params 必须是对象")

    if template.get("id") == GRID:
        translated = {
            key: value
            for key, value in overrides.items()
            if key not in _GRID_PARAM_ALIASES
        }
        for key, value in overrides.items():
            canonical = _GRID_PARAM_ALIASES.get(key)
            if canonical and canonical not in translated:
                translated[canonical] = value
        overrides = translated
        if isinstance(overrides.get("breakoutVariant"), str):
            overrides["breakoutVariant"] = _GRID_VARIANT_ALIASES.get(
                overrides["breakoutVariant"], overrides["breakoutVariant"]
            )

    specs = {spec["name"]: spec for spec in template["params"]}
    unknown = sorted(set(overrides) - set(specs))
    if unknown:
        raise ValueError(f"未知参数：{'、'.join(unknown)}")

    resolved: dict = {}
    for name, spec in specs.items():
        value = overrides.get(name, spec["default"])
        resolved[name] = _validate_value(spec, value)
    return resolved
