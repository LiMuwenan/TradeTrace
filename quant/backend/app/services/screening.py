# -*- coding: utf-8 -*-
"""股票筛选：方案定义、横截面条件编排、排序与结果组装。

边界（ADR 0013）：
- 只读行情，不写 alert_rule / rule_state_event，不产生预警或推送；
- 条件判定复用 `signals.signal_at`，与规则求值保持同一套窗口/复权/停牌口径；
- 全市场读取走 storage 的 `window_frame`，本模块不拼 SQL。
"""
from __future__ import annotations

import copy
import math
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

import numpy as np
import pandas as pd

from app.config import Settings
from app.services import calibration, industry, industry_valuation, why
from app.services.signals import (
    TOUCH_CROSS_DOWN,
    TOUCH_CROSS_UP,
    TOUCH_DOWN,
    TOUCH_LABELS,
    TOUCH_NONE,
    TOUCH_UP,
    signal_at,
    touch_type,
    trading_bars,
)
from app.storage.parquet_store import MarketDataError, ParquetStore

TREND = "trend"
OVERSOLD = "oversold"
VOLUME = "volume"
VALUE = "value"
MA_TOUCH = "ma_touch"

# 方向看当日与均线的关系（四态），不看收盘落在哪一侧：那是 closeSide 的职责，
# 混用会把「下探回升」错判成向上。
SIDE_ANY = "any"
SIDE_UP = "up"
SIDE_DOWN = "down"
SIDE_LABELS = {SIDE_ANY: "任一", SIDE_UP: "上穿", SIDE_DOWN: "下穿"}
SIDE_TOUCH_TYPES = {
    SIDE_UP: (TOUCH_CROSS_UP, TOUCH_UP),
    SIDE_DOWN: (TOUCH_CROSS_DOWN, TOUCH_DOWN),
}


# 硬过滤的门槛必须先于 PRESETS 定义：方案说明里的数值直接取这些常量，
# 改阈值只改一处，说明不会留下旧数字（04 号票）。
MIN_BARS = 60
MIN_AMOUNT = 50_000_000.0
MIN_CLOSE = 2.0
MAX_ITEMS = 100
# 量比的分母窗口：当日成交量 ÷ 前 N 日均量（不含当日）。方案说明里的「前 5 日均量」
# 必须由它拼，07 号票的断言拿这一处当唯一来源。
VOLUME_AVG_WINDOW = 5
VOLUME_WINDOW = 20
VOLUME_MAX_POSITION = 0.3
VOLUME_MIN_TURN = 2.0
# 涨跌停按板块限幅判断，容差留给「刚好贴板」的四舍五入
LIMIT_TOLERANCE = 0.05
LIMIT_MAIN = 10.0
LIMIT_GROWTH = 20.0
LIMIT_BJ = 30.0
VALUE_MIN_PE = 3.0
VALUE_SHELL_QUANTILE = 0.3
VALUE_PCT_OPTIONS = (20, 30)
VALUE_DEFAULT_PCT = VALUE_PCT_OPTIONS[0]
# 「比较范围」：全市场（默认）或同行业。同一套低估值逻辑换比较范围，不新增第 6 个预设
SCOPE_MARKET = "market"
SCOPE_INDUSTRY = "industry"
SCOPE_OPTIONS = (SCOPE_MARKET, SCOPE_INDUSTRY)
SCOPE_DEFAULT = SCOPE_MARKET
SCOPE_LABELS = {SCOPE_MARKET: "全市场", SCOPE_INDUSTRY: "行业内"}

_MIN_AMOUNT_WAN = int(MIN_AMOUNT / 10_000)

# 五个方案共用的前置硬过滤：措辞与数值只写一次，替换掉各方案自说一套的写法
HARD_FILTERS: tuple[str, ...] = (
    "剔除 ST 股（当日 isST 不为 0 即排除）",
    "剔除当日停牌（tradestatus 不为 1 即排除）",
    f"库内至少 {MIN_BARS} 根 K 线（数据不足的不参与，不等于上市天数）",
    f"当日成交额 ≥ {_MIN_AMOUNT_WAN} 万元",
    f"当日收盘 ≥ {MIN_CLOSE:g} 元",
)

# 四态用中文名拼一处，说明面板与 `TOUCH_LABELS` 不会各写一套
_TOUCH_WORDS = "、".join(
    TOUCH_LABELS[touch] for touch in (TOUCH_CROSS_UP, TOUCH_CROSS_DOWN, TOUCH_UP, TOUCH_DOWN)
)

PRESETS: dict[str, dict] = {
    TREND: {
        "id": TREND,
        "label": "趋势突破",
        "description": "收盘创 N 日新高，仍有资金承接",
        "explain": {
            "conditions": [
                "收盘创 N 日新高：当日后复权收盘 > 前 N 个交易日的最高后复权收盘（窗口不含当日）",
                f"量比 ≥ 1.0：当日成交量 ÷ 前 {VOLUME_AVG_WINDOW} 日均量（均值不含当日），"
                "用来排除无量突破",
            ],
            "filters": list(HARD_FILTERS),
            "ranking": f"按突破幅度升序（越贴近前高越靠前），同幅度按成交额降序；最多展示 {MAX_ITEMS} 只",
            "notFor": "找刚启动的低位股，或判断突破之后还能涨多少；创出新高不等于继续上涨",
            "caveats": [
                "只用收盘价比较：盘中创出新高、收盘跌回前高之下不算命中",
                "突破幅度可能只有零点几个百分点，刚过前高也会入选",
                "量比用原始成交量、不复权；时间窗取 N 时实际需要 N+1 根 K 线",
            ],
        },
        "defaults": {"n": 60},
        "calibration": calibration.uncalibrated(),
        "params": [
            {
                "name": "n",
                "label": "时间窗",
                "type": "enum",
                "options": [20, 60],
                "default": 60,
            }
        ],
    },
    OVERSOLD: {
        "id": OVERSOLD,
        "label": "超跌反弹",
        "description": "跌得深，且今天出现止跌",
        "explain": {
            "conditions": [
                "回撤达到阈值：前 N 日最高后复权收盘较当日后复权收盘的跌幅 ≥ 回撤阈值（单位 %，窗口不含当日）",
                "当日涨跌幅 > 0：今天必须是上涨的",
                "当日收盘 > 当日开盘：收阳线作为止跌确认，这条是筛选专属，规则里的「超跌」没有",
            ],
            "filters": list(HARD_FILTERS),
            "ranking": f"按回撤幅度降序，同幅度按成交额降序；最多展示 {MAX_ITEMS} 只",
            "notFor": "判断底部是否成立；止跌一天不等于趋势反转",
            "caveats": [
                "回撤从 N 日最高收盘算起，不是从历史最高点算起",
                "止跌确认（涨跌幅 > 0 且收盘 > 开盘）是筛选专属条件，与「超跌」预警的判定不同",
            ],
        },
        "defaults": {"n": 20, "threshold": 15},
        "calibration": calibration.uncalibrated(),
        "params": [
            {
                "name": "n",
                "label": "时间窗",
                "type": "enum",
                "options": [20, 60],
                "default": 20,
            },
            {
                "name": "threshold",
                "label": "回撤阈值",
                "type": "number",
                "min": 10,
                "max": 30,
                "step": 5,
                "default": 15,
            },
        ],
    },
    VOLUME: {
        "id": VOLUME,
        "label": "放量异动",
        "description": "今天关注度突变，位置不高",
        "explain": {
            "conditions": [
                f"量比 ≥ 量比下限：当日成交量 ÷ 前 {VOLUME_AVG_WINDOW} 日均量（均值不含当日）",
                "当日涨跌幅 > 0：今天必须是上涨的",
                f"换手率 ≥ {VOLUME_MIN_TURN:.1f}%",
                f"收盘位于近 {VOLUME_WINDOW} 日区间的下 {VOLUME_MAX_POSITION * 100:.0f}%："
                "区间取后复权最高与最低，位置 =（当日后复权收盘 − 区间最低）÷（区间最高 − 区间最低）",
                "剔除当日涨跌停与当日除权：除权日的价格与成交不可比",
            ],
            "filters": list(HARD_FILTERS),
            "ranking": f"按量比降序，同量比按成交额降序；最多展示 {MAX_ITEMS} 只",
            "notFor": "当买入信号看；放量也可能是出货，方向并不确定",
            "caveats": [
                "这是关注度雷达，不代表看多",
                f"成交量用原始值、不复权；均量窗口 {VOLUME_AVG_WINDOW} 个交易日，不含当日",
                f"涨跌停按板块限幅判断：主板 {LIMIT_MAIN:g}%、创业板与科创板 {LIMIT_GROWTH:g}%、"
                f"北交所 {LIMIT_BJ:g}%，留 {LIMIT_TOLERANCE:g} 个百分点容差",
            ],
        },
        "defaults": {"k": 2.5},
        "calibration": calibration.uncalibrated(),
        "params": [
            {
                "name": "k",
                "label": "量比下限",
                "type": "enum",
                "options": [2, 2.5, 3, 5],
                "default": 2.5,
            }
        ],
    },
    VALUE: {
        "id": VALUE,
        "label": "低估值",
        "description": "盈利为正，E/P 或行业 PE 百分位处于低档",
        "explain": {
            "conditions": [
                f"PE(TTM) > 0 且 ≥ {VALUE_MIN_PE:g}，PB(MRQ) > 0，PCF(TTM) > 0：三个估值都为正才算可比",
                f"剔除估算市值最小的 {VALUE_SHELL_QUANTILE * 100:.0f}%：先切掉尾部，避免小盘股把分位拉偏",
                f"按 E/P（= 1 ÷ PE）降序取前 {VALUE_DEFAULT_PCT}% 作为结果，参数可放宽到 {VALUE_PCT_OPTIONS[-1]}%",
            ],
            "filters": list(HARD_FILTERS),
            "ranking": f"按 E/P 降序，同 E/P 按成交额降序；先取前 {VALUE_DEFAULT_PCT}% 再截到 {MAX_ITEMS} 只",
            "notFor": (
                "无行业分类，结果可能偏向金融/地产/建筑；"
                "要按同行业比贵贱，把「比较范围」切到「行业内」"
            ),
            "caveats": [
                "市值用 收盘价 × 股本（成交量 ÷ 换手率）估算，不是流通市值口径",
                "E/P 是 PE 的倒数，不是股息率；E/P 越大只说明相对价格越便宜",
            ],
        },
        # 比较范围切换后判定与排序都变，说明必须跟着变——两套文案放在同一处，
        # 前端按当前 scope 取，不在页面里拼业务口径（05 号票）
        "explainByScope": {
            SCOPE_INDUSTRY: {
                "conditions": [
                    "按所属一级行业算 PE 百分位：只在同行业的盈利股里排队，0 最小、100 最大",
                    f"取行业 PE 百分位 ≤ 分位的股票；亏损股没有 PE 百分位，改用 PB 百分位判定并恒排末尾",
                    f"行业估值样本不足 {industry_valuation.MIN_SAMPLES} 只时不出百分位，该行业本期没有结果",
                ],
                "filters": list(HARD_FILTERS),
                "ranking": (
                    f"按行业 PE 百分位升序（越便宜越靠前），同百分位按成交额降序、再按代码；"
                    f"最多展示 {MAX_ITEMS} 只"
                ),
                "notFor": "只在同一行业内比较，不跨行业比贵贱；行业归属取当前快照，不是历史分位",
                "caveats": [
                    "百分位在「当日交易中且 PE(TTM) > 0」的同行里排，不剔 ST、不限成交额、不要求 K 线长度",
                    f"行业内比较不剔除最小 {VALUE_SHELL_QUANTILE * 100:.0f}% 市值：行业之间市值结构差异太大，"
                    "再剔三成等于删掉半个行业",
                ],
            }
        },
        "defaults": {"scope": SCOPE_DEFAULT, "pct": VALUE_DEFAULT_PCT},
        "calibration": calibration.uncalibrated(),
        # 范围在前、分位在后：`pct` 的标签按 scope 变（前 N% / 百分位上限），
        # 先选范围再读阈值才读得通，页面按这个数组顺序出控件
        "params": [
            {
                "name": "scope",
                "label": "比较范围",
                "type": "enum",
                "options": list(SCOPE_OPTIONS),
                "default": SCOPE_DEFAULT,
            },
            {
                "name": "pct",
                "label": "分位",
                "type": "enum",
                "options": list(VALUE_PCT_OPTIONS),
                "default": VALUE_DEFAULT_PCT,
            },
        ],
    },
    MA_TOUCH: {
        "id": MA_TOUCH,
        "label": "均线到线",
        "description": "当日盘中碰到所选均线，按触碰方向列出",
        "explain": {
            "conditions": [
                "均线到线 = 当日振幅盖住均线：后复权最低 ≤ 均线 ≤ 后复权最高",
                f"方向看当日后复权开盘价落在均线哪一侧，结果分四种：{_TOUCH_WORDS}",
                "振幅整段落在均线一侧时（跳空），回退用「昨收 vs 昨日均线」判方向",
                f"按方向收窄时：「{SIDE_LABELS[SIDE_UP]}」同时含「{TOUCH_LABELS[TOUCH_UP]}」，"
                f"「{SIDE_LABELS[SIDE_DOWN]}」同时含「{TOUCH_LABELS[TOUCH_DOWN]}」",
            ],
            "filters": list(HARD_FILTERS),
            "ranking": f"收盘站上均线的优先，其次按成交额降序；四种方向都会列出，最多展示 {MAX_ITEMS} 只",
            "notFor": "判断支撑压力强弱或偏离幅度；触线后是否反弹是另一回事",
            "caveats": [
                "不设阈值：判断的是「有没有碰到」，不是「偏离达到某个百分比」",
                "日线只有 OHLC，还原不了盘中先后顺序；同日先跌破又拉回只记一次",
                "均线含当日，看 MA60 时要 61 根 K 线才判得出方向",
            ],
        },
        "defaults": {"window": 20, "side": "any"},
        "calibration": calibration.uncalibrated(),
        "params": [
            {
                "name": "window",
                "label": "均线",
                "type": "enum",
                "options": [5, 20, 60],
                "default": 20,
            },
            {
                "name": "side",
                "label": "方向",
                "type": "enum",
                "options": [SIDE_ANY, SIDE_UP, SIDE_DOWN],
                "default": SIDE_ANY,
            },
        ],
    },
}


class ScreeningError(Exception):
    """筛选业务异常基类。"""


class UnknownPreset(ScreeningError):
    pass


class InvalidScreenParam(ScreeningError):
    pass


class NoMarketData(ScreeningError):
    pass


class MarketDataUnavailable(ScreeningError):
    pass


@dataclass(frozen=True)
class _TrendRule:
    """给共享内核的最小规则形状：趋势突破只用到 window。"""

    window: int
    type: str = "breakout"
    threshold: float | None = None


@dataclass(frozen=True)
class _OversoldRule:
    """超跌反弹复用共享内核的 oversold 分支。"""

    window: int
    threshold: float
    type: str = "oversold"


@dataclass(frozen=True)
class _VolumeRule:
    """量比复用共享内核的 volume_surge 分支，避免选股另写一套均量逻辑。"""

    window: int = VOLUME_AVG_WINDOW
    threshold: float = 1.0
    type: str = "volume_surge"


@dataclass(frozen=True)
class _Window:
    """一段已完成停牌/复权清洗、按 code/date 排序的横截面窗口。"""

    frame: pd.DataFrame
    codes: np.ndarray
    starts: np.ndarray
    ends: np.ndarray
    adj: np.ndarray
    adj_high: np.ndarray
    adj_low: np.ndarray
    volume: np.ndarray
    amount: np.ndarray
    close: np.ndarray
    open: np.ndarray
    pct_chg: np.ndarray
    turn: np.ndarray
    back_factor: np.ndarray
    pe_ttm: np.ndarray
    pb_mrq: np.ndarray
    pcf_ncf_ttm: np.ndarray
    is_st: np.ndarray
    dates: np.ndarray


def list_presets() -> dict:
    """返回已注册方案的元数据；后续预设按同一形状追加。"""
    return {"items": [copy.deepcopy(meta) for meta in PRESETS.values()]}


def clear_cache() -> None:
    """测试与运维用的缓存清理入口。"""
    _cached_run.cache_clear()


def run_preset(
    settings: Settings,
    preset_id: str,
    params: dict[str, Any] | None = None,
    *,
    names: dict[str, str] | None = None,
) -> dict:
    """跑一套方案，返回 API 响应里的 `data`。"""
    if preset_id not in PRESETS:
        raise UnknownPreset(f"未知筛选方案：{preset_id}")

    params_tuple = _normalize_params(settings, preset_id, params)
    store = ParquetStore(settings.parquet_dir)
    try:
        trade_date = store.latest_date()
    except MarketDataError as exc:
        raise MarketDataUnavailable("行情数据暂不可读，请稍后重试") from exc
    if trade_date is None:
        raise NoMarketData("该交易日没有行情数据")

    try:
        data = copy.deepcopy(
            _cached_run(
                str(settings.parquet_dir),
                str(settings.meta_dir),
                trade_date,
                preset_id,
                params_tuple,
            )
        )
    except MarketDataError as exc:
        raise MarketDataUnavailable("行情数据暂不可读，请稍后重试") from exc

    for item in data["items"]:
        item["name"] = (names or {}).get(item["code"], "")
    return data


def _normalize_params(
    settings: Settings, preset_id: str, params: dict[str, Any] | None
) -> tuple[int | float | str, ...]:
    """把请求参数收敛成缓存 key 用的元组；`side` 是字符串，注解必须容得下它。"""
    if preset_id == TREND:
        return (_choice_int(params, _param_spec(TREND, "n")),)
    if preset_id == OVERSOLD:
        return (
            _choice_int(params, _param_spec(OVERSOLD, "n")),
            _threshold(params, _param_spec(OVERSOLD, "threshold")),
        )
    if preset_id == VOLUME:
        return (_choice_float(params, _param_spec(VOLUME, "k")),)
    if preset_id == VALUE:
        scope = _scope(params, _param_spec(VALUE, "scope"))
        # 缓存键带上行业快照版本：导入新分类后必须重算，不能吃旧缓存
        version = industry.snapshot(settings.meta_dir).version if scope == SCOPE_INDUSTRY else 0
        return (_choice_int(params, _param_spec(VALUE, "pct")), scope, version)
    if preset_id == MA_TOUCH:
        return (
            _choice_int(params, _param_spec(MA_TOUCH, "window")),
            _side(params, _param_spec(MA_TOUCH, "side")),
        )
    raise UnknownPreset(f"未知筛选方案：{preset_id}")


def _param_spec(preset_id: str, name: str) -> dict:
    return next(param for param in PRESETS[preset_id]["params"] if param["name"] == name)


def _choice_int(params: dict[str, Any] | None, spec: dict) -> int:
    raw = (params or {}).get(spec["name"], spec["default"])
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise InvalidScreenParam(_choice_message(spec)) from exc
    if value not in spec["options"]:
        raise InvalidScreenParam(_choice_message(spec))
    return value


def _choice_message(spec: dict) -> str:
    return f"{spec['label']}应为 {' 或 '.join(str(value) for value in spec['options'])}"


def _choice_float(params: dict[str, Any] | None, spec: dict) -> float:
    raw = (params or {}).get(spec["name"], spec["default"])
    try:
        value = float(raw)
    except (TypeError, ValueError) as exc:
        raise InvalidScreenParam(_choice_message(spec)) from exc
    if value not in spec["options"]:
        raise InvalidScreenParam(_choice_message(spec))
    return value


def _threshold(params: dict[str, Any] | None, spec: dict) -> float:
    raw = (params or {}).get(spec["name"], spec.get("default", 15))
    try:
        value = float(raw)
    except (TypeError, ValueError) as exc:
        raise InvalidScreenParam(_threshold_message(spec)) from exc
    if value < spec.get("min", 10) or value > spec.get("max", 30):
        raise InvalidScreenParam(_threshold_message(spec))
    return value


def _threshold_message(spec: dict) -> str:
    return f"{spec['label']}应为 {spec.get('min', 10):g}–{spec.get('max', 30):g}"


def _side(params: dict[str, Any] | None, spec: dict) -> str:
    """方向只有 any / up / down 三个值；报错给中文词，不把原始取值抛给用户。"""
    raw = (params or {}).get(spec["name"], spec["default"])
    value = "" if raw is None else str(raw)
    if value not in spec["options"]:
        raise InvalidScreenParam(f"方向应为 {' 或 '.join(SIDE_LABELS.values())}")
    return value


def _scope(params: dict[str, Any] | None, spec: dict) -> str:
    """比较范围只有 market / industry；非法值静默回落全市场，不报错。

    票面要求「非法值回落全市场并清参」：地址里的脏参数不该把整页卡在错误提示上，
    回落之后页面会把 `scope=market` 写回地址，脏值自然消失。
    """
    raw = (params or {}).get(spec["name"], spec["default"])
    value = "" if raw is None else str(raw)
    return value if value in spec["options"] else spec["default"]


@lru_cache(maxsize=128)
def _cached_run(
    parquet_dir: str,
    meta_dir: str,
    trade_date: str,
    preset_id: str,
    params: tuple[int | float | str, ...],
) -> dict:
    store = ParquetStore(parquet_dir)
    if preset_id == TREND:
        return _run_trend(store, trade_date, int(params[0]))
    if preset_id == OVERSOLD:
        return _run_oversold(store, trade_date, int(params[0]), float(params[1]))
    if preset_id == VOLUME:
        return _run_volume(store, trade_date, float(params[0]))
    if preset_id == VALUE:
        return _run_value(store, meta_dir, trade_date, int(params[0]), str(params[1]))
    if preset_id == MA_TOUCH:
        return _run_ma_touch(store, trade_date, int(params[0]), str(params[1]))
    raise UnknownPreset(f"未知筛选方案：{preset_id}")


def _load_window(store: ParquetStore, trade_date: str, lookback: int) -> _Window:
    frame = store.window_frame(trade_date, lookback)
    if frame.empty:
        raise NoMarketData("该交易日没有行情数据")

    # 与 trading_bars 同口径地剔停牌与缺后复权价的行，再按 code/date 排序。
    frame = frame[frame["tradestatus"] == 1]
    frame = frame[frame["adjClose"].notna()].sort_values(["code", "date"], kind="mergesort")
    if frame.empty:
        raise NoMarketData("该交易日没有行情数据")

    codes = frame["code"].to_numpy()
    changes = np.flatnonzero(codes[1:] != codes[:-1]) + 1
    return _Window(
        frame=frame,
        codes=codes,
        starts=np.r_[0, changes],
        ends=np.r_[changes, len(codes)],
        adj=frame["adjClose"].to_numpy(dtype=float),
        adj_high=frame["adjHigh"].to_numpy(dtype=float),
        adj_low=frame["adjLow"].to_numpy(dtype=float),
        volume=frame["volume"].to_numpy(dtype=float),
        amount=frame["amount"].to_numpy(dtype=float),
        close=frame["close"].to_numpy(dtype=float),
        open=frame["open"].to_numpy(dtype=float),
        pct_chg=frame["pctChg"].to_numpy(dtype=float),
        turn=frame["turn"].to_numpy(dtype=float),
        back_factor=frame["back_factor"].to_numpy(dtype=float),
        pe_ttm=frame["peTTM"].to_numpy(dtype=float),
        pb_mrq=frame["pbMRQ"].to_numpy(dtype=float),
        pcf_ncf_ttm=frame["pcfNcfTTM"].to_numpy(dtype=float),
        is_st=frame["isST"].to_numpy(),
        dates=frame["date"].to_numpy(),
    )


def _in_universe(window: _Window, last: int, trade_date: str) -> bool:
    if window.dates[last] != trade_date:
        return False
    if window.is_st[last] != 0:
        return False
    if not np.isfinite(window.amount[last]) or window.amount[last] < MIN_AMOUNT:
        return False
    if not np.isfinite(window.close[last]) or window.close[last] < MIN_CLOSE:
        return False
    return True


def _item(code: str, latest: dict, evidence: str, why_items: list[dict]) -> dict:
    return {
        "code": code,
        "name": "",
        "close": _number(latest.get("close")),
        "pctChg": _number(latest.get("pctChg")),
        "amount": _number(latest.get("amount")),
        "turn": _number(latest.get("turn")),
        "evidence": evidence,
        # 与 `evidence` 同一批数值派生：改判定只改一处，两处数字不会对不上
        "why": why_items,
    }


def _filter_why(
    *,
    code: str,
    latest: dict,
    ex_rights: bool,
    turn_gate: float | None = None,
    limit_gate: bool = False,
) -> list[dict]:
    """行级过滤结论：这一行是被哪些过滤条件放行的。

    四项里只有成交额是所有方案共用的硬过滤；换手率、涨跌停、除权日是放量方案自己的剔除
    条件（GLOSSARY「硬过滤」只指五条共用前置），所以这里不叫「硬过滤」。
    `turn_gate` 为空、`limit_gate` 为假时照实写「本方案不使用」，`passed` 留空——
    给没参与判定的条件打对勾，等于陈述不成立的事实。
    """
    amount_value = _number(latest.get("amount"))
    turn_value = _number(latest.get("turn"))
    pct_chg = _number(latest.get("pctChg"))

    if turn_gate is None:
        turn_row = why.item("换手率", why.percent(turn_value), "本方案不设门槛", None)
    else:
        turn_row = why.item(
            "换手率",
            why.percent(turn_value),
            f"≥ {turn_gate:.1f}%",
            turn_value is not None and turn_value >= turn_gate,
        )

    limit_hit = pct_chg is not None and _is_limit_move(code, pct_chg)
    if pct_chg is None:
        limit_text = why.MISSING
    elif limit_hit:
        limit_text = f"{'涨停' if pct_chg > 0 else '跌停'}（{pct_chg:+.1f}%）"
    else:
        limit_text = f"未涨跌停（{pct_chg:+.1f}%）"

    return [
        why.item(
            "成交额",
            why.amount(amount_value),
            f"≥ {why.amount(MIN_AMOUNT)}",
            amount_value is not None and amount_value >= MIN_AMOUNT,
        ),
        turn_row,
        why.item(
            "涨跌停",
            limit_text,
            "非涨跌停" if limit_gate else "本方案不剔除",
            (not limit_hit) if limit_gate else None,
            why.tone_of(pct_chg),
        ),
        why.item(
            "除权日",
            "是（今日复权因子有变化）" if ex_rights else "否",
            "非除权日" if limit_gate else "本方案不剔除",
            (not ex_rights) if limit_gate else None,
        ),
    ]


def _ex_rights(window: _Window, start: int, last: int) -> bool:
    """当日是否除权：复权因子与上一交易日不同（停牌行已不在窗口里）。"""
    if last <= start:
        return False
    previous = window.back_factor[last - 1]
    today = window.back_factor[last]
    if not (np.isfinite(previous) and np.isfinite(today)):
        return False
    return abs(today - previous) > 1e-9


def _volume_position(window: _Window, start: int, end: int) -> float | None:
    """近 VOLUME_WINDOW 日区间里当日收盘的位置；区间退化（高 ≤ 低）时返回 None。"""
    low = window.adj_low[max(start, end - VOLUME_WINDOW) : end].min()
    high = window.adj_high[max(start, end - VOLUME_WINDOW) : end].max()
    if not np.isfinite(low) or not np.isfinite(high) or high <= low:
        return None
    return (float(window.adj[end - 1]) - float(low)) / (float(high) - float(low))


def _run_trend(store: ParquetStore, trade_date: str, n: int) -> dict:
    window = _load_window(store, trade_date, max(MIN_BARS, n + 1))
    rule = _TrendRule(window=n)
    items: list[tuple[float, float, str, dict]] = []
    universe_count = 0

    for start, end in zip(window.starts, window.ends):
        if end - start < MIN_BARS:
            continue
        last = end - 1
        if not _in_universe(window, last, trade_date):
            continue
        universe_count += 1

        # 60 根只够进 universe，不够算 60 日突破；N=20 时仍可命中。
        if end - start < n + 1:
            continue
        highest = window.adj[end - 1 - n : end - 1].max()
        average = window.volume[end - VOLUME_AVG_WINDOW - 1 : end - 1].mean()
        if not np.isfinite(highest) or highest <= 0:
            continue
        if not np.isfinite(average) or average <= 0:
            continue
        ratio = window.volume[last] / average
        if not (window.adj[last] > highest and ratio >= 1.0):
            continue

        # 预过滤只负责缩小范围；最终入选仍由共享内核确认，避免两套口径分叉。
        bars = trading_bars(window.frame.iloc[start:end].to_dict("records"))
        signal = signal_at(rule, bars, len(bars) - 1)
        volume_signal = signal_at(_VolumeRule(), bars, len(bars) - 1)
        if signal is None or not signal.satisfied:
            continue
        if volume_signal is None or not volume_signal.satisfied:
            continue
        high = signal.value
        close_adj = signal.price
        ratio_value = volume_signal.value
        if high is None or close_adj is None or ratio_value is None or high <= 0:
            continue

        latest = bars[-1]
        latest_amount = _number(latest.get("amount"))
        if latest_amount is None:
            continue
        code = str(window.codes[start])
        breakout_pct = (close_adj / high - 1) * 100
        why_items = [
            why.item(
                f"后复权收盘 vs 前 {n} 日最高",
                why.price(close_adj),
                f"> {why.price(high)}",
                close_adj > high,
            ),
            why.item(
                "突破幅度",
                why.percent(breakout_pct, signed=True),
                "> 0.0%",
                breakout_pct > 0,
                why.tone_of(breakout_pct),
            ),
            why.item("量比", why.ratio(ratio_value), "≥ 1.00", ratio_value >= 1.0),
        ]
        why_items += _filter_why(
            code=code, latest=latest, ex_rights=_ex_rights(window, start, last)
        )
        item = _item(code, latest, f"{n} 日新高 +{breakout_pct:.1f}%，量比 {ratio_value:.1f}", why_items)
        items.append((breakout_pct, -latest_amount, code, item))

    items.sort(key=lambda row: (row[0], row[1], row[2]))
    total = len(items)
    top = [row[3] for row in items[:MAX_ITEMS]]
    return _result(
        trade_date=trade_date,
        preset=TREND,
        params={"n": n},
        ranking={"metric": "breakoutPct", "direction": "asc", "label": "突破幅度"},
        universe_count=universe_count,
        items=top,
        total=total,
    )


def _run_oversold(
    store: ParquetStore, trade_date: str, n: int, threshold: float
) -> dict:
    window = _load_window(store, trade_date, max(MIN_BARS, n + 1))
    rule = _OversoldRule(window=n, threshold=threshold)
    hits: list[tuple[float, float, str, int, int]] = []
    universe_count = 0

    for start, end in zip(window.starts, window.ends):
        if end - start < MIN_BARS:
            continue
        last = end - 1
        if not _in_universe(window, last, trade_date):
            continue
        universe_count += 1

        if end - start < n + 1:
            continue
        highest = window.adj[end - 1 - n : end - 1].max()
        if not np.isfinite(highest) or highest <= 0:
            continue
        if not np.isfinite(window.pct_chg[last]) or window.pct_chg[last] <= 0:
            continue
        if not np.isfinite(window.open[last]) or not np.isfinite(window.close[last]):
            continue
        if window.close[last] <= window.open[last]:
            continue

        drop = (highest - window.adj[last]) / highest * 100
        if drop < threshold:
            continue
        hits.append((drop, -float(window.amount[last]), str(window.codes[start]), start, end))

    hits.sort(key=lambda row: (-row[0], row[1], row[2]))
    total = len(hits)
    top: list[dict] = []
    for _, _, code, start, end in hits[:MAX_ITEMS]:
        # 只对将要展示的候选做共享内核确认，避免上千只命中时逐只 to_dict。
        bars = trading_bars(window.frame.iloc[start:end].to_dict("records"))
        signal = signal_at(rule, bars, len(bars) - 1)
        if signal is None or not signal.satisfied or signal.value is None:
            continue
        latest = bars[-1]
        pct_chg = _number(latest.get("pctChg"))
        if pct_chg is None:
            continue
        open_value = _number(latest.get("open"))
        close_value = _number(latest.get("close"))
        why_items = [
            why.item(
                "回撤幅度",
                why.percent(signal.value),
                f"≥ {threshold:.1f}%",
                signal.value >= threshold,
            ),
            why.item(
                "当日涨跌幅",
                why.percent(pct_chg, signed=True),
                "> 0.0%",
                pct_chg > 0,
                why.tone_of(pct_chg),
            ),
            why.item(
                "开 / 收",
                f"开 {why.price(open_value)} / 收 {why.price(close_value)}",
                "收盘 > 开盘",
                open_value is not None and close_value is not None and close_value > open_value,
            ),
        ]
        why_items += _filter_why(
            code=code, latest=latest, ex_rights=_ex_rights(window, start, end - 1)
        )
        top.append(
            _item(
                code,
                latest,
                f"{n} 日回撤 {signal.value:.1f}%，今日 {pct_chg:+.1f}%",
                why_items,
            )
        )

    return _result(
        trade_date=trade_date,
        preset=OVERSOLD,
        params={"n": n, "threshold": threshold},
        ranking={"metric": "drawdownPct", "direction": "desc", "label": "回撤幅度"},
        universe_count=universe_count,
        items=top,
        total=total,
    )


def _run_volume(store: ParquetStore, trade_date: str, k: float) -> dict:
    window = _load_window(store, trade_date, max(MIN_BARS, VOLUME_WINDOW))
    rule = _VolumeRule(threshold=k)
    hits: list[tuple[float, float, str, int, int]] = []
    universe_count = 0

    for start, end in zip(window.starts, window.ends):
        if end - start < MIN_BARS:
            continue
        last = end - 1
        if not _in_universe(window, last, trade_date):
            continue
        universe_count += 1

        code = str(window.codes[start])
        pct_chg = window.pct_chg[last]
        if not np.isfinite(pct_chg) or pct_chg <= 0:
            continue
        if _is_limit_move(code, pct_chg):
            continue
        if last > start and np.isfinite(window.back_factor[last]) and np.isfinite(
            window.back_factor[last - 1]
        ):
            if abs(window.back_factor[last] - window.back_factor[last - 1]) > 1e-9:
                continue

        turn = window.turn[last]
        if not np.isfinite(turn) or turn < VOLUME_MIN_TURN:
            continue

        position = _volume_position(window, start, end)
        if position is None or position > VOLUME_MAX_POSITION:
            continue

        average = window.volume[end - VOLUME_AVG_WINDOW - 1 : end - 1].mean()
        if not np.isfinite(average) or average <= 0:
            continue
        ratio = window.volume[last] / average
        if ratio < k:
            continue
        # 位置与涨跌幅一起带进候选，展示循环不再重算（重算只会多一处可能分叉的代码）
        hits.append(
            (ratio, -float(window.amount[last]), code, start, end, position, float(pct_chg))
        )

    hits.sort(key=lambda row: (-row[0], row[1], row[2]))
    total = len(hits)
    top: list[dict] = []
    for _, _, code, start, end, position, pct_chg in hits[:MAX_ITEMS]:
        bars = trading_bars(window.frame.iloc[start:end].to_dict("records"))
        signal = signal_at(rule, bars, len(bars) - 1)
        if signal is None or not signal.satisfied or signal.value is None:
            continue
        latest = bars[-1]
        turn = _number(latest.get("turn"))
        if turn is None:
            continue
        why_items = [
            why.item("量比", why.ratio(signal.value), f"≥ {k:.2f}", signal.value >= k),
            why.item(
                "当日涨跌幅",
                why.percent(pct_chg, signed=True),
                "> 0.0%",
                pct_chg > 0,
                why.tone_of(pct_chg),
            ),
            why.item(
                f"近 {VOLUME_WINDOW} 日价格位置",
                why.percent(position * 100),
                f"≤ {VOLUME_MAX_POSITION * 100:.1f}%",
                position <= VOLUME_MAX_POSITION,
            ),
        ]
        why_items += _filter_why(
            code=code,
            latest=latest,
            turn_gate=VOLUME_MIN_TURN,
            limit_gate=True,
            ex_rights=_ex_rights(window, start, end - 1),
        )
        top.append(_item(code, latest, f"量比 {signal.value:.1f}，换手 {turn:.1f}%", why_items))

    return _result(
        trade_date=trade_date,
        preset=VOLUME,
        params={"k": k},
        ranking={"metric": "volumeRatio", "direction": "desc", "label": "量比"},
        universe_count=universe_count,
        items=top,
        total=total,
    )


def _run_value(store: ParquetStore, meta_dir: str, trade_date: str, pct: int, scope: str) -> dict:
    """低估值。两态共用一次窗口读取与一套硬过滤，只换「怎么算便宜」与排序。

    - `market`：E/P 降序取前 pct%，先剔最小 30% 市值压住小盘股对全市场分位的干扰；
    - `industry`：按一级行业算 PE 百分位，取百分位 ≤ pct 的股票；亏损股没有 PE 百分位，
      改用 PB 百分位判定（账面价值仍在），并恒排末尾。行业内**不剔市值尾部**——
      银行全是大盘、机械中小盘多，再剔三成等于系统性删掉半个行业。
    """
    window = _load_window(store, trade_date, MIN_BARS)
    view = industry.snapshot(meta_dir)
    valuations = industry_valuation.rank(_day_valuations(window, trade_date), view)
    universe_count = 0
    all_caps: list[float] = []
    candidates: list[dict] = []

    for start, end in zip(window.starts, window.ends):
        if end - start < MIN_BARS:
            continue
        last = end - 1
        if not _in_universe(window, last, trade_date):
            continue
        universe_count += 1

        code = str(window.codes[start])
        # 市值门槛按“共享硬过滤后的全市场”算，不能只看估值有效的子集。
        turn = window.turn[last]
        market_cap: float | None = None
        if np.isfinite(turn) and turn > 0:
            shares = window.volume[last] / (turn / 100)
            if np.isfinite(shares) and shares > 0:
                market_cap = float(window.close[last] * shares)
                all_caps.append(market_cap)

        pe_value = window.pe_ttm[last]
        if scope == SCOPE_INDUSTRY:
            if not _industry_hit(valuations.get(code), pct):
                continue
            ep = None
        else:
            # 判空用窗口里的原始 float（NaN 会让 isfinite 为假）；先转 None 再判 isfinite 会抛
            # TypeError——一只票的 peTTM 缺失就能把整页低估值打挂
            pb_value = window.pb_mrq[last]
            pcf_value = window.pcf_ncf_ttm[last]
            if not all(np.isfinite(value) for value in (pe_value, pb_value, pcf_value)):
                continue
            if pe_value <= 0 or pb_value <= 0 or pcf_value <= 0 or pe_value < VALUE_MIN_PE:
                continue
            ep = 1 / float(pe_value)

        candidates.append(
            {
                "code": code,
                "start": start,
                "last": last,
                "ep": ep,
                "amount": float(window.amount[last]),
                "market_cap": market_cap,
                "valuation": valuations.get(code),
            }
        )

    if scope == SCOPE_INDUSTRY:
        candidates.sort(key=_industry_order)
        top = [
            _value_item(row, window, scope=scope, pct=pct, cap_cutoff=None)
            for row in candidates[:MAX_ITEMS]
        ]
        return _result(
            trade_date=trade_date,
            preset=VALUE,
            params={"pct": pct, "scope": scope},
            ranking={"metric": "pePercentile", "direction": "asc", "label": "行业 PE 百分位"},
            universe_count=universe_count,
            items=top,
            total=len(candidates),
        )

    cap_cutoff = float(np.quantile(all_caps, VALUE_SHELL_QUANTILE)) if all_caps else None
    filtered = [
        row
        for row in candidates
        if cap_cutoff is None or row["market_cap"] is None or row["market_cap"] >= cap_cutoff
    ]
    filtered.sort(key=lambda row: (-row["ep"], -row["amount"], row["code"]))

    total = max(1, math.ceil(len(filtered) * pct / 100)) if filtered else 0
    top = [
        _value_item(row, window, scope=scope, pct=pct, cap_cutoff=cap_cutoff)
        for row in filtered[: min(total, MAX_ITEMS)]
    ]
    return _result(
        trade_date=trade_date,
        preset=VALUE,
        params={"pct": pct, "scope": scope},
        ranking={"metric": "ep", "direction": "desc", "label": "E/P"},
        universe_count=universe_count,
        items=top,
        total=total,
    )


def _day_valuations(window: _Window, trade_date: str):
    """当日交易中每只票的 `(code, peTTM, pbMRQ)`——估值样本的入口。

    与 `_in_universe` 无关：这里只要求「当日有交易」，不剔 ST、不看成交额、不看 K 线长度。
    """
    for start, end in zip(window.starts, window.ends):
        last = end - 1
        if window.dates[last] != trade_date:
            continue
        yield str(window.codes[start]), window.pe_ttm[last], window.pb_mrq[last]


def _industry_hit(valuation: industry_valuation.Valuation | None, pct: int) -> bool:
    """行业内模式是否命中：盈利股看 PE 百分位，亏损股改用 PB 百分位。

    亏损股没有 PE 百分位，若按 `pePercentile <= pct` 判定就永远进不来；决策票 05 要求
    它「PE 百分位留空、PB 照常、恒排末位」，所以这里给它一条 PB 通道，而不是放它进
    「最便宜」那一端。缺 PE 数据（不是亏损，是没数）不参与，避免拿缺失当便宜。
    """
    if valuation is None or valuation.industry_code is None:
        return False
    if valuation.pe is None:
        return False
    if valuation.pe > 0:
        return valuation.pe_percentile is not None and valuation.pe_percentile <= pct
    return valuation.pb_percentile is not None and valuation.pb_percentile <= pct


def _industry_order(row: dict) -> tuple:
    """行业 PE 百分位升序；没有百分位的（亏损股）恒排末尾，同百分位按成交额降序、再按代码。

    「恒排末尾」写进排序键而不是事后挪位置：将来若允许降序，亏损股也不会被翻到最前面。
    """
    valuation = row["valuation"]
    percentile = None if valuation is None else valuation.pe_percentile
    return (percentile is None, percentile or 0, -row["amount"], row["code"])


def _value_item(
    row: dict,
    window: _Window,
    *,
    scope: str,
    pct: int,
    cap_cutoff: float | None,
) -> dict:
    """一条结果。两态的「为什么」按各自真正判过的条件组织，不把没参与的条件也打勾。"""
    latest = window.frame.iloc[row["last"]].to_dict()
    valuation = row["valuation"]
    # 展示用的 PE / PB 取当日行情原值（亏损股要给「亏损」看的是负数），
    # 百分位取估值样本的读数——两者同一行、同一交易日，不各取一处
    pe = _number(latest.get("peTTM"))
    pb = _number(latest.get("pbMRQ"))
    pcf = _number(latest.get("pcfNcfTTM"))

    if scope == SCOPE_INDUSTRY:
        why_items = [
            why.item(
                "PE(TTM)",
                "亏损" if (pe is not None and pe <= 0) else why.ratio(pe),
                "> 0 或按 PB 判定",
                None,
            ),
            *_percentile_rows(valuation, pct, scope),
        ]
        evidence = _industry_evidence(valuation)
    else:
        cap_passed = (
            cap_cutoff is None or row["market_cap"] is None or row["market_cap"] >= cap_cutoff
        )
        cap_expected = (
            f"≥ {why.amount(cap_cutoff)}（剔除最小 {VALUE_SHELL_QUANTILE * 100:.0f}%）"
            if cap_cutoff is not None
            else "市值分位不可用，未剔除"
        )
        why_items = [
            why.item(
                "PE(TTM)",
                why.ratio(pe),
                f"> 0 且 ≥ {VALUE_MIN_PE:g}",
                pe is not None and pe > 0 and pe >= VALUE_MIN_PE,
            ),
            why.item("PB(MRQ)", why.ratio(pb), "> 0", pb is not None and pb > 0),
            why.item("PCF(TTM)", why.ratio(pcf), "> 0", pcf is not None and pcf > 0),
            why.item("E/P", why.percent(row["ep"] * 100), f"降序取前 {pct}%", True),
            why.item("总市值（估算）", why.amount(row["market_cap"]), cap_expected, cap_passed),
            *_percentile_rows(valuation, pct, scope),
        ]
        evidence = f"E/P {row['ep'] * 100:.1f}%，PE {pe:.1f}"

    why_items += _filter_why(
        code=row["code"], latest=latest, ex_rights=_ex_rights(window, row["start"], row["last"])
    )
    item = _item(row["code"], latest, evidence, why_items)
    item.update(
        {
            "industry": None
            if valuation is None or valuation.industry_code is None
            else {"code": valuation.industry_code, "name": valuation.industry_name},
            "pe": pe,
            "pb": pb,
            "pePercentile": None if valuation is None else valuation.pe_percentile,
            "pbPercentile": None if valuation is None else valuation.pb_percentile,
        }
    )
    return item


def _percentile_rows(
    valuation: industry_valuation.Valuation | None, pct: int, scope: str
) -> list[dict]:
    """「为什么」里的两行百分位：与结果里的 `pePercentile` / `pbPercentile` 同源。

    全市场模式下百分位只是参考（不参与判定），`passed` 留空；行业内模式下 PE 百分位
    就是判定条件，亏损股那一行改写「亏损时改用 PB 百分位」——给它打红叉会让人以为
    这只票被拒了。
    """
    if valuation is None or valuation.industry_code is None:
        return [why.item("行业 PE 百分位", "无行业归属", "—", None)]

    loss = valuation.pe is not None and valuation.pe <= 0
    if loss:
        pe_actual, pe_expected, pe_passed = "亏损，不参与排名", "亏损时改用 PB 百分位", None
    elif valuation.pe_percentile is None:
        pe_actual = f"样本不足（{valuation.sample_size} 只）"
        pe_expected = f"≤ {pct}" if scope == SCOPE_INDUSTRY else "参考"
        pe_passed = False if scope == SCOPE_INDUSTRY else None
    else:
        pe_actual = str(valuation.pe_percentile)
        pe_expected = f"≤ {pct}" if scope == SCOPE_INDUSTRY else "参考"
        pe_passed = (
            valuation.pe_percentile <= pct if scope == SCOPE_INDUSTRY else None
        )

    pb_actual = (
        why.MISSING if valuation.pb_percentile is None else str(valuation.pb_percentile)
    )
    return [
        why.item("行业 PE 百分位", pe_actual, pe_expected, pe_passed),
        why.item("行业 PB 百分位", pb_actual, "参考", None),
    ]


def _industry_evidence(valuation: industry_valuation.Valuation | None) -> str:
    if valuation is None or valuation.industry_code is None:
        return "无行业归属"
    if valuation.pe is not None and valuation.pe <= 0:
        percentile = valuation.pb_percentile
        return "亏损，PB 百分位 —" if percentile is None else f"亏损，PB 百分位 {percentile}"
    if valuation.pe_percentile is None:
        return f"行业样本不足（{valuation.sample_size} 只）"
    return f"行业 PE 百分位 {valuation.pe_percentile}，PE {valuation.pe:.1f}"


def _run_ma_touch(store: ParquetStore, trade_date: str, window_size: int, side: str) -> dict:
    """均线到线：盘中与所选均线发生关系（四态任一），再按方向收窄。

    判定不在这里，调用 `signals.touch_type`——与快照、日报共用一份口径。
    比均线窗口多取一天，昨日均线要用；`none` 不命中。均线非有限或 ≤ 0 时跳过，
    不拿 0 兜底（否则「算不出来」会被当成「没到线」或「精准贴线」）。
    """
    window = _load_window(store, trade_date, max(MIN_BARS, window_size + 1))
    matches = set(SIDE_TOUCH_TYPES.get(side, ())) if side != SIDE_ANY else None
    hits: list[tuple[int, float, str, dict]] = []
    universe_count = 0

    for start, end in zip(window.starts, window.ends):
        if end - start < MIN_BARS:
            continue
        last = end - 1
        if not _in_universe(window, last, trade_date):
            continue
        universe_count += 1

        # 只有 60 根查 MA60 时凑不出昨日均线，按数据不足跳过，与现有方案同形
        if end - start < window_size + 1:
            continue
        adj = window.adj[start:end]
        ma = float(adj[-window_size:].mean())
        previous_ma = float(adj[-window_size - 1 : -1].mean())
        if not np.isfinite(ma) or ma <= 0:
            continue
        if not np.isfinite(previous_ma) or previous_ma <= 0:
            continue

        touch = touch_type(
            adj_open=float(window.open[last] * window.back_factor[last]),
            adj_high=float(window.adj_high[last]),
            adj_low=float(window.adj_low[last]),
            adj_close=float(adj[-1]),
            ma=ma,
            prev_adj_close=float(adj[-2]),
            prev_ma=previous_ma,
        )
        if touch is None or touch == TOUCH_NONE:
            continue
        if matches is not None and touch not in matches:
            continue

        close_adj = float(adj[-1])
        deviation = round((close_adj - ma) / ma * 100, 2)
        code = str(window.codes[start])
        latest = window.frame.iloc[last].to_dict()
        why_items = why.touch_rows(
            ma=ma,
            high=float(window.adj_high[last]),
            low=float(window.adj_low[last]),
            adj_open=float(window.open[last] * window.back_factor[last]),
            close=close_adj,
            touch=touch,
            prev_close=float(adj[-2]),
            prev_ma=previous_ma,
            window=window_size,
        )
        why_items += _filter_why(
            code=code, latest=latest, ex_rights=_ex_rights(window, start, last)
        )
        item = _item(
            code,
            latest,
            f"MA{window_size} {TOUCH_LABELS[touch]}，收盘 {deviation:+.1f}%",
            why_items,
        )
        item.update({"ma": round(ma, 4), "deviationPct": deviation, "touchType": touch})
        # 收盘站上优先 → 成交额降序 → 代码升序
        hits.append((0 if close_adj >= ma else 1, -float(window.amount[last]), code, item))

    hits.sort(key=lambda row: (row[0], row[1], row[2]))
    total = len(hits)
    return _result(
        trade_date=trade_date,
        preset=MA_TOUCH,
        params={"window": window_size, "side": side},
        ranking={
            "metric": "deviationPct",
            "direction": "asc",
            "label": "贴近均线",
            "note": "收盘站上优先",
        },
        universe_count=universe_count,
        items=[row[3] for row in hits],
        total=total,
    )


def _is_limit_move(code: str, pct_chg: float) -> bool:
    # ST 已在硬过滤剔除；这里只按板块限幅判断，阈值集中在模块常量里，
    # 与方案说明里「涨跌停按板块限幅」那段同源。
    if code.startswith("bj."):
        limit = LIMIT_BJ
    elif code.startswith(("sh.688", "sz.300", "sz.301")):
        limit = LIMIT_GROWTH
    else:
        limit = LIMIT_MAIN
    return abs(pct_chg) >= limit - LIMIT_TOLERANCE


def _result(
    *,
    trade_date: str,
    preset: str,
    params: dict,
    ranking: dict,
    universe_count: int,
    items: list[dict],
    total: int,
) -> dict:
    top = items[:MAX_ITEMS]
    return {
        "tradeDate": trade_date,
        "preset": {"id": preset, "label": PRESETS[preset]["label"]},
        "params": params,
        "ranking": ranking,
        "universeCount": universe_count,
        "total": total,
        "returned": len(top),
        "truncated": total > len(top),
        "items": top,
    }


def _number(value: object) -> float | None:
    if value is None or pd.isna(value):
        return None
    return float(value)
