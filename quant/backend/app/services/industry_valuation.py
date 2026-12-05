# -*- coding: utf-8 -*-
"""行业内估值百分位（05 号票）：这只票在同行里贵不贵。

**估值样本与 `industry_heat` 的有效样本刻意不同，两个函数分开、不互相调用**（ADR 0018）：

- 有效样本（算行业涨跌）：剔 ST、停牌、成交额 0、K 线不足 60 根——等权均值对噪声敏感；
- 估值样本（算行业内百分位）：当日交易中、该指标 > 0 即可，不剔 ST、不限成交额、
  不要求 K 线长度——百分位只回答「可比价格在同行里排第几」，掺进流动性门槛就变成
  「又便宜又活跃」，与术语表里的定义冲突。

**百分位口径**：把样本按指标从小到大排，取当前值所处的位置，0 最小、100 最大，取整。
同值并列取较低位次（`bisect_left`），不做插值——样本全等的退化情形会一起落在 0，
真实浮点 PE 不会出现。样本不足 20 只返回 `None`：n=20 对应 5% 的粒度，n=5 只有五档，
写「12%」是编出来的精度。

**行业归属取当前快照**（ADR 0018），所以这是「当期横截面位置」，不是历史分位。
"""
from __future__ import annotations

import bisect
import math
from dataclasses import dataclass
from typing import Iterable

from app.services.industry import IndustrySnapshot

# 最小样本：低于这个数不出百分位（页面显示「样本不足」）
MIN_SAMPLES = 20


@dataclass(frozen=True)
class Valuation:
    """一只票的估值读数。`pe_percentile` / `pb_percentile` 为空表示算不出来。"""

    industry_code: str | None
    industry_name: str | None
    pe: float | None
    pb: float | None
    pe_percentile: int | None
    pb_percentile: int | None
    # 该一级行业的 PE 估值样本数（分母，不是结果范围）；无行业时为 0
    sample_size: int


def rank(
    rows: Iterable[tuple[str, object, object]], view: IndustrySnapshot
) -> dict[str, Valuation]:
    """给当日交易中的股票算行业内百分位。

    `rows` 是 `(code, peTTM, pbMRQ)` 的当日快照；PE 只让 `peTTM > 0` 的票进分母，
    PB 只让 `pbMRQ > 0` 的票进分母。没有行业归属的票不产出读数——不猜、不并到「其他」。
    """
    grouped: dict[str, list[tuple[str, float | None, float | None]]] = {}
    for code, pe, pb in rows:
        found = view.lookup(code)
        if found is None:
            continue
        grouped.setdefault(found.sw1_code, []).append((code, _finite(pe), _finite(pb)))

    result: dict[str, Valuation] = {}
    for industry_code, members in grouped.items():
        pe_sample = sorted(value for _, value, _ in members if _positive(value))
        pb_sample = sorted(value for _, _, value in members if _positive(value))
        node = view.node(industry_code)
        for code, pe, pb in members:
            result[code] = Valuation(
                industry_code=industry_code,
                industry_name=None if node is None else node.name,
                pe=pe,
                pb=pb,
                pe_percentile=_percentile(pe_sample, pe),
                pb_percentile=_percentile(pb_sample, pb),
                sample_size=len(pe_sample),
            )
    return result


def _percentile(sample: list[float], value: float | None) -> int | None:
    """`value` 在已排序样本里的百分位；样本不足或指标非正时为 None。"""
    if len(sample) < MIN_SAMPLES or not _positive(value):
        return None
    position = bisect.bisect_left(sample, value)
    return round(position / (len(sample) - 1) * 100)


def _finite(value: object) -> float | None:
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _positive(value: float | None) -> bool:
    return value is not None and value > 0
