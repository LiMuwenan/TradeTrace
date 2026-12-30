# -*- coding: utf-8 -*-
"""回测服务：参数校验、后台执行（最多 2 个并发）、数据准备、计算落库与查询（07 号票）。

流程（spec §10、§11、§12）：

1. **同步校验**（`submit_backtest` 内、接口返回前）：`strategyVersionId` 必须存在（否则 404）；
   日期、基准、成交价、费用参数逐项校验，越界一律 400 不 clamp；`params` 未知键 400；
   区间内没有行情交易日 400。
2. **后台执行**：插入 `status='running'` 的记录后交给可注入执行器（默认起后台线程，
   模块级 `set_executor` 可替换成同步执行器供测试使用）；工作线程在进程级
   `BoundedSemaphore(2)` 内计算，排在信号量外的任务保持 DB 状态 `running`。
3. **数据准备**：按策略最大窗口向前多读 `maxLookback + 10` 个库内交易日作预热
   （预热只用于因子/过滤窗口，不产生早于 `startDate` 的信号）；保证 `code_alias`
   非空后按换码合并读取区间行情；按代码用 `preclose` 收益链对齐 `back_factor` 并派生
   `adjClose`；信号日只用区间交易日序列 `D` 生成目标持仓。
4. **基准**：指数基准先检查本地 `IndexStore` 是否覆盖 `D`，不足则在拿计算信号量之前
   按 ≤5 年分段同步补拉（单只指数，走 `index_quotes.sync_range`）；补拉失败或仍无数据
   不中断策略回测，只记 `benchmarkMissing=true` 与原因。`equal_weight` 基准由合并后
   默认硬过滤股票池每日有效 `close/preclose − 1` 等权平均累计，不需要指数文件。
5. **原子落库**：全部计算在内存完成后由 `backtest_store.complete_run` 在一个事务里
   写入 `backtest_daily`、`backtest_order` 并把运行记录更新为 `done`；任何异常回滚
   明细事务后用独立事务标记 `failed`（`error` 截断到 500 字、不返回堆栈）。
"""
from __future__ import annotations

import json
import logging
import math
import numbers
import re
import sqlite3
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import pandas as pd

from app.backtest import analytics
from app.backtest.adjust import align_back_factor
from app.backtest.engine import DailyBar, TradingParams
from app.backtest.factors import FACTOR_REGISTRY
from app.backtest.strategy_config import HARD_FILTER_DEFAULTS, validate_strategy_config
from app.backtest.targets import build_target_portfolio
from app.services import index_quotes
from app.services.thresholds import MIN_HISTORY_BARS
from app.storage import backtest_store
from app.storage.code_alias import ensure_code_aliases, load_alias_map
from app.storage.index_catalog import load_catalog
from app.storage.index_store import IndexStore
from app.storage.parquet_store import ParquetStore
from app.storage.schema import CodeFormatError, normalize_index_code
from app.storage.strategy_store import get_strategy_version
from app.storage.watchlist_store import KIND_STOCK, load_watchlist

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# 公开常量
# ---------------------------------------------------------------------------

DEFAULT_START_DATE = "2016-01-01"
DEFAULT_BENCHMARK = "sh.000300"
EQUAL_WEIGHT_BENCHMARK = "equal_weight"
EXECUTION_PRICES = ("open", "close")

DEFAULT_LIST_PAGE_SIZE = 20
MAX_LIST_PAGE_SIZE = 100
DEFAULT_ORDER_PAGE_SIZE = 50
MAX_ORDER_PAGE_SIZE = 200
ORDER_STATUS_FILTERS = backtest_store.ORDER_STATUS_FILTERS

BACKTEST_NOT_FOUND = "回测记录不存在"
STRATEGY_VERSION_NOT_FOUND = "策略版本不存在"

# 参数默认值与允许范围（spec §10）：越界一律 400，不 clamp
PARAM_DEFAULTS: dict[str, float | int] = {
    "initialCapital": 100000,
    "commissionBp": 0.8,
    "minCommission": 0,
    "transferFeeBp": 0,
    "stampDutySellBp": 5,
    "slippageBp": 10,
    "volumeParticipationCap": 0.1,
    "riskFreeRate": 0,
    "splitRatio": 0.7,
}
PARAM_RANGES: dict[str, tuple[float, float]] = {
    "initialCapital": (10000, 1_000_000_000),
    "commissionBp": (0, 100),
    "minCommission": (0, 100),
    "transferFeeBp": (0, 10),
    "stampDutySellBp": (0, 20),
    "slippageBp": (0, 50),
    "volumeParticipationCap": (0.01, 0.30),
    "riskFreeRate": (0, 0.2),
    "splitRatio": (0.1, 0.9),
}

# 预热窗口：策略最大 lookback 之外再向前多取的库内交易日数（spec §11）
WARMUP_EXTRA_DAYS = 10
# 默认最小预热窗口（S1 内置策略最大窗口 60，与因子历史门槛同源）
MIN_LOOKBACK_DAYS = MIN_HISTORY_BARS
# 基准补拉：起始日期向前多拉的自然日缓冲（保证区间起点有前值可填充）
BENCHMARK_BUFFER_DAYS = 30

# 断档检测：相邻交易日自然日间隔超过该值且不在已知长假窗口内视为疑似缺失
GAP_THRESHOLD_DAYS = 10

# 并发控制：进程级最多 2 个回测同时进入计算（排队任务保持 DB running）
MAX_CONCURRENT_CALCULATIONS = 2
_CALC_SEMAPHORE = threading.BoundedSemaphore(MAX_CONCURRENT_CALCULATIONS)

# 代码映射构建串行化：表为空时同一时刻只允许一个任务做全库扫描
_ALIAS_ENSURE_LOCK = threading.Lock()
# 代码映射首次构建写 meta.db 时与其它短写事务并发的重试（Windows + WAL 下可能瞬时 readonly）
_ALIAS_WRITE_RETRY_ATTEMPTS = 25
_ALIAS_WRITE_RETRY_BASE_DELAY = 0.02
_ALIAS_WRITE_RETRY_MAX_DELAY = 0.2
_TRANSIENT_SQLITE_TOKENS = ("readonly", "locked", "busy")
# 基准补拉串行化：同一时刻只拉一只指数，避免两个任务同时补同一只时写文件相撞
_BENCHMARK_FETCH_LOCK = threading.Lock()

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


# ---------------------------------------------------------------------------
# 数据边界声明固定文案（spec §12）
# ---------------------------------------------------------------------------

UNIVERSE_SCOPE_TEXT = "沪深 A 股（不含北交所），非官方指数成分股 point-in-time 名单"
DELISTED_COVERAGE_TEXT = "退市股票按日横截面数据保留至退市日；退市股名称可能缺失，以代码展示"
INDUSTRY_PIT_NOTE = "未使用行业归属做历史因子或过滤条件"
ADJUSTMENT_NOTE = "跨日收益基于 preclose 收益链；分红送转按再投资近似，忽略红利差别化税；费用按真实成交价计"
INDEX_BENCHMARK_NOTE = "基准为价格指数，不含成分股分红再投"
EQUAL_WEIGHT_BENCHMARK_NOTE = "基准为硬过滤后股票池日收益等权累计"
GAP_NOTE = "若存在未补齐断档请以缺失列表为准"
DISCLAIMER = "历史回测不代表未来收益，不构成投资建议；信号日收盘计算、次日才可执行"

# 春节（正月初一）日期表：用于识别春节长假窗口（正月初一前一日除夕 至 正月十五）
_SPRING_FESTIVAL: dict[int, str] = {
    2000: "2000-02-05",
    2001: "2001-01-24",
    2002: "2002-02-12",
    2003: "2003-02-01",
    2004: "2004-01-22",
    2005: "2005-02-09",
    2006: "2006-01-29",
    2007: "2007-02-18",
    2008: "2008-02-07",
    2009: "2009-01-26",
    2010: "2010-02-14",
    2011: "2011-02-03",
    2012: "2012-01-23",
    2013: "2013-02-10",
    2014: "2014-01-31",
    2015: "2015-02-19",
    2016: "2016-02-08",
    2017: "2017-01-28",
    2018: "2018-02-16",
    2019: "2019-02-05",
    2020: "2020-01-25",
    2021: "2021-02-12",
    2022: "2022-02-01",
    2023: "2023-01-22",
    2024: "2024-02-10",
    2025: "2025-01-29",
    2026: "2026-02-17",
    2027: "2027-02-06",
    2028: "2028-01-26",
    2029: "2029-02-13",
    2030: "2030-02-03",
    2031: "2031-01-23",
    2032: "2032-02-11",
    2033: "2033-01-31",
    2034: "2034-02-19",
    2035: "2035-02-08",
}


# ---------------------------------------------------------------------------
# 异常
# ---------------------------------------------------------------------------


class BacktestValidationError(ValueError):
    """请求参数不合法（接口层映射为 400），消息面向用户可直接展示。"""


class StrategyVersionNotFoundError(LookupError):
    """策略版本不存在（接口层映射为 404）。"""


class BacktestNotFoundError(LookupError):
    """回测记录不存在（接口层映射为 404）。"""


# ---------------------------------------------------------------------------
# 可注入执行器与并发
# ---------------------------------------------------------------------------

Executor = Callable[[Callable[[], None]], None]

_EXECUTOR_LOCK = threading.Lock()
_EXECUTOR: Executor | None = None


def set_executor(executor: Executor | None) -> None:
    """注入后台任务执行器：接收一个无参任务函数并负责运行它。

    传 `None` 恢复默认实现（起守护线程后立即返回）。测试可注入同步执行器
    （调用即执行）或自己的线程/事件替身。
    """
    global _EXECUTOR
    with _EXECUTOR_LOCK:
        _EXECUTOR = executor


def reset_executor() -> None:
    """恢复默认后台线程执行器。"""
    set_executor(None)


def _default_executor(job: Callable[[], None]) -> None:
    threading.Thread(target=job, name="backtest-worker", daemon=True).start()


def _submit(job: Callable[[], None]) -> None:
    with _EXECUTOR_LOCK:
        executor = _EXECUTOR or _default_executor
    executor(job)


# ---------------------------------------------------------------------------
# 请求校验
# ---------------------------------------------------------------------------


def _parse_iso_date(value: Any, label: str) -> str:
    if not isinstance(value, str) or not _DATE_RE.match(value.strip()):
        raise BacktestValidationError(f"{label} 必须为 YYYY-MM-DD 格式：{value!r}")
    try:
        return date.fromisoformat(value.strip()).isoformat()
    except ValueError:
        raise BacktestValidationError(f"{label} 不是有效日期：{value!r}") from None


def _optional_text(payload: Mapping[str, Any], key: str, default: Any) -> Any:
    value = payload.get(key)
    if value is None or value == "":
        return default
    if not isinstance(value, str):
        raise BacktestValidationError(f"{key} 必须为字符串，收到 {value!r}")
    return value


def _require_int(value: Any, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise BacktestValidationError(f"{label} 必须为整数，收到 {value!r}")
    return value


def _validate_params(raw: Any) -> dict[str, Any]:
    if raw is None:
        raw = {}
    if not isinstance(raw, Mapping):
        raise BacktestValidationError("params 必须为对象")
    unknown = sorted(key for key in raw if key not in PARAM_RANGES)
    if unknown:
        raise BacktestValidationError(f"params 存在未知参数：{', '.join(unknown)}")
    effective: dict[str, Any] = {}
    for key, default in PARAM_DEFAULTS.items():
        value = raw.get(key, default)
        if isinstance(value, bool) or not isinstance(value, numbers.Real):
            raise BacktestValidationError(f"参数 {key} 必须为数值，收到 {value!r}")
        number = float(value)
        if not math.isfinite(number):
            raise BacktestValidationError(f"参数 {key} 必须为有限数值，收到 {value!r}")
        low, high = PARAM_RANGES[key]
        if number < low or number > high:
            raise BacktestValidationError(
                f"参数 {key} 超出允许范围 {low}~{high}：{value!r}"
            )
        effective[key] = value if isinstance(value, int) else number
    return effective


def validate_backtest_request(settings, payload: Any) -> dict[str, Any]:
    """校验 `POST /api/v1/backtests` 请求体并补齐默认值（同步，不进入后台）。

    返回归一后的请求对象（含实际生效的完整参数快照）。
    """
    if not isinstance(payload, Mapping):
        raise BacktestValidationError("请求体必须为 JSON 对象")

    if payload.get("strategyVersionId") is None:
        raise BacktestValidationError("缺少必填字段 strategyVersionId")
    version_id = _require_int(payload["strategyVersionId"], "strategyVersionId")
    version = get_strategy_version(settings.meta_dir, version_id, timezone=settings.timezone)
    if version is None:
        raise StrategyVersionNotFoundError(STRATEGY_VERSION_NOT_FOUND)

    start_raw = _optional_text(payload, "startDate", DEFAULT_START_DATE)
    start_date = _parse_iso_date(start_raw, "startDate")
    end_raw = _optional_text(payload, "endDate", None)
    store = ParquetStore(settings.parquet_dir)
    if end_raw is None:
        latest = store.latest_date()
        if latest is None:
            raise BacktestValidationError("库内暂无行情数据，无法确定回测结束日期")
        end_date = _parse_iso_date(latest, "endDate")
    else:
        end_date = _parse_iso_date(end_raw, "endDate")
    if start_date > end_date:
        raise BacktestValidationError(f"startDate 不能晚于 endDate：{start_date} > {end_date}")
    if not any(start_date <= day <= end_date for day in store.stored_dates()):
        raise BacktestValidationError(f"所选区间 {start_date}~{end_date} 内没有行情交易日")

    benchmark_raw = _optional_text(payload, "benchmark", DEFAULT_BENCHMARK)
    benchmark_text = benchmark_raw.strip() if isinstance(benchmark_raw, str) else ""
    if benchmark_text == EQUAL_WEIGHT_BENCHMARK:
        benchmark = EQUAL_WEIGHT_BENCHMARK
    else:
        try:
            benchmark_code = normalize_index_code(benchmark_text)
        except CodeFormatError:
            raise BacktestValidationError(
                f"benchmark 不合法：{benchmark_raw!r}（需为 equal_weight 或指数目录内的指数代码）"
            ) from None
        if benchmark_code not in load_catalog(settings.meta_dir):
            raise BacktestValidationError(f"benchmark 不在指数目录中：{benchmark_raw!r}")
        benchmark = benchmark_code

    execution_raw = _optional_text(payload, "executionPrice", "open")
    if execution_raw not in EXECUTION_PRICES:
        raise BacktestValidationError(
            f"executionPrice 只能为 open 或 close，收到 {execution_raw!r}"
        )

    include_gross = payload.get("includeGross", False)
    if include_gross is None:
        include_gross = False
    if not isinstance(include_gross, bool):
        raise BacktestValidationError(f"includeGross 必须为布尔值，收到 {include_gross!r}")

    params = _validate_params(payload.get("params", {}))
    params["executionPrice"] = execution_raw

    return {
        "strategyVersionId": version_id,
        "strategyName": version["name"],
        "startDate": start_date,
        "endDate": end_date,
        "benchmark": benchmark,
        "executionPrice": execution_raw,
        "includeGross": include_gross,
        "params": params,
    }


# ---------------------------------------------------------------------------
# 提交与后台执行
# ---------------------------------------------------------------------------


def submit_backtest(
    settings, payload: Any, *, index_fetcher=None
) -> dict[str, Any]:
    """校验请求、插入 `running` 记录并提交后台任务，立即返回 `{runId, status}`。"""
    request = validate_backtest_request(settings, payload)
    params_json = json.dumps(request["params"], ensure_ascii=False, allow_nan=False)
    run_id = backtest_store.insert_run(
        settings.meta_dir,
        strategy_version_id=request["strategyVersionId"],
        start_date=request["startDate"],
        end_date=request["endDate"],
        benchmark=request["benchmark"],
        params_json=params_json,
        include_gross=request["includeGross"],
        engine_version=backtest_store.ENGINE_VERSION,
        timezone=settings.timezone,
    )
    _submit(_make_job(settings, run_id, index_fetcher))
    return {"runId": run_id, "status": backtest_store.STATUS_RUNNING}


def _make_job(settings, run_id: int, index_fetcher) -> Callable[[], None]:
    def job() -> None:
        _execute_run(settings, run_id, index_fetcher)

    return job


def _elapsed_ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)


def _error_message(exc: Exception) -> str:
    """面向用户的简明错误：只取异常消息，不拼堆栈，截断到 500 字。"""
    text = str(exc).strip() or exc.__class__.__name__
    return text[: backtest_store.ERROR_MAX_LENGTH]


def _execute_run(settings, run_id: int, index_fetcher=None) -> None:
    """工作线程入口：准备 → 拿计算信号量计算 → 原子落库；任何异常标记 failed。"""
    started = time.monotonic()
    try:
        run = backtest_store.get_run(settings.meta_dir, run_id, timezone=settings.timezone)
        if run is None:
            return
        version = get_strategy_version(
            settings.meta_dir, run["strategyVersionId"], timezone=settings.timezone
        )
        if version is None:
            raise ValueError(STRATEGY_VERSION_NOT_FOUND)
        config = validate_strategy_config(version["config"])

        stored_dates = sorted(ParquetStore(settings.parquet_dir).stored_dates())
        trading_dates = [day for day in stored_dates if run["startDate"] <= day <= run["endDate"]]
        if not trading_dates:
            raise ValueError("所选区间内没有行情交易日")

        # 基准补拉属于网络 IO，放在拿计算信号量之前（不占用并发名额）
        benchmark_series, benchmark_reason = _prepare_index_benchmark(
            settings, run, trading_dates, index_fetcher
        )
        with _CALC_SEMAPHORE:
            payload = _compute_run(
                settings,
                run,
                config,
                stored_dates,
                trading_dates,
                benchmark_series,
                benchmark_reason,
            )
        elapsed_ms = _elapsed_ms(started)
        backtest_store.complete_run(
            settings.meta_dir,
            run_id,
            summary_json=payload["summary_json"],
            daily_rows=payload["daily_rows"],
            order_rows=payload["order_rows"],
            elapsed_ms=elapsed_ms,
            timezone=settings.timezone,
        )
    except Exception as exc:  # noqa: BLE001 后台任务必须把失败写回 DB 而不是抛给无人接的线程
        elapsed_ms = _elapsed_ms(started)
        logger.warning("回测运行 #%s 失败：%s", run_id, exc)
        try:
            backtest_store.fail_run(
                settings.meta_dir,
                run_id,
                error=_error_message(exc),
                elapsed_ms=elapsed_ms,
                timezone=settings.timezone,
            )
        except Exception:  # pragma: no cover - 失败写回再失败只能记日志
            logger.exception("回测运行 #%s 写入失败状态时出错", run_id)


# ---------------------------------------------------------------------------
# 基准
# ---------------------------------------------------------------------------


def _chunk_ranges(start: str, end: str) -> list[tuple[str, str]]:
    """把 `[start, end]` 按自然年切成长度不超过 `CHUNK_YEARS` 年的段。"""
    chunks: list[tuple[str, str]] = []
    cursor = date.fromisoformat(start)
    limit = date.fromisoformat(end)
    while cursor <= limit:
        chunk_end = min(date(cursor.year + index_quotes.CHUNK_YEARS - 1, 12, 31), limit)
        chunks.append((cursor.isoformat(), chunk_end.isoformat()))
        cursor = chunk_end + timedelta(days=1)
    return chunks


def _index_covers(series: Sequence[Mapping[str, Any]], trading_dates: Sequence[str]) -> bool:
    """本地指数序列是否覆盖回测交易日首尾（区间起点可用前值填充）。"""
    valid_dates = [row["date"] for row in series if row.get("close") is not None]
    if not valid_dates:
        return False
    return valid_dates[0] <= trading_dates[0] and valid_dates[-1] >= trading_dates[-1]


def _prepare_index_benchmark(
    settings, run: Mapping[str, Any], trading_dates: Sequence[str], index_fetcher
) -> tuple[dict[str, float] | None, str | None]:
    """（信号量之外）确保本地有覆盖回测区间的指数数据，返回 `(日期→点位, 缺失原因)`。

    - `equal_weight` 基准在这里不做事（计算阶段自算），返回 `(None, None)`；
    - 指数基准：本地未覆盖 `trading_dates` 首尾时，从 `startDate` 前 30 个自然日补拉到
      `endDate`（单只指数、≤5 年分段、走 `index_quotes.sync_range`）；
    - 补拉失败或仍不覆盖不抛错：返回 `(None, 原因)`，回测继续并对基准标缺失。
    """
    code = run["benchmark"]
    if code == EQUAL_WEIGHT_BENCHMARK:
        return None, None
    store = IndexStore(settings.index_parquet_dir)
    series = store.series(code)
    if not _index_covers(series, trading_dates):
        buffered_start = (
            date.fromisoformat(run["startDate"]) - timedelta(days=BENCHMARK_BUFFER_DAYS)
        ).isoformat()
        with _BENCHMARK_FETCH_LOCK:
            # 等锁期间别的任务可能已把同一只指数拉好，先复查再决定是否真去拉
            series = store.series(code)
            if not _index_covers(series, trading_dates):
                try:
                    for chunk_start, chunk_end in _chunk_ranges(buffered_start, run["endDate"]):
                        index_quotes.sync_range(
                            settings, code, chunk_start, chunk_end, index_fetcher
                        )
                except Exception as exc:  # noqa: BLE001 基准补拉失败只降级，不阻断策略回测
                    logger.warning("基准指数 %s 补拉失败：%s", code, exc)
                    return None, f"基准指数 {code} 补拉失败：{exc}"
                series = store.series(code)
    if not _index_covers(series, trading_dates):
        return None, f"基准指数 {code} 本地数据未覆盖回测区间 {trading_dates[0]}~{trading_dates[-1]}"
    mapping = {
        row["date"]: float(row["close"])
        for row in series
        if row.get("close") is not None and row["date"] <= trading_dates[-1]
    }
    if not any(day <= trading_dates[0] for day in mapping):
        return None, f"基准指数 {code} 在区间起点 {trading_dates[0]} 无点位"
    return mapping, None


def _equal_weight_benchmark(
    frame: pd.DataFrame, trading_dates: Sequence[str]
) -> dict[str, float]:
    """等权基准：默认硬过滤股票池每日有效 `close/preclose − 1` 简单平均的累计净值。

    口径（spec §8）：硬过滤取默认参数（`tradestatus=1`、非 ST、`amount ≥ 5000 万`、
    `close ≥ 2`、截至当日行情根数 ≥ 60），有效标的指 `close` 与 `preclose` 均 > 0；
    当日无有效标的记 0 收益。首日记 1.0，其后逐日累计（分析器再按首日归一为 1）。
    """
    hard = HARD_FILTER_DEFAULTS
    date_set = set(trading_dates)
    working = frame.loc[frame["date"].isin(date_set)].copy()
    if working.empty:
        return {day: 1.0 for day in trading_dates}

    # 截至当日的行情根数（按传入窗口累计，与目标生成同口径）
    sort_order = frame.sort_values(["code", "date"], kind="mergesort").index
    counts = frame.loc[sort_order].groupby("code", sort=False).cumcount().to_numpy() + 1
    bars = pd.Series(counts, index=sort_order).reindex(working.index)

    mask = pd.to_numeric(working["tradestatus"], errors="coerce") == 1
    if hard["excludeST"] and "isST" in working.columns:
        mask &= ~(pd.to_numeric(working["isST"], errors="coerce") == 1)
    amount = pd.to_numeric(working["amount"], errors="coerce")
    mask &= amount.notna() & (amount >= hard["minAmount"])
    close = pd.to_numeric(working["close"], errors="coerce")
    preclose = pd.to_numeric(working["preclose"], errors="coerce")
    mask &= close.notna() & (close >= hard["minClose"]) & (close > 0)
    mask &= preclose.notna() & (preclose > 0)
    mask &= bars >= hard["minBars"]

    eligible = working.loc[mask]
    returns = close.loc[mask] / preclose.loc[mask] - 1.0
    mean_by_date = returns.groupby(eligible["date"]).mean().to_dict()

    levels: dict[str, float] = {}
    level = 1.0
    for index, day in enumerate(trading_dates):
        if index > 0:
            ret = float(mean_by_date.get(day, 0.0))
            if not math.isfinite(ret):
                ret = 0.0
            level *= 1.0 + ret
        levels[day] = level
    return levels


# ---------------------------------------------------------------------------
# 数据准备与计算
# ---------------------------------------------------------------------------


def _factor_lookback(factor_config: Mapping[str, Any]) -> int:
    """按因子配置（含窗口参数覆盖）推算产出首个有效值所需的最少 K 线根数。"""
    factor_id = factor_config["id"]
    spec = FACTOR_REGISTRY[factor_id]
    params = factor_config.get("params") or {}
    if factor_id == "macd_hist_ratio":
        return int(params.get("slow", 26)) + int(params.get("signal", 9))
    lookback = int(spec["lookback"])
    window_schema = (spec.get("params") or {}).get("window")
    if window_schema is not None and "window" in params:
        lookback += int(params["window"]) - int(window_schema["default"])
    return max(1, lookback)


def _max_lookback(config: Mapping[str, Any]) -> int:
    """策略最大窗口：因子 lookback、硬过滤 minBars 与内置下限 60 取最大。"""
    candidates = [MIN_LOOKBACK_DAYS, int(config["universe"]["hardFilter"]["minBars"])]
    candidates.extend(_factor_lookback(factor) for factor in config["factors"])
    return max(candidates)


def _align_frame(raw: pd.DataFrame) -> pd.DataFrame:
    """在合并后的序列上按 `preclose` 收益链对齐 `back_factor` 并派生 `adjClose`。

    输出保持 `(code, date)` 升序；`back_factor` 列替换为对齐后的因子，
    尾部附加 `adjClose` / `back_factor_aligned` / `adjHigh` / `adjLow`。
    """
    parts: list[pd.DataFrame] = []
    for _, group in raw.groupby("code", sort=True):
        ordered = group.sort_values("date", kind="mergesort")
        aligned = align_back_factor(ordered)
        part = aligned.frame.copy()
        part["adjHigh"] = part["high"] * part["back_factor_aligned"]
        part["adjLow"] = part["low"] * part["back_factor_aligned"]
        part["back_factor"] = part["back_factor_aligned"]
        parts.append(part)
    if not parts:
        return raw.iloc[0:0].copy()
    return pd.concat(parts, ignore_index=True)


def _build_bars(
    frame: pd.DataFrame,
    trading_dates: Sequence[str],
    targets: Mapping[str, Mapping[str, float]],
) -> dict[str, dict[str, DailyBar]]:
    """把合并后的行情行转成引擎输入 `{code: {date: DailyBar}}`。

    引擎只会读取持仓与目标涉及的标的，因此只转换目标里出现过的代码（减少对象构造）。
    """
    target_codes = sorted({code for weights in targets.values() for code in weights})
    if not target_codes:
        return {}
    date_set = set(trading_dates)
    subset = frame.loc[
        frame["date"].isin(date_set) & frame["code"].isin(target_codes)
    ]
    bars: dict[str, dict[str, DailyBar]] = {code: {} for code in target_codes}
    for row in subset.itertuples(index=False):
        bars[row.code][row.date] = DailyBar(
            open=row.open,
            high=row.high,
            low=row.low,
            close=row.close,
            preclose=row.preclose,
            volume=row.volume,
            tradestatus=row.tradestatus,
            is_st=row.isST,
            back_factor=row.back_factor,
        )
    return bars


def _trading_params(params: Mapping[str, Any]) -> TradingParams:
    return TradingParams(
        initial_capital=Decimal(str(params["initialCapital"])),
        execution_price=params["executionPrice"],
        commission_bp=Decimal(str(params["commissionBp"])),
        min_commission=Decimal(str(params["minCommission"])),
        transfer_fee_bp=Decimal(str(params["transferFeeBp"])),
        stamp_duty_sell_bp=Decimal(str(params["stampDutySellBp"])),
        slippage_bp=Decimal(str(params["slippageBp"])),
        volume_participation_cap=Decimal(str(params["volumeParticipationCap"])),
    )


def _suspected_gaps(trading_dates: Sequence[str]) -> list[dict[str, str]]:
    """区间内相邻交易日自然日间隔 >10 天且不属于春节/国庆长假窗口的断档。"""
    gaps: list[dict[str, str]] = []
    for previous, following in zip(trading_dates, trading_dates[1:]):
        delta = (date.fromisoformat(following) - date.fromisoformat(previous)).days
        if delta > GAP_THRESHOLD_DAYS and not _is_holiday_gap(previous, following):
            gaps.append({"fromDate": previous, "toDate": following})
    return gaps


def _is_holiday_gap(previous: str, following: str) -> bool:
    """`(previous, following)` 之间缺失的自然日是否全部落在已知长假窗口内。"""
    cursor = date.fromisoformat(previous) + timedelta(days=1)
    end = date.fromisoformat(following)
    while cursor < end:
        if not _is_known_holiday(cursor):
            return False
        cursor += timedelta(days=1)
    return True


def _is_known_holiday(day: date) -> bool:
    """已知长假窗口：国庆 10/1~10/8、春节除夕至正月十五（正月初一前一日 + 14 天）。"""
    if day.month == 10 and 1 <= day.day <= 8:
        return True
    found_table_year = False
    for year in (day.year, day.year - 1):
        raw = _SPRING_FESTIVAL.get(year)
        if raw is None:
            continue
        found_table_year = True
        start = date.fromisoformat(raw) - timedelta(days=1)
        if start <= day <= start + timedelta(days=15):
            return True
    if found_table_year:
        return False
    # 表外年份的近似窗口（正月初一必在 1/21~2/20，含除夕）
    return (day.month == 1 and day.day >= 20) or (day.month == 2 and day.day <= 20)


def _merged_alias_summary(
    frame_codes: set[str], alias_map: Mapping[str, str]
) -> tuple[int, list[dict[str, str]]]:
    """本次读取范围内实际生效的换码合并簇数与映射对列表。"""
    pairs = [
        {"aliasCode": alias, "masterCode": master}
        for alias, master in sorted(alias_map.items())
        if alias in frame_codes or master in frame_codes
    ]
    clusters = len({pair["masterCode"] for pair in pairs})
    return clusters, pairs


def _build_boundaries(
    *,
    benchmark: str,
    frame_codes: set[str],
    alias_map: Mapping[str, str],
    trading_dates: Sequence[str],
    unexecuted_signals_count: int,
    benchmark_missing: bool,
    benchmark_reason: str | None,
) -> dict[str, Any]:
    clusters, pairs = _merged_alias_summary(frame_codes, alias_map)
    benchmark_note = (
        EQUAL_WEIGHT_BENCHMARK_NOTE if benchmark == EQUAL_WEIGHT_BENCHMARK else INDEX_BENCHMARK_NOTE
    )
    return {
        "universeScope": UNIVERSE_SCOPE_TEXT,
        "delistedCoverage": DELISTED_COVERAGE_TEXT,
        "mergedClusterCount": clusters,
        "mergedAliases": pairs,
        "industryPitNote": INDUSTRY_PIT_NOTE,
        "adjustmentNote": ADJUSTMENT_NOTE,
        "benchmarkNote": benchmark_note,
        "benchmarkMissing": bool(benchmark_missing),
        "benchmarkMissingReason": None if not benchmark_missing else benchmark_reason,
        "rangeAndGaps": {
            "startDate": trading_dates[0],
            "endDate": trading_dates[-1],
            "tradingDays": len(trading_dates),
            "unexecutedSignalsCount": int(unexecuted_signals_count),
            "suspectedGaps": _suspected_gaps(trading_dates),
            "note": GAP_NOTE,
        },
        "disclaimer": DISCLAIMER,
    }


def _positions_json(snapshot) -> str:
    return json.dumps(
        [
            {
                "code": position.code,
                "shares": float(position.shares),
                "price": float(position.price),
                "marketValue": float(position.market_value),
                "weight": float(position.weight),
            }
            for position in snapshot.positions
        ],
        ensure_ascii=False,
        allow_nan=False,
    )


def _ensure_aliases(settings) -> None:
    """保证 `code_alias` 非空；首次构建写 `meta.db` 时对 SQLite 瞬时锁错误退避重试。

    `code_alias._refresh` 走自己的 `BEGIN IMMEDIATE`，与 API 线程的短写事务（如新提交
    插入 running 行）并发时，Windows + WAL 下新连接可能瞬时拿到 `attempt to write a
    readonly database`（`busy_timeout` 不生效，重开连接即可恢复）。`BEGIN IMMEDIATE`
    失败发生在任何写入之前，整函数重试是安全的；表非空时只读一次直接返回。
    """
    last_error: sqlite3.OperationalError | None = None
    for attempt in range(_ALIAS_WRITE_RETRY_ATTEMPTS):
        try:
            ensure_code_aliases(
                settings.meta_dir, settings.parquet_dir, timezone=settings.timezone
            )
            return
        except sqlite3.OperationalError as exc:
            if not any(token in str(exc).lower() for token in _TRANSIENT_SQLITE_TOKENS):
                raise
            last_error = exc
            time.sleep(
                min(_ALIAS_WRITE_RETRY_BASE_DELAY * (attempt + 1), _ALIAS_WRITE_RETRY_MAX_DELAY)
            )
    assert last_error is not None
    raise last_error


def _compute_run(
    settings,
    run: Mapping[str, Any],
    config: Mapping[str, Any],
    stored_dates: Sequence[str],
    trading_dates: Sequence[str],
    benchmark_series: dict[str, float] | None,
    benchmark_reason: str | None,
) -> dict[str, Any]:
    """在计算信号量内完成：合并读取 → 对齐复权 → 目标持仓 → 引擎 → 统计 → 边界声明。"""
    D = list(trading_dates)

    # 换码映射：为空时自动构建一次（非空不重复全库扫描），并发首建串行化
    with _ALIAS_ENSURE_LOCK:
        _ensure_aliases(settings)
    alias_map = load_alias_map(settings.meta_dir, timezone=settings.timezone)

    # 预热：额外向前多读 maxLookback + 10 个库内交易日
    lookback = _max_lookback(config)
    warmup_count = lookback + WARMUP_EXTRA_DAYS
    prior_dates = [day for day in stored_dates if day < D[0]][-warmup_count:]
    read_start = prior_dates[0] if prior_dates else D[0]
    store = ParquetStore(settings.parquet_dir)
    raw = store.merged_range_frame(read_start, D[-1], aliases=alias_map)
    if raw.empty:
        raise ValueError("所选区间内没有可用的行情数据")
    frame = _align_frame(raw)

    # 目标持仓：只用区间交易日序列 D 锚定信号日（预热日期不产生信号与订单）
    watchlist_codes: set[str] | None = None
    if config["universe"]["type"] == "watchlist":
        watchlist_codes = {
            entry.code for entry in load_watchlist(settings.meta_dir) if entry.kind == KIND_STOCK
        }
    targets = build_target_portfolio(
        frame, config, trading_dates=D, watchlist=watchlist_codes
    )
    date_set = set(D)
    targets_in_range = {
        day: weights for day, weights in targets.items() if day in date_set
    }

    # 基准：等权基准在此自算；指数基准在准备阶段已读取/补拉
    benchmark_missing = False
    missing_reason: str | None = None
    if run["benchmark"] == EQUAL_WEIGHT_BENCHMARK:
        benchmark_input: Any = _equal_weight_benchmark(frame, D)
        missing_reason = None
    else:
        benchmark_input = benchmark_series
        if benchmark_input is None:
            benchmark_missing = True
            missing_reason = benchmark_reason or "基准数据缺失"

    bars = _build_bars(frame, D, targets_in_range)
    trading_params = _trading_params(run["params"])
    result, summary = analytics.run_with_analysis(
        D,
        bars,
        targets_in_range,
        params=trading_params,
        benchmark=benchmark_input,
        risk_free_rate=run["params"]["riskFreeRate"],
        split_ratio=run["params"]["splitRatio"],
        include_gross=run["includeGross"],
    )
    if summary.benchmark_nav is None and not benchmark_missing:
        benchmark_missing = True
        missing_reason = "基准序列在区间起点无有效点位"

    boundaries = _build_boundaries(
        benchmark=run["benchmark"],
        frame_codes={str(code) for code in frame["code"].unique()},
        alias_map=alias_map,
        trading_dates=D,
        unexecuted_signals_count=result.unexecuted_signals_count,
        benchmark_missing=benchmark_missing,
        benchmark_reason=missing_reason,
    )
    summary_dict = analytics.summary_to_dict(summary)
    summary_dict["boundaries"] = boundaries
    summary_json = json.dumps(summary_dict, ensure_ascii=False, allow_nan=False)

    capital = trading_params.initial_capital
    benchmark_nav = summary.benchmark_nav
    gross_nav = summary.gross_nav
    daily_rows: list[backtest_store.DailyRow] = []
    for index, snapshot in enumerate(result.snapshots):
        daily_rows.append(
            backtest_store.DailyRow(
                trade_date=snapshot.date,
                nav=float(snapshot.total_value / capital),
                benchmark_nav=None if benchmark_nav is None else float(benchmark_nav[index]),
                gross_nav=None if gross_nav is None else float(gross_nav[index]),
                total_value=float(snapshot.total_value),
                cash=float(snapshot.cash),
                position_count=int(snapshot.position_count),
                positions_json=_positions_json(snapshot),
            )
        )
    order_rows = [
        backtest_store.OrderRow(
            created_date=order.created_date,
            executed_date=order.executed_date,
            code=order.code,
            side=order.side,
            requested_shares=float(order.requested_shares),
            filled_shares=float(order.filled_shares),
            price=None if order.price is None else float(order.price),
            gross_amount=float(order.gross_amount),
            commission=float(order.commission),
            stamp_duty=float(order.stamp_duty),
            transfer_fee=float(order.transfer_fee),
            status=order.status,
            reason=order.reason,
            target_weight=float(order.target_weight),
            force_sell=1 if order.force_sell else 0,
        )
        for order in result.orders
    ]
    return {"summary_json": summary_json, "daily_rows": daily_rows, "order_rows": order_rows}


# ---------------------------------------------------------------------------
# 查询
# ---------------------------------------------------------------------------


def list_backtests(settings, *, page: int = 1, page_size: int = DEFAULT_LIST_PAGE_SIZE) -> dict:
    """回测记录分页列表（id 降序）。"""
    return backtest_store.list_runs(
        settings.meta_dir, page=page, page_size=page_size, timezone=settings.timezone
    )


def get_backtest(settings, run_id: int) -> dict[str, Any]:
    """回测详情（契约字段；不存在抛 `BacktestNotFoundError`）。"""
    record = backtest_store.get_run(settings.meta_dir, run_id, timezone=settings.timezone)
    if record is None:
        raise BacktestNotFoundError(BACKTEST_NOT_FOUND)
    done = record["status"] == backtest_store.STATUS_DONE
    summary = record["summary"] if done else None
    boundaries = summary.get("boundaries") if isinstance(summary, Mapping) else None
    nav_series = (
        backtest_store.get_nav_series(settings.meta_dir, run_id, timezone=settings.timezone)
        if done
        else None
    )
    return {
        "id": record["id"],
        "strategyVersionId": record["strategyVersionId"],
        "startDate": record["startDate"],
        "endDate": record["endDate"],
        "benchmark": record["benchmark"],
        "params": record["params"],
        "status": record["status"],
        "summary": summary,
        "navSeries": nav_series,
        "boundaries": boundaries,
        "error": record["error"],
        "elapsedMs": record["elapsedMs"],
        "createdAt": record["createdAt"],
        "finishedAt": record["finishedAt"],
    }


def list_backtest_orders(
    settings,
    run_id: int,
    *,
    status: str = "all",
    page: int = 1,
    page_size: int = DEFAULT_ORDER_PAGE_SIZE,
) -> dict[str, Any]:
    """某次回测的订单明细分页（可按 status 过滤；run 不存在抛 `BacktestNotFoundError`）。"""
    if status not in ORDER_STATUS_FILTERS:
        raise BacktestValidationError(
            f"未知的订单状态：{status}，可选 {'/'.join(ORDER_STATUS_FILTERS)}"
        )
    data = backtest_store.list_orders(
        settings.meta_dir,
        run_id,
        status=status,
        page=page,
        page_size=page_size,
        timezone=settings.timezone,
    )
    if data is None:
        raise BacktestNotFoundError(BACKTEST_NOT_FOUND)
    return data
