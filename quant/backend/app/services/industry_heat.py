# -*- coding: utf-8 -*-
"""行业温度：一级行业的当日 / 5 日 / 20 日等权涨跌与横截面占比。

口径来自决策票 `.scratch/industry/03-aggregation-semantics.md`，这里一条都不重新发明：

- **后复权自算**：`adjClose = close × back_factor`，单日收益 `adjClose_t / adjClose_{t-1} − 1`，
  不用 `pctChg`（除权日两者会不一致，且要与 `signals` / `rule_eval` / 均线共用一套价格口径）；
- **等权**：行业涨跌 = 有效成分股收益的简单平均，5 日 / 20 日先算个股区间收益再平均；
- **区间两端各有一次有效交易**：终点 `t` 与前推第 N 个交易日 `t−N` 都必须有该股的交易行，
  缺一端就剔除该股，**不做前向填充**；单日口径的「两端」就是 t 与 t−1，因此没有昨收的票
  不进当日样本（否则 `upRatio` 的分子分母不是同一个集合）；
- **有效样本**：当日交易中、非 ST、成交额 > 0、库内 K 线 ≥ `MIN_BARS`（沿用筛选的常量）；
- **样本不足**：有效样本 < 5 只 → 涨跌幅为 `null` 并标 `insufficient`；
- **成交额占比**：分子是该行业有效样本的成交额之和，分母是全市场同口径之和。

这是温度页、日报行业段、筛选显示共用的唯一产出（ADR 0018「消费方不存副本」）。
换口径只改这里一处，页面、推送、筛选才会同时变。

已知偏差（ADR 0018 明写接受）：行业归属只有当前快照，区间内换过行业的票按当前归属回溯。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping

import pandas as pd

from app.config import Settings
from app.services import industry
from app.services.industry import IndustrySnapshot
from app.services.screening import MIN_BARS
from app.storage.parquet_store import ParquetStore

# 三档时间窗；键 `d1` / `d5` / `d20` 直接进响应
WINDOWS = {"d1": 1, "d5": 5, "d20": 20}
# 有效样本下限：低于这个数不输出涨跌幅（2 只股票的平均不是行业涨跌）
MIN_SAMPLES = 5
# 取数窗口要覆盖最长的 20 日口径：t 与 t−20 共 21 个交易日
LOOKBACK = max(WINDOWS.values()) + 1


class NoMarketData(Exception):
    """库内没有可用的交易日行情；接口据此返回 404。"""


class UnknownIndustry(Exception):
    """没有这个一级行业：代码拼错，或给的是二级 / 三级代码。接口据此返回 404。

    二级页的地址是 `/industry/:code`，拼错或粘错层级都会落到这里。返回 404 而不是
    空清单，是为了让前端能回落到一级全景并改写地址，而不是留一张空表在历史里。
    """


def snapshot(settings: Settings, trade_date: str | None = None) -> dict:
    """返回温度页所需的整份数据：元数据 + 31 个一级行业的横截面读数。"""
    return _build(settings, trade_date, parent=None)


def industry_detail(settings: Settings, sw1_code: str, trade_date: str | None = None) -> dict:
    """一个一级行业本身 + 它下面的二级清单（03 号票）。

    `industry` 与 `items` 来自同一次聚合、同一份快照：父行的数字必须与一级全景里
    那一行逐字相等，否则用户点进去会看到两个不同的「银行」。
    """
    return _build(settings, trade_date, parent=sw1_code)


def _build(settings: Settings, trade_date: str | None, parent: str | None) -> dict:
    store = ParquetStore(settings.parquet_dir)
    day = trade_date or store.latest_date()
    if day is None:
        raise NoMarketData("当日行情尚未入库")

    view = industry.snapshot(settings.meta_dir)
    if view.is_empty:
        # 没导分类与有没有行情是两件事，页面文案不同，所以这里不报 404。
        # 分类为空时也不校验代码：此时「这个行业存不存在」还没有答案，页面该说的是
        # 「分类尚未导入」，而不是把用户带到一级全景去猜。
        payload: dict = {"tradeDate": day, "classification": None, "items": []}
        if parent is not None:
            payload["industry"] = None
        return payload

    if parent is not None:
        node = view.node(parent)
        if node is None or node.level != 1:
            raise UnknownIndustry(f"没有这个一级行业：{parent}")

    frame = store.window_frame(day, LOOKBACK)
    if frame.empty or str(frame["date"].max()) != day:
        raise NoMarketData("当日行情尚未入库")

    bars = store.bar_counts(day)
    top = _aggregate(frame, bars, day, view, view.level(1), level=1)
    if parent is None:
        return {
            "tradeDate": day,
            "classification": {"importedAt": view.imported_at, "coverage": view.coverage},
            "items": top,
        }

    children = [node for node in view.children(parent) if node.level == 2]
    return {
        "tradeDate": day,
        "classification": {"importedAt": view.imported_at, "coverage": view.coverage},
        "industry": next(item for item in top if item["code"] == parent),
        "items": _aggregate(frame, bars, day, view, children, level=2),
    }


@dataclass(frozen=True)
class _Sample:
    """一天的全市场有效样本：各窗口的个股收益、成交额与全市场成交额合计。"""

    returns: dict[str, pd.Series]
    amounts: pd.Series
    market_amount: float


def _aggregate(
    frame: pd.DataFrame,
    bars: Mapping[str, int],
    day: str,
    view: IndustrySnapshot,
    nodes: list,
    *,
    level: int,
) -> list[dict]:
    """一层行业的读数。`nodes` 决定出哪些行，`level` 决定按哪一级归属分组。

    一级与二级走同一个函数：分组键不同，其余（有效样本、三档窗口、成交额占比）
    完全一致，因此「二级的样本数加总等于一级」不是靠事后对齐，而是同一批股票。
    """
    # 停牌行与缺后复权价的行不进任何窗口（与 `_load_window` 同口径）
    frame = frame[(frame["tradestatus"] == 1) & frame["adjClose"].notna()]
    dates = sorted(frame["date"].unique())

    latest = frame[frame["date"] == day].set_index("code")
    enough_bars = latest.index.isin([code for code, count in bars.items() if count >= MIN_BARS])
    candidates = latest[enough_bars & (latest["isST"] == 0) & (latest["amount"] > 0)]

    returns = _window_returns(frame, dates, candidates["adjClose"])
    sample_frame = candidates.loc[candidates.index.intersection(returns["d1"].index)]
    if sample_frame.empty:
        return [_item(node, [], None) for node in nodes]

    sample = _Sample(
        returns=returns,
        amounts=sample_frame["amount"],
        market_amount=float(sample_frame["amount"].sum()),
    )
    groups = _group_by_level(sample_frame.index, view, level)
    return [_item(node, groups.get(node.code, []), sample) for node in nodes]


def _window_returns(frame: pd.DataFrame, dates: list[str], adj_close: pd.Series) -> dict[str, pd.Series]:
    """各窗口的个股区间收益（百分数）。端点缺失的股票不会出现在结果里。"""
    returns: dict[str, pd.Series] = {}
    for key, window in WINDOWS.items():
        if len(dates) <= window:
            returns[key] = pd.Series(dtype=float)
            continue
        base = frame[frame["date"] == dates[-1 - window]].set_index("code")["adjClose"]
        ratio = adj_close / base.reindex(adj_close.index)
        ratio = ratio.replace([float("inf"), float("-inf")], float("nan"))
        returns[key] = ((ratio - 1) * 100).dropna()
    return returns


def _group_by_level(codes, view: IndustrySnapshot, level: int) -> dict[str, list[str]]:
    """股票 → 指定层级行业代码。没有归属的股票不进任何行业（不猜、不并到「其他」）。"""
    groups: dict[str, list[str]] = {}
    for code in codes:
        found = view.lookup(code)
        if found is not None:
            key = found.sw1_code if level == 1 else found.sw2_code
            groups.setdefault(key, []).append(code)
    return groups


def _item(node, codes: list[str], sample: _Sample | None) -> dict:
    """一个一级行业的读数。`sample` 为空表示这一天没有任何可用样本。"""
    count = len(codes)
    insufficient = count < MIN_SAMPLES
    pct = {
        key: None if (insufficient or sample is None) else _mean_returns(sample.returns[key], codes)
        for key in WINDOWS
    }
    up_count = (
        0 if sample is None else int(sample.returns["d1"].reindex(codes).gt(0).sum())
    )
    share = (
        None
        if sample is None or not sample.market_amount
        else float(sample.amounts.reindex(codes).fillna(0).sum()) / sample.market_amount * 100
    )
    return {
        "code": node.code,
        "name": node.name,
        "pct": pct,
        "upCount": up_count,
        "upRatio": None if not count else up_count / count,
        "sampleCount": count,
        "amountShare": share,
        "insufficient": insufficient,
    }


def _mean_returns(returns: pd.Series, codes: list[str]) -> float | None:
    """行业内等权平均；该窗口可用样本不足 5 只时为 null（端点缺失会把票剔出去）。"""
    values = returns.reindex(codes).dropna()
    if len(values) < MIN_SAMPLES:
        return None
    return float(values.mean())
