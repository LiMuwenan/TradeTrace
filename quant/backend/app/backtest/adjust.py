# -*- coding: utf-8 -*-
"""`preclose` 收益链：单标的连续复权价与对齐后复权因子的纯计算。

口径（spec §3）：

- 有效交易日：`tradestatus == 1` 且 `close`、`preclose` 均非空且 `> 0`；
- 有效日乘数 `m_t = close_t / preclose_t`，无效日（停牌、缺价等）`m_t = 1`；
- 连续复权价 `adjClose`：
  - 锚点取序列**首行**的原始 `back_factor` 记为 `bf_0`（非空且 `> 0`，否则按 1），
    序列首个有效交易日 `i0` 令 `adjClose_{i0} = close_{i0} × bf_0`；
    若整段都没有有效交易日，退化到首个 `close > 0` 的行做同式锚定；仍没有则全为 NaN；
  - 后续每日 `adjClose_t = adjClose_{t−1} × m_t`；`i0` 之前的无效日按 `m = 1` 平盘向前填充；
  - 因此任意两交易日 `adjClose` 之比只由区间内逐日 `close / preclose` 复利决定，
    不受原始 `back_factor` 跳变（换码拼接、缺因子事件）影响。
- 对齐后复权因子 `back_factor_aligned_t = adjClose_t / close_t`（`close_t` 非空且 `> 0`），
  恒等式 `close_t × back_factor_aligned_t == adjClose_t`（绝对/相对误差 < `INVARIANT_TOLERANCE`）；
  非除权日（`preclose_t ==` 上一行 `close`）因子数学上不变，直接沿用上一行因子，
  避免 `adjClose / close` 往返除法的末位漂移（超大累计因子上漂移会被放大）；
  `close` 为空或 `<= 0` 的异常行沿用前一行有效因子（此前无有效因子时用 `bf_0`），
  并计入 `anomalous_rows`。

本模块只依赖 numpy / pandas，不读存储、不拼 SQL；回测读取器与重算工具共用这一份公式。
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
import pandas as pd

REQUIRED_COLUMNS = ("date", "close", "preclose", "tradestatus", "back_factor")

# 恒等式 `close × back_factor_aligned == adjClose` 的数值容差
INVARIANT_TOLERANCE = 1e-9


@dataclass(frozen=True)
class AlignResult:
    """单标的序列的重算结果：原列 + `adjClose` + `back_factor_aligned`。"""

    frame: pd.DataFrame
    anomalous_rows: int


class AdjustChain:
    """单标的按 `preclose` 收益链推进的连续复权计算器，支持分段（跨年份）流式喂入。

    同一标的的每一段都必须按日期升序、且后一段的日期全部晚于前一段。分段连续调用
    与把整条序列一次性交给 `compute_adj_close` / `align_back_factor` 等价。
    """

    def __init__(self, anchor_factor: float = 1.0) -> None:
        anchor = float(anchor_factor) if anchor_factor is not None else 1.0
        self.anchor_factor = anchor if math.isfinite(anchor) and anchor > 0 else 1.0
        self._adj: float | None = None
        self._factor: float | None = None
        # 上一行原始收盘价：用于识别非除权日（preclose == 上一行 close）
        self._last_close: float | None = None

    def advance(
        self,
        close: np.ndarray | pd.Series,
        preclose: np.ndarray | pd.Series,
        tradestatus: np.ndarray | pd.Series,
        back_factor: np.ndarray | pd.Series | None = None,
    ) -> tuple[np.ndarray, np.ndarray, int]:
        """吃进一段按日期升序的行，返回 `(adjClose, back_factor_aligned, 异常行数)`。

        `back_factor` 仅为保持调用形状一致而接受，公式不依赖它（锚点因子在构造时给定）。
        """
        close_arr = _float_array(close)
        preclose_arr = _float_array(preclose)
        status_arr = _float_array(tradestatus)
        n = close_arr.shape[0]
        if n == 0:
            return np.empty(0, dtype=float), np.empty(0, dtype=float), 0

        valid = (
            (status_arr == 1)
            & np.isfinite(close_arr)
            & (close_arr > 0)
            & np.isfinite(preclose_arr)
            & (preclose_arr > 0)
        )
        multiplier = np.ones(n, dtype=float)
        if valid.any():
            multiplier[valid] = close_arr[valid] / preclose_arr[valid]

        adj = np.empty(n, dtype=float)
        if self._adj is None:
            valid_idx = np.flatnonzero(valid)
            if valid_idx.size:
                anchor_index = int(valid_idx[0])
            else:
                price_idx = np.flatnonzero(np.isfinite(close_arr) & (close_arr > 0))
                anchor_index = int(price_idx[0]) if price_idx.size else -1
            if anchor_index < 0:
                adj[:] = np.nan
            else:
                anchor = close_arr[anchor_index] * self.anchor_factor
                adj[anchor_index] = anchor
                if anchor_index + 1 < n:
                    adj[anchor_index + 1 :] = anchor * np.cumprod(multiplier[anchor_index + 1 :])
                if anchor_index > 0:
                    adj[:anchor_index] = anchor
        else:
            adj[:] = self._adj * np.cumprod(multiplier)

        last_adj = adj[-1]
        if np.isfinite(last_adj):
            self._adj = float(last_adj)

        price_ok = np.isfinite(close_arr) & (close_arr > 0) & np.isfinite(adj)
        valid_pos = np.flatnonzero(price_ok)
        baseline = self._factor if self._factor is not None else self.anchor_factor
        if valid_pos.size == 0:
            factors = np.full(n, baseline, dtype=float)
            self._factor = float(factors[-1])
            self._last_close = _finite_or_none(close_arr[-1])
            return adj, factors, n

        computed = np.full(n, np.nan, dtype=float)
        computed[price_ok] = adj[price_ok] / close_arr[price_ok]
        # 非除权日（preclose == 上一行 close）因子数学上不变，直接沿用上一行因子，
        # 避免 `adj / close` 往返除法的末位漂移；在超大累计因子（1e80 级）上该漂移会被
        # 放大成 1e64 的绝对差，干扰下游「因子有变化即除权日」的判定。
        prev_close = np.empty(n, dtype=float)
        prev_close[0] = self._last_close if self._last_close is not None else np.nan
        prev_close[1:] = close_arr[:-1]
        carry = valid & price_ok & np.isfinite(prev_close) & (preclose_arr == prev_close)
        raw = np.where(carry, np.nan, computed)
        index = np.where(np.isfinite(raw), np.arange(n), -1)
        np.maximum.accumulate(index, out=index)
        factors = np.full(n, baseline, dtype=float)
        filled = index >= 0
        factors[filled] = raw[index[filled]]
        if not filled.all():
            # 段首连续无效行沿用上一段末尾因子（无上一段时为锚点因子）
            factors[~filled] = baseline
        self._factor = float(factors[-1])
        self._last_close = _finite_or_none(close_arr[-1])
        return adj, factors, int(n - valid_pos.size)


def compute_adj_close(series: pd.DataFrame) -> pd.DataFrame:
    """按 `preclose` 收益链计算连续复权序列，返回带派生 `adjClose` 列的副本。

    输入：单一标的、按 `date` 升序的 DataFrame，至少含
    `date, close, preclose, tradestatus, back_factor`；其余列原样保留。
    锚点：`bf_0` 取首行原始 `back_factor`（非空且 >0，否则 1），首个有效交易日的
    `adjClose = close × bf_0`，其后逐日乘 `close/preclose`（无效日为 1）。
    """
    _require_columns(series)
    _require_ascending(series)
    chain = AdjustChain(_anchor_factor(series["back_factor"]))
    adj, _, _ = chain.advance(
        _numeric(series["close"]),
        _numeric(series["preclose"]),
        _numeric(series["tradestatus"]),
    )
    result = series.copy()
    result["adjClose"] = adj
    return result


def align_back_factor(series: pd.DataFrame) -> AlignResult:
    """按收益链重算单标的序列的对齐后复权因子。

    返回副本追加 `adjClose` 与 `back_factor_aligned` 两列：
    `back_factor_aligned_t = adjClose_t / close_t`（`close_t` 非空且 >0），
    因此每个有效价格行严格满足 `close_t × back_factor_aligned_t == adjClose_t`
    （误差 < `INVARIANT_TOLERANCE`）；`close` 为空或 `<= 0` 的异常行沿用前一行
    有效因子并计入 `AlignResult.anomalous_rows`。
    """
    _require_columns(series)
    _require_ascending(series)
    chain = AdjustChain(_anchor_factor(series["back_factor"]))
    adj, factors, anomalies = chain.advance(
        _numeric(series["close"]),
        _numeric(series["preclose"]),
        _numeric(series["tradestatus"]),
    )
    frame = series.copy()
    frame["adjClose"] = adj
    frame["back_factor_aligned"] = factors
    return AlignResult(frame=frame, anomalous_rows=anomalies)


def _require_columns(series: pd.DataFrame) -> None:
    missing = [column for column in REQUIRED_COLUMNS if column not in series.columns]
    if missing:
        raise ValueError(f"序列缺少必需列：{', '.join(missing)}")


def _require_ascending(series: pd.DataFrame) -> None:
    if len(series) > 1 and not series["date"].is_monotonic_increasing:
        raise ValueError("输入序列必须按 date 升序排列（单一标的）")


def _anchor_factor(back_factor: pd.Series) -> float:
    if len(back_factor) == 0:
        return 1.0
    first = pd.to_numeric(back_factor, errors="coerce").iloc[0]
    if pd.isna(first) or not math.isfinite(float(first)) or float(first) <= 0:
        return 1.0
    return float(first)


def _numeric(column: pd.Series) -> np.ndarray:
    return pd.to_numeric(column, errors="coerce").to_numpy(dtype=float)


def _float_array(values: np.ndarray | pd.Series) -> np.ndarray:
    array = np.asarray(values, dtype=float)
    return array.reshape(-1)


def _finite_or_none(value: float) -> float | None:
    number = float(value)
    return number if math.isfinite(number) else None
