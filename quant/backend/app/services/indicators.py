# -*- coding: utf-8 -*-
"""指标计算：详情页副图的均线、EMA、MACD，以及共享的 ATR(14) 与均线斜率。

三条约束来自 ADR 0012：

- **价格输入由调用方决定**：这里只认字段名（`close` / `adjClose`），不复权口径由
  `stock_detail` 映射后传进来，指标与均线因此永远同源；
- **MACD 柱乘 2**：国内行情软件的柱是 `2 × (DIF − DEA)`，与软件对不上会被当成算错；
- **暖机期留空**：不足窗口的均线与 MACD 都给 `null` 而不是给个未收敛的数，
  与均线「不足窗口留空」的既有纪律一致。

共享交易计划指标（`atr` / `ma_slope`）是回测与计划求值的唯一实现：按信号内核口径
只认后复权价、停牌行不参与窗口、窗口不足返回 None。其余展示指标仍是纯函数，只吃
bar 序列，不碰存储——停牌、复权、区间裁剪由调用方先处理好。
"""
from __future__ import annotations

import math
from dataclasses import dataclass

# 成交量均线的窗口：与「量比」的 5 日窗口同量级，看柱子和线的偏离就能读出放缩量
VOLUME_MA_WINDOW = 5

ATR_WINDOW = 14
MA_SLOPE_WINDOW = 60
# 回看 N 个交易日；模板参数会显式传入，这里只是独立调用时的默认值
MA_SLOPE_LOOKBACK = 5

MA_SLOPE_UP = "up"
MA_SLOPE_FLAT = "flat"
MA_SLOPE_DOWN = "down"


DEFAULT_MACD = (12, 26, 9)
MAX_MACD_PARAM = 200

MACD_PARAM_MESSAGE = (
    f"MACD 参数应为 fast<slow 且都在 1-{MAX_MACD_PARAM} 之间，形如 macd=12,26,9"
)


def moving_average(
    bars: list[dict], window: int, field: str
) -> list[float | None]:
    """简单移动平均，与 bars 等长；不足窗口的前 `window - 1` 个点为 None。

    窗口内只要有一个值缺失（停牌补位、指数没有该字段）就整体返回 None——
    把缺失当 0 会把均线拉低，比空着更误导。
    """
    values = [bar.get(field) for bar in bars]
    out: list[float | None] = [None] * len(values)
    total = 0.0
    missing = 0
    for index, value in enumerate(values):
        if value is None:
            missing += 1
        else:
            total += float(value)
        if index >= window:
            dropped = values[index - window]
            if dropped is None:
                missing -= 1
            else:
                total -= float(dropped)
        if index >= window - 1 and missing == 0:
            out[index] = round(total / window, 4)
    return out


def ema(values: list[float], span: int) -> list[float]:
    """指数移动平均，与输入等长；种子取第一个值（与行情软件一致）。

    无界递归：整条序列都会影响最后一个点，所以调用方必须传全量历史，
    不能只传展示区间，否则区间起点处的值会系统性偏离。
    """
    alpha = 2 / (span + 1)
    out: list[float] = []
    previous: float | None = None
    for value in values:
        previous = value if previous is None else alpha * value + (1 - alpha) * previous
        out.append(previous)
    return out


def macd(
    bars: list[dict], field: str, fast: int, slow: int, signal: int
) -> dict[str, list[float | None]]:
    """MACD：DIF = EMA(fast) − EMA(slow)，DEA = EMA(signal, DIF)，柱 = 2 × (DIF − DEA)。

    前 `slow + signal - 1` 根统一置 None：DEA 要吃到足够多的 DIF 才收敛，
    这段区间里的柱既不能用于判断也不能用于对账。
    """
    closes = [float(bar[field]) for bar in bars]
    fast_ema = ema(closes, fast)
    slow_ema = ema(closes, slow)
    dif = [fast_value - slow_value for fast_value, slow_value in zip(fast_ema, slow_ema)]
    dea = ema(dif, signal)
    hist = [2 * (dif_value - dea_value) for dif_value, dea_value in zip(dif, dea)]

    warmup = slow + signal - 1  # 下标 < warmup 的一律留空

    def masked(values: list[float]) -> list[float | None]:
        return [None if index < warmup else round(value, 4) for index, value in enumerate(values)]

    return {"dif": masked(dif), "dea": masked(dea), "hist": masked(hist)}


def parse_macd_params(raw: str | None) -> tuple[int, int, int]:
    """解析 `macd=12,26,9`；空串取默认值，非法值抛 ValueError（消息可直接展示）。"""
    text = (raw or "").strip()
    if not text:
        return DEFAULT_MACD

    parts = text.split(",")
    if len(parts) != 3:
        raise ValueError(MACD_PARAM_MESSAGE)
    try:
        fast, slow, signal = (int(part) for part in parts)
    except ValueError as exc:
        raise ValueError(MACD_PARAM_MESSAGE) from exc

    def valid(value: int) -> bool:
        return 1 <= value <= MAX_MACD_PARAM

    if not (valid(fast) and valid(slow) and valid(signal)) or fast >= slow:
        raise ValueError(MACD_PARAM_MESSAGE)
    return fast, slow, signal


# --- 共享交易计划指标：回测与计划求值的唯一实现 ------------------------------


@dataclass(frozen=True)
class MaSlope:
    """某交易日的均线斜率读数：今日均线对比 N 个有效交易日前的同一均线。"""

    change: float
    change_pct: float
    direction: str


def _is_trading(bar: dict) -> bool:
    """与信号内核 `trading_bars` 同口径：停牌行不参与窗口。"""
    return int(bar.get("tradestatus", 1)) == 1


def _finite(value: object) -> float | None:
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def atr(bars: list[dict], window: int = ATR_WINDOW) -> list[float | None]:
    """Wilder 真实波幅均值（ATR），与 `bars` 等长。

    - 只认后复权 `adjHigh` / `adjLow` / `adjClose`，不混入不复权价；
    - 停牌行与缺价行不参与窗口，对应位置返回 None；上一有效交易日的收盘作为次日 TR
      的昨收，停牌期间不更新昨收；
    - 首根有效 K 线没有昨收，TR 取 `adjHigh − adjLow`；
    - 第 `window` 个有效交易日才有值：首值取前 `window` 个 TR 的简单平均，之后按
      Wilder 平滑 `ATR_t = (ATR_{t-1} × (window − 1) + TR_t) ÷ window`。
    """
    if window < 1:
        raise ValueError("ATR 窗口必须 ≥ 1")

    out: list[float | None] = [None] * len(bars)
    ranges: list[float] = []
    indices: list[int] = []
    previous_close: float | None = None
    for index, bar in enumerate(bars):
        if not _is_trading(bar):
            continue
        high = _finite(bar.get("adjHigh"))
        low = _finite(bar.get("adjLow"))
        close = _finite(bar.get("adjClose"))
        if high is None or low is None or close is None:
            continue
        if previous_close is None:
            true_range = high - low
        else:
            true_range = max(
                high - low, abs(high - previous_close), abs(low - previous_close)
            )
        ranges.append(true_range)
        indices.append(index)
        previous_close = close

    if len(ranges) < window:
        return out

    value = sum(ranges[:window]) / window
    out[indices[window - 1]] = round(value, 4)
    for position in range(window, len(ranges)):
        value = (value * (window - 1) + ranges[position]) / window
        out[indices[position]] = round(value, 4)
    return out


def ma_slope(
    bars: list[dict],
    window: int = MA_SLOPE_WINDOW,
    lookback: int = MA_SLOPE_LOOKBACK,
    field: str = "adjClose",
    *,
    flat_pct: float = 0.0,
) -> list[MaSlope | None]:
    """均线斜率：今日 `window` 日均线对比 `lookback` 个有效交易日前的同一均线。

    与 `bars` 等长；停牌行与缺价行不参与窗口、对应位置为 None，有效交易日不足
    `window + lookback` 根时整体为空。均线直接复用 `moving_average`，与展示口径
    同一份实现。`flat_pct` 是「走平」的相对变化阈值（单位 %，默认 0，由模板参数传入）。
    """
    if window < 1 or lookback < 1:
        raise ValueError("均线窗口与回看天数必须 ≥ 1")

    out: list[MaSlope | None] = [None] * len(bars)
    valid_bars: list[dict] = []
    indices: list[int] = []
    for index, bar in enumerate(bars):
        if not _is_trading(bar):
            continue
        if _finite(bar.get(field)) is None:
            continue
        valid_bars.append(bar)
        indices.append(index)

    if len(valid_bars) < window + lookback:
        return out

    moving = moving_average(valid_bars, window, field)
    for position in range(window - 1 + lookback, len(valid_bars)):
        today = moving[position]
        before = moving[position - lookback]
        if today is None or before is None or before <= 0:
            continue
        change = today - before
        change_pct = change / before * 100
        if abs(change_pct) <= flat_pct:
            direction = MA_SLOPE_FLAT
        elif change_pct > 0:
            direction = MA_SLOPE_UP
        else:
            direction = MA_SLOPE_DOWN
        out[indices[position]] = MaSlope(
            change=round(change, 4),
            change_pct=round(change_pct, 4),
            direction=direction,
        )
    return out
