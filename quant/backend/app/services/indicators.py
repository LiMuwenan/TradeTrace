# -*- coding: utf-8 -*-
"""详情页副图的指标计算：均线、EMA、MACD。

三条约束来自 ADR 0012：

- **价格输入由调用方决定**：这里只认字段名（`close` / `adjClose`），不复权口径由
  `stock_detail` 映射后传进来，指标与均线因此永远同源；
- **MACD 柱乘 2**：国内行情软件的柱是 `2 × (DIF − DEA)`，与软件对不上会被当成算错；
- **暖机期留空**：不足窗口的均线与 MACD 都给 `null` 而不是给个未收敛的数，
  与均线「不足窗口留空」的既有纪律一致。

全是纯函数，只吃 bar 序列，不碰存储——停牌、复权、区间裁剪都由调用方先处理好。
"""
from __future__ import annotations

# 成交量均线的窗口：与「量比」的 5 日窗口同量级，看柱子和线的偏离就能读出放缩量
VOLUME_MA_WINDOW = 5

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
