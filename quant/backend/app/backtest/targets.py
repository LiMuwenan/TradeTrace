# -*- coding: utf-8 -*-
"""目标持仓生成器：策略配置 + 窗口行情 → 调仓信号日目标持仓表（纯计算）。

口径（spec §5、§6，04 号票）：

- **输入**：调用方传入的窗口行情长表（可含早于目标区间的预热历史）与策略配置；
  本模块不读库、不读 Parquet。`frame` 至少含 `date`（`YYYY-MM-DD` 字符串）、`code`、
  `tradestatus`、`amount`，以及硬过滤/因子/过滤条件所需的列（`close`、`isST`、
  复权价 `adjClose` 或 `close`+`back_factor`、`peTTM` 等）；`(code, date)` 必须唯一。
  过滤条件引用的指标分量（如 `ma20`）由调用方预先算好并作为数值列附带。
- **信号日锚定**（`resolve_signal_dates`）：
  - `everyNDays`：`D[0]` 收盘为首个信号日（初始建仓），之后索引 `0, N, 2N, ...`；
  - `weekly` / `monthly`：每个自然周（ISO 周）/ 自然月的最后一个落在 `D` 内的交易日，
    且 `D[0]` 必为初始建仓信号日。
- **信号日只用 `≤ t` 数据**：硬过滤在信号日 `t` 当天行上执行——非停牌
  （`tradestatus == 1`）是强制条件；`hardFilter.enabled` 为真时再应用 `excludeST`、
  `minAmount`（当日 `amount >= 阈值`）、`minClose`（当日 `close >= 阈值`）、
  `minBars`（截至 t 的可用行情根数 `>= 阈值`）。`minBars` 按传入 `frame` 中该代码
  截至信号日的行情行数计数（与因子内核 `bars_upto` 同口径）；调用方须保证预热窗口
  不短于配置的 `minBars`（回测服务读取 `maxLookback + 10` 个交易日，≥60）。
  `universe.type == "watchlist"` 时候选仅限调用方传入的 `watchlist` 代码集合。
- **过滤条件**：全部条件 AND；算子 `gt` 严格大于、`lt` 严格小于、`gte` / `lte`
  含等号、`between` 为闭区间 `[value, max]`；信号日字段为空则不通过。
- **打分顺序（spec §5）**：先在信号日应用 universe（`all` / `watchlist`）、硬过滤与
  全部过滤条件筛出候选池，再只在候选池内做因子缩尾、位次得分与加权合成 S
  （复用因子内核 `compute_strategy_scores` 的 `candidates` 口径）；候选池外标的不参与
  排名、也不影响池内缩尾分位。综合得分为空（当日停牌/ST/历史不足等）的标的不参与排序。
- **Top N 与 tie-break**：按综合得分 `S` 降序取前 `topN`；并列时按 20 日均成交额
  （复用因子内核 `amount_mean_20` 的窗口口径）降序，再按主代码字典序升序。
- **权重分配**：`equal` 等权；`score` 按综合得分占比（若存在非正值则整体平移使
  最小值到 0.01 保底）；两者都支持 `maxWeight` 封顶并迭代再分配给未封顶标的；
  若全部标的都被封顶且权重和 < 1，剩余权重保留为现金（输出权重和 < 1）。
  同一调仓日权重之和 ≤ 1.0（正常满仓 = 1.0，浮点误差 < 1e-9）。
- **输出**：`{信号日: {主代码: 目标权重}}`，只包含请求的交易日区间 `D` 内的信号日
  （预热日期不产生目标）；即使当日无合格候选也保留该信号日键（值为 `{}`，表示清仓）。
"""
from __future__ import annotations

import math
import numbers
from collections.abc import Iterable, Mapping, Sequence
from datetime import date
from typing import Any

import pandas as pd

from app.backtest.factors import compute_factor_values, compute_strategy_scores
from app.backtest.strategy_config import (
    DEFAULT_REBALANCE_N,
    REBALANCE_FREQS,
    REBALANCE_N_MAX,
    REBALANCE_N_MIN,
    validate_strategy_config,
)

# 单票封顶迭代时判断「超过上限」的浮点容差
_CAP_EPS = 1e-12


# ---------------------------------------------------------------------------
# 调仓信号日锚定
# ---------------------------------------------------------------------------


def _rebalance_params(rebalance: Mapping[str, Any]) -> tuple[str, int]:
    if not isinstance(rebalance, Mapping):
        raise ValueError("rebalance 必须为对象")
    freq = rebalance.get("freq")
    if freq not in REBALANCE_FREQS:
        raise ValueError(
            f"rebalance.freq 只能为 {' / '.join(REBALANCE_FREQS)}，收到 {freq!r}"
        )
    n = rebalance.get("n", DEFAULT_REBALANCE_N)
    if isinstance(n, bool) or not isinstance(n, numbers.Integral):
        raise ValueError(f"rebalance.n 必须为整数，收到 {n!r}")
    n = int(n)
    if not REBALANCE_N_MIN <= n <= REBALANCE_N_MAX:
        raise ValueError(
            f"rebalance.n 应在 {REBALANCE_N_MIN}~{REBALANCE_N_MAX} 之间，收到 {n}"
        )
    return str(freq), n


def _normalize_trading_dates(trading_dates: Iterable[str]) -> list[str]:
    if isinstance(trading_dates, (str, bytes)):
        raise ValueError("trading_dates 必须为 YYYY-MM-DD 日期字符串序列")
    normalized: list[str] = []
    seen: set[str] = set()
    for value in trading_dates:
        if not isinstance(value, str):
            raise ValueError(f"交易日必须为 YYYY-MM-DD 字符串，收到 {value!r}")
        try:
            parsed = date.fromisoformat(value)
        except ValueError as exc:
            raise ValueError(f"交易日格式应为 YYYY-MM-DD，收到 {value!r}") from exc
        iso = parsed.isoformat()
        if iso not in seen:
            seen.add(iso)
            normalized.append(iso)
    normalized.sort()
    return normalized


def resolve_signal_dates(trading_dates: Sequence[str], rebalance: Mapping[str, Any]) -> list[str]:
    """按调仓规则确定信号日（升序返回，仅包含传入交易日序列内的日期）。

    - `everyNDays`：索引 `0, N, 2N, ...`（`D[0]` 为首个信号日）；
    - `weekly`：每个 ISO 自然周内最后一个交易日 + 必含 `D[0]`（首周初始建仓）；
    - `monthly`：每个自然月内最后一个交易日 + 必含 `D[0]`。
    """
    freq, n = _rebalance_params(rebalance)
    dates = _normalize_trading_dates(trading_dates)
    if not dates:
        return []
    if freq == "everyNDays":
        return dates[::n]

    parsed = [date.fromisoformat(value) for value in dates]
    last_in_group: dict[tuple[int, int], str] = {}
    for value, day in zip(dates, parsed):
        if freq == "weekly":
            iso = day.isocalendar()
            key = (int(iso[0]), int(iso[1]))
        else:
            key = (day.year, day.month)
        last_in_group[key] = value
    signals = set(last_in_group.values())
    signals.add(dates[0])
    return [value for value in dates if value in signals]


# ---------------------------------------------------------------------------
# 候选池：硬过滤与过滤条件
# ---------------------------------------------------------------------------


def _numeric_column(series: pd.Series) -> pd.Series:
    converted = pd.to_numeric(series, errors="coerce")
    return converted.astype("float64")


def _require_columns(frame: pd.DataFrame, columns: Sequence[str], role: str) -> None:
    missing = [column for column in columns if column not in frame.columns]
    if missing:
        raise ValueError(f"{role}缺少必需列：{'、'.join(missing)}")


def _compare_filter(values: pd.Series, condition: Mapping[str, Any]) -> pd.Series:
    op = condition["op"]
    threshold = condition["value"]
    if op == "gt":
        result = values > threshold
    elif op == "lt":
        result = values < threshold
    elif op == "gte":
        result = values >= threshold
    elif op == "lte":
        result = values <= threshold
    else:  # between：闭区间
        result = (values >= threshold) & (values <= condition["max"])
    # float64 列的 NaN 比较结果为 False，这里统一转成普通 bool 掩码
    return result.fillna(False).astype(bool)


def _eligible_signal_rows(
    working: pd.DataFrame,
    bars: pd.Series,
    normalized: Mapping[str, Any],
    signal_dates: Sequence[str],
    watchlist_codes: set[str],
) -> pd.DataFrame:
    """返回所有信号日上同时通过硬过滤与过滤条件的行。"""
    signal_set = set(signal_dates)
    rows = working.loc[working["date"].isin(signal_set)]
    if rows.empty:
        return rows

    index = rows.index
    mask = _numeric_column(rows["tradestatus"]) == 1.0

    universe = normalized["universe"]
    if universe["type"] == "watchlist":
        # 自选集合由调用方传入；未传视为空集合（无候选）
        mask &= rows["code"].isin(watchlist_codes)

    hard = universe["hardFilter"]
    if hard["enabled"]:
        if hard["excludeST"] and "isST" in rows.columns:
            is_st = _numeric_column(rows["isST"])
            mask &= ~(is_st == 1.0)
        amount = _numeric_column(rows["amount"])
        mask &= amount.notna() & (amount >= hard["minAmount"])
        close = _numeric_column(rows["close"])
        mask &= close.notna() & (close >= hard["minClose"])
        mask &= bars.loc[index] >= hard["minBars"]

    for condition in normalized["filters"]:
        field = condition["field"]
        mask &= _compare_filter(_numeric_column(rows[field]), condition)

    return rows.loc[mask.astype(bool)]


# ---------------------------------------------------------------------------
# 权重分配
# ---------------------------------------------------------------------------


def _apply_weight_cap(base: dict[str, float], cap: float) -> dict[str, float]:
    """对 base（权重和为 1）做单票上限封顶，剩余权重按原比例迭代再分配。

    全部标的都被封顶后若仍有剩余额度，直接留作现金（结果权重和 < 1）。
    """
    remaining = dict(base)
    budget = 1.0
    result: dict[str, float] = {}
    while remaining:
        total = sum(remaining.values())
        if total <= 0:
            break
        scale = budget / total
        capped = [code for code, weight in remaining.items() if weight * scale > cap + _CAP_EPS]
        if not capped:
            for code, weight in remaining.items():
                result[code] = min(weight * scale, cap)
            break
        for code in capped:
            result[code] = cap
            budget -= cap
            del remaining[code]
        if budget <= 0:
            break
    return result


def _allocate_weights(
    selected: Sequence[tuple[str, float, float | None]], portfolio: Mapping[str, Any]
) -> dict[str, float]:
    if not selected:
        return {}
    codes = [code for code, _, _ in selected]
    if portfolio["weightMethod"] == "equal":
        share = 1.0 / len(codes)
        base = {code: share for code in codes}
    else:
        scores = [score for _, score, _ in selected]
        minimum = min(scores)
        if minimum <= 0:
            # 有非正值时整体平移，使最小值保底为 0.01
            shift = 0.01 - minimum
            scores = [score + shift for score in scores]
        total = sum(scores)
        base = {code: score / total for code, score in zip(codes, scores)}
    cap = portfolio["maxWeight"]
    if cap is None:
        return base
    return _apply_weight_cap(base, float(cap))


def _rank_key(item: tuple[str, float, float | None]) -> tuple[float, int, float, str]:
    code, score, amount = item
    if amount is not None and math.isfinite(amount):
        # 综合得分降序 → 20 日均成交额降序 → 主代码字典序升序
        return (-score, 0, -amount, code)
    return (-score, 1, 0.0, code)


def _group_values(result: pd.DataFrame, value_column: str) -> dict[str, dict[str, float]]:
    grouped: dict[str, dict[str, float]] = {}
    if result.empty:
        return grouped
    for day, group in result.groupby("date", sort=False):
        grouped[str(day)] = {
            str(code): float(value) for code, value in zip(group["code"], group[value_column])
        }
    return grouped


# ---------------------------------------------------------------------------
# 目标持仓表入口
# ---------------------------------------------------------------------------


def build_target_portfolio(
    frame: pd.DataFrame,
    config: Mapping[str, Any],
    *,
    trading_dates: Sequence[str] | None = None,
    watchlist: Iterable[str] | None = None,
) -> dict[str, dict[str, float]]:
    """策略配置 + 窗口行情 → `{信号日: {主代码: 目标权重}}`（纯函数）。

    参数
    ----
    frame
        窗口行情长表（可含预热历史），列要求见模块说明；`(code, date)` 唯一。
    config
        策略配置对象（结构见 `strategy_config.validate_strategy_config`）。
    trading_dates
        目标区间的交易日升序列表 `D`（如回测区间 `[startDate, endDate]` 内的库内
        交易日）；缺省取 `frame` 中全部日期。早于 `D[0]` 的预热日期不会产生目标。
    watchlist
        `universe.type == "watchlist"` 时的自选代码集合；其他类型忽略该参数。
    """
    if not isinstance(frame, pd.DataFrame):
        raise ValueError("frame 必须为 pandas DataFrame")
    normalized = validate_strategy_config(config)

    _require_columns(frame, ("date", "code", "tradestatus"), "目标生成")
    _require_columns(frame, ("amount",), "并列排序（20 日均成交额）")
    hard = normalized["universe"]["hardFilter"]
    if hard["enabled"]:
        # 硬过滤开启时 minClose 必用 close；amount 已在上方校验
        _require_columns(frame, ("close",), "硬过滤")
    if frame.duplicated(subset=["date", "code"]).any():
        raise ValueError("行情数据存在重复的 (code, date)")

    for condition in normalized["filters"]:
        field = condition["field"]
        if field not in frame.columns:
            raise ValueError(
                f"过滤条件字段「{field}」在输入行情中不存在（指标分量需调用方预先算好并作为列传入）"
            )
        if not pd.api.types.is_numeric_dtype(frame[field]):
            raise ValueError(f"过滤条件字段「{field}」必须为数值列")

    if trading_dates is None:
        raw_dates = frame["date"].tolist() if not frame.empty else []
        dates = _normalize_trading_dates(str(value) for value in raw_dates)
    else:
        dates = _normalize_trading_dates(trading_dates)
    signals = resolve_signal_dates(dates, normalized["rebalance"])
    if not signals:
        return {}

    # 统一日期为 ISO 字符串（不改调用方入参），并在独立 RangeIndex 上计算
    working = frame.reset_index(drop=True).copy()
    working["date"] = working["date"].astype(str)

    # 每只代码截至各行的可用行情根数（按 code、date 升序累计）
    sort_order = working.sort_values(["code", "date"], kind="stable").index
    sorted_rows = working.loc[sort_order]
    bars_sorted = sorted_rows.groupby("code", sort=False).cumcount().to_numpy() + 1
    bars = pd.Series(bars_sorted, index=sort_order).reindex(working.index)

    watchlist_codes = {str(code) for code in (watchlist or ())}
    eligible_rows = _eligible_signal_rows(working, bars, normalized, signals, watchlist_codes)
    eligible_by_date: dict[str, list[str]] = {}
    if not eligible_rows.empty:
        for day, group in eligible_rows.groupby("date", sort=False):
            eligible_by_date[str(day)] = group["code"].astype(str).tolist()

    computed = compute_strategy_scores(
        working,
        normalized["factors"],
        signal_dates=signals,
        candidates=eligible_by_date,
    )
    scores_by_date = _group_values(computed, "score")
    amount_means = compute_factor_values(working, ["amount_mean_20"], dates=signals)
    amounts_by_date = _group_values(amount_means, "amount_mean_20")

    portfolio = normalized["portfolio"]
    top_n = int(portfolio["topN"])
    targets: dict[str, dict[str, float]] = {}
    for signal_date in signals:
        scores = scores_by_date.get(signal_date, {})
        amounts = amounts_by_date.get(signal_date, {})
        ranked: list[tuple[str, float, float | None]] = []
        for code in eligible_by_date.get(signal_date, ()):
            score = scores.get(code)
            if score is None or not math.isfinite(score):
                continue
            amount = amounts.get(code)
            ranked.append((code, float(score), None if amount is None else float(amount)))
        ranked.sort(key=_rank_key)
        targets[signal_date] = _allocate_weights(ranked[:top_n], portfolio)
    return targets
