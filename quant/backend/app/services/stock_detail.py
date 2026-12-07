# -*- coding: utf-8 -*-
"""个股详情：日 K、均线与副图指标（04 号票）。

价格口径由 `adjust` 决定，默认后复权：

- `back` 后复权（`adjOpen/adjHigh/adjLow/adjClose`）：与 05 的判定口径一致，
  否则「图上看着穿越了、规则却说没穿越」；页面必须标注；
- `raw` 不复权（交易所原始成交价）：与行情软件对得上，除权日会有真实断层，页面必须标注。

两条口径下均线与指标都与所选口径同源——指标滞后价却用另一个口径算，除权处会凭空多出穿越。
其余三条与 05 的判定保持一致：

- 停牌日既不画进图里，也不参与均线——画成一根平直线会凭空造出一个平台；
- 均线为简单移动平均，窗口按「可交易日」计数，前 `window - 1` 个点没有值；
- 均线在全量序列上算完再随展示区间裁剪，边界处才是真实值。

副图的指标由 `app.services.indicators` 计算，价格输入同样走 `ADJUST_FIELDS` 的映射：
量的指标（成交量、成交额、换手率、成交量均线）不受复权影响，一律用原始值。
"""
from __future__ import annotations

from datetime import date, timedelta

from app.config import Settings
from app.services import index_quotes, indicators, industry
from app.storage.index_catalog import load_catalog
from app.storage.index_store import IndexStore
from app.storage.parquet_store import ParquetStore
from app.storage.schema import IngestError, normalize_code, normalize_index_code
from app.storage.stock_names import StockNameCache
from app.storage.watchlist_store import load_watchlist

# 时间范围：按自然日回溯，再对齐到最近的交易日
RANGE_DAYS = {"3m": 91, "1y": 365, "all": None}
DEFAULT_RANGE = "1y"
MA_WINDOWS = (5, 10, 20, 60)

# 价格口径：back = 后复权（默认，与规则求值一致），raw = 不复权（交易所原始价）
ADJUST_FIELDS = {
    "back": ("adjOpen", "adjHigh", "adjLow", "adjClose"),
    "raw": ("open", "high", "low", "close"),
}
DEFAULT_ADJUST = "back"
ADJUST_CLOSE_FIELD = {"back": "adjClose", "raw": "close"}
ADJUST_NOTES = {
    "back": "价格为后复权（原始价 × 后复权因子），避免除权造成的虚假断层；副图指标同样按后复权价计算，数值与行情软件不同",
    "raw": "价格为不复权（交易所原始成交价），除权日会出现价格断层；副图指标同样按不复权价计算，规则求值仍用后复权价",
}

INDEX_NOTE = "指数没有除权，价格即指数点位，因此不设复权口径"


def detail(
    settings: Settings,
    stock_names: StockNameCache,
    raw_code: str,
    range_key: str = DEFAULT_RANGE,
    adjust: str = DEFAULT_ADJUST,
    macd: str = "",
) -> dict:
    """按代码分派：命中指数清单走指数口径，其余按股票。

    只认「带前缀且已在指数清单里」的代码，不按代码段猜——`sh.000001` 是指数，
    `sz.000001` 是平安银行，两者只差市场前缀。
    """
    if _is_index(settings, raw_code):
        return index_detail(settings, raw_code, range_key, macd)
    return stock_detail(settings, stock_names, raw_code, range_key, adjust, macd)


def stock_detail(
    settings: Settings,
    stock_names: StockNameCache,
    raw_code: str,
    range_key: str = DEFAULT_RANGE,
    adjust: str = DEFAULT_ADJUST,
    macd: str = "",
) -> dict:
    """某标的的日 K、均线与副图指标。数据为空抛 LookupError，参数非法抛 ValueError。"""
    if range_key not in RANGE_DAYS:
        raise ValueError(f"未知的时间范围：{range_key}，可选 {'/'.join(RANGE_DAYS)}")
    if adjust not in ADJUST_FIELDS:
        raise ValueError(f"未知的价格口径：{adjust}，可选 {'/'.join(ADJUST_FIELDS)}")
    macd_params = indicators.parse_macd_params(macd)
    code = normalize_code(raw_code)

    bars = ParquetStore(settings.parquet_dir).series(code, None, None)
    # 不复权收盘价是原始列，后复权价由它乘因子得来：它缺失即两个口径都无价
    tradable = [
        bar for bar in bars if int(bar.get("tradestatus", 1)) == 1 and bar.get("close") is not None
    ]
    if not tradable:
        raise LookupError(f"{code} 暂无行情数据")

    # 均线与指标都在全量序列上算，再和展示区间一起裁剪，保证边界处的值是真实值而非从零起算
    close_field = ADJUST_CLOSE_FIELD[adjust]
    moving = {str(window): indicators.moving_average(tradable, window, close_field) for window in MA_WINDOWS}
    start = _range_start(tradable, range_key)
    items = [_to_bar(bar, adjust) for bar in tradable[start:]]
    latest = tradable[-1]

    return {
        "code": code,
        "name": stock_names.names().get(code, ""),
        "kind": "stock",
        # 行业归属是元数据（ADR 0018），只经 `industry.snapshot` 读；未导入分类或无归属时为 None
        "industry": _industry(settings, code),
        "inWatchlist": code in {entry.code for entry in load_watchlist(settings.meta_dir)},
        "range": range_key,
        "rangeDays": RANGE_DAYS[range_key],
        "adjust": adjust,
        "latest": {
            "date": latest["date"],
            # close 跟随所选口径（与图一致）；另两个口径都给出，页面可对照，避免两个页面数字不同被误认为出错
            "close": latest[close_field],
            "rawClose": latest["close"],
            "adjClose": latest["adjClose"],
            "pctChg": latest.get("pctChg"),
            "volume": latest.get("volume"),
        },
        "items": items,
        "ma": {key: values[start:] for key, values in moving.items()},
        "maWindows": list(MA_WINDOWS),
        "indicators": _indicators(tradable, close_field, macd_params, start),
        "adjustNote": ADJUST_NOTES[adjust],
    }


def index_detail(
    settings: Settings, raw_code: str, range_key: str = DEFAULT_RANGE, macd: str = ""
) -> dict:
    """指数详情：只有一条价格序列（点位），没有复权口径，也没有停牌行。"""
    if range_key not in RANGE_DAYS:
        raise ValueError(f"未知的时间范围：{range_key}，可选 {'/'.join(RANGE_DAYS)}")
    macd_params = indicators.parse_macd_params(macd)
    code = normalize_index_code(raw_code)

    bars = IndexStore(settings.index_parquet_dir).series(code)
    points = [bar for bar in bars if bar.get("close") is not None]
    if not points:
        raise LookupError(f"{code} 暂无行情数据（历史可能仍在后台回补，可在自选里点「补数据」重试）")

    moving = {str(window): indicators.moving_average(points, window, "close") for window in MA_WINDOWS}
    start = _range_start(points, range_key)
    latest = points[-1]

    return {
        "code": code,
        "name": load_catalog(settings.meta_dir).get(code, ""),
        "kind": "index",
        "inWatchlist": code in {entry.code for entry in load_watchlist(settings.meta_dir)},
        "range": range_key,
        "rangeDays": RANGE_DAYS[range_key],
        # 口径字段照常返回，但只有一个值：前端据此隐藏切换按钮
        "adjust": "raw",
        "latest": {
            "date": latest["date"],
            "close": latest["close"],
            "rawClose": latest["close"],
            "adjClose": latest["close"],
            "pctChg": latest.get("pctChg"),
            "volume": latest.get("volume"),
        },
        "items": [_to_bar(bar, "raw") for bar in points[start:]],
        "ma": {key: values[start:] for key, values in moving.items()},
        "maWindows": list(MA_WINDOWS),
        "indicators": _indicators(points, "close", macd_params, start),
        "adjustNote": INDEX_NOTE,
        # 后台回补状态：页面据此显示「正在补历史」，而不是让人以为数据只有这么点
        "history": index_quotes.backfill_status(settings, code),
    }


def _indicators(
    bars: list[dict], close_field: str, macd_params: tuple[int, int, int], start: int
) -> dict:
    """副图指标：成交量均线与 MACD，两者都与主图同源同裁剪。

    成交量均线用原始成交量（复权不影响量），MACD 用 `close_field`（跟随口径）。
    """
    fast, slow, signal = macd_params
    macd = indicators.macd(bars, close_field, fast, slow, signal)
    return {
        "volume": {
            "params": {"ma": indicators.VOLUME_MA_WINDOW},
            "ma": indicators.moving_average(bars, indicators.VOLUME_MA_WINDOW, "volume")[start:],
        },
        "macd": {
            "params": {"fast": fast, "slow": slow, "signal": signal},
            "dif": macd["dif"][start:],
            "dea": macd["dea"][start:],
            "hist": macd["hist"][start:],
        },
    }


def _industry(settings: Settings, code: str) -> dict | None:
    """一只票的一级 / 二级行业归属。

    只回前端要露的两级：三级（346 类）按 spec 刻意不露出，不塞进响应。
    分类没导入、或该票不在归属表里都返回 None——页面据此整块隐藏，
    不编「未分类」占位，也不让详情页因为元数据缺失而报错。
    """
    found = industry.lookup(settings.meta_dir, code)
    if found is None:
        return None
    return {
        "sw1": found.sw1,
        "sw1Code": found.sw1_code,
        "sw2": found.sw2,
        "sw2Code": found.sw2_code,
    }


def _is_index(settings: Settings, raw_code: str) -> bool:
    try:
        code = normalize_index_code(raw_code)
    except IngestError:
        return False
    return code in load_catalog(settings.meta_dir)


def _range_start(bars: list[dict], range_key: str) -> int:
    days = RANGE_DAYS[range_key]
    if days is None:
        return 0
    cutoff = (date.fromisoformat(bars[-1]["date"]) - timedelta(days=days)).isoformat()
    for index, bar in enumerate(bars):
        if bar["date"] >= cutoff:
            return index
    return 0


def _to_bar(bar: dict, adjust: str) -> dict:
    open_field, high_field, low_field, close_field = ADJUST_FIELDS[adjust]
    return {
        "date": bar["date"],
        "open": bar[open_field],
        "high": bar[high_field],
        "low": bar[low_field],
        "close": bar[close_field],
        "volume": bar.get("volume"),
        # 成交额与换手率不受复权影响，两条口径下是同一个数；指数没有换手率，存 None 不存 0
        "amount": bar.get("amount"),
        "turn": bar.get("turn"),
        "pctChg": bar.get("pctChg"),
    }
