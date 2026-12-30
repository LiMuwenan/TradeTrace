# -*- coding: utf-8 -*-
"""技术指标计算：均线、EMA、MACD、DMI、BOLL、KDJ、RSI、量比、OBV、MFI、ATR。

三条约束来自 ADR 0012（回测内核沿用）：

- **价格输入由调用方决定**：这里只认字段名（`close` / `adjClose` / `high` / `low`），
  不复权口径由调用方映射后传进来（跨日比较的指标传对齐后的复权序列），指标与均线因此永远同源；
- **MACD 柱乘 2**：国内行情软件的柱是 `2 × (DIF − DEA)`，与软件对不上会被当成算错；
- **暖机期留空**：不足窗口的指标都给 `None` 而不是给个未收敛的数或 0，
  与均线「不足窗口留空」的既有纪律一致。

全是纯函数，只吃 bar 序列（`dict` 列表）或数值序列，不碰存储——停牌、复权、区间裁剪都由调用方
先处理好。bar 序列里的缺失字段、`None`、`NaN` 一律当成空值。`*_series` 是数值序列版本，保留完整
精度，供因子内核（`app.backtest.factors`）复用；bar 版本的函数沿用详情页口径保留 4 位小数。
"""
from __future__ import annotations

import math
from collections.abc import Iterable, Sequence

import numpy as np
import pandas as pd

# 成交量均线的窗口：与「量比」的 5 日窗口同量级，看柱子和线的偏离就能读出放缩量
VOLUME_MA_WINDOW = 5

DEFAULT_MA_WINDOW = 20
DEFAULT_EMA_SPAN = 26
DEFAULT_MACD = (12, 26, 9)
MAX_MACD_PARAM = 200

DEFAULT_DMI_N = 14
DEFAULT_BOLL = (20, 2.0)
DEFAULT_KDJ = (9, 3, 3)
DEFAULT_RSI_N = 14
DEFAULT_VOLUME_RATIO_WINDOW = 5
DEFAULT_MFI_N = 14
DEFAULT_ATR_N = 14

MACD_PARAM_MESSAGE = (
    f"MACD 参数应为 fast<slow 且都在 1-{MAX_MACD_PARAM} 之间，形如 macd=12,26,9"
)


# ---------------------------------------------------------------------------
# 内部工具：取值清理、前向填充、整数校验、空值转换
# ---------------------------------------------------------------------------


def _clean(value: object) -> float | None:
    """把 bar 里的值转成有限 float；None、缺失、NaN、非数值都返回 None。"""
    if value is None:
        return None
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _clean_values(bars: list[dict], field: str) -> list[float | None]:
    return [_clean(bar.get(field)) for bar in bars]


def _check_window(name: str, value: object, minimum: int = 1) -> int:
    """校验窗口类参数为正整数；不合法时抛带参数名的中文 ValueError。"""
    if isinstance(value, bool) or not isinstance(value, (int, np.integer)) or int(value) < minimum:
        raise ValueError(f"{name} 必须为不小于 {minimum} 的整数，收到 {value!r}")
    return int(value)


def _round_list(values: Iterable[float | None], digits: int = 4) -> list[float | None]:
    rounded: list[float | None] = []
    for value in values:
        if value is None or not math.isfinite(float(value)):
            rounded.append(None)
        else:
            rounded.append(round(float(value), digits))
    return rounded


def _none_list(values: Iterable[object]) -> list[float | None]:
    """numpy / pandas 序列 → list，非有限值统一转 None（输出对齐「不足给 None 不填 0」）。"""
    result: list[float | None] = []
    for item in values:
        if item is None:
            result.append(None)
            continue
        number = float(item)  # type: ignore[arg-type]
        result.append(number if math.isfinite(number) else None)
    return result


def _forward_fill(values: Sequence[float | None]) -> list[float]:
    """前向填充 None：缺失日沿用前值（复权价平盘延续），开头缺失保持 NaN。"""
    filled: list[float] = []
    previous: float | None = None
    for value in values:
        if value is not None:
            previous = value
        filled.append(float("nan") if previous is None else previous)
    return filled


def _ffill_np(values: np.ndarray) -> np.ndarray:
    """numpy 版前向填充：NaN 沿用前值，开头 NaN 保持 NaN。"""
    out = np.asarray(values, dtype=float).copy()
    missing = ~np.isfinite(out)
    if not missing.any():
        return out
    indices = np.where(~missing, np.arange(out.size), 0)
    np.maximum.accumulate(indices, out=indices)
    return out[indices]


def _ewm_series(seed: float, rest: np.ndarray, alpha: float) -> np.ndarray:
    """一阶平滑：首值取 seed，之后 y_t = α·x_t + (1 − α)·y_{t−1}。"""
    values = np.concatenate(([seed], np.asarray(rest, dtype=float)))
    return pd.Series(values).ewm(alpha=alpha, adjust=False).mean().to_numpy(dtype=float)


def _ewm_with_seed(values: pd.Series, period: int, seed: float) -> pd.Series:
    """pandas 版一阶平滑，初值 seed；空值位置沿用前值（状态不变）。"""
    series = pd.Series([seed], dtype=float)
    series = pd.concat([series, pd.Series(values, dtype=float).reset_index(drop=True)], ignore_index=True)
    # ignore_na=True：空值日只沿用前值、不衰减已有状态的权重
    smoothed = series.ewm(alpha=1.0 / period, adjust=False, ignore_na=True).mean().iloc[1:]
    smoothed.index = values.index
    return smoothed


# ---------------------------------------------------------------------------
# 均线 / EMA / MACD
# ---------------------------------------------------------------------------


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


def ma(bars: list[dict], window: int = DEFAULT_MA_WINDOW, field: str = "close") -> list[float | None]:
    """简单均线 `ma`：默认 20 日，复用现有 `moving_average` 实现。"""
    return moving_average(bars, _check_window("window", window, 1), field)


def ema(values: list[float], span: int = DEFAULT_EMA_SPAN) -> list[float]:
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


def macd_series(
    closes: Sequence[float | None],
    fast: int = DEFAULT_MACD[0],
    slow: int = DEFAULT_MACD[1],
    signal: int = DEFAULT_MACD[2],
) -> dict[str, list[float | None]]:
    """MACD 数值序列版（完整精度，None/NaN 视为缺失）。

    DIF = EMA(fast) − EMA(slow)，DEA = EMA(signal, DIF)，柱 hist = 2 × (DIF − DEA)。
    前 `slow + signal - 1` 根（从首个有效值起算）统一为 None：DEA 要吃到足够多的 DIF 才收敛。
    中间缺失的价格按平盘延续参与平滑，但缺失日当天输出 None。
    """
    fast = _check_window("fast", fast, 1)
    slow = _check_window("slow", slow, 2)
    signal = _check_window("signal", signal, 1)
    if fast >= slow:
        raise ValueError(f"MACD 参数需满足 fast < slow，收到 fast={fast}, slow={slow}")

    values = [_clean(value) for value in closes]
    total = len(values)
    result: dict[str, list[float | None]] = {
        "dif": [None] * total,
        "dea": [None] * total,
        "hist": [None] * total,
    }
    start = next((index for index, value in enumerate(values) if value is not None), None)
    if start is None:
        return result

    filled = _forward_fill(values[start:])
    fast_ema = ema(filled, fast)
    slow_ema = ema(filled, slow)
    dif = [fast_value - slow_value for fast_value, slow_value in zip(fast_ema, slow_ema)]
    dea = ema(dif, signal)
    hist = [2 * (dif_value - dea_value) for dif_value, dea_value in zip(dif, dea)]

    warmup = start + slow + signal - 1  # 下标 < warmup 的一律留空
    for offset in range(len(filled)):
        index = start + offset
        if index < warmup or values[index] is None:
            continue
        result["dif"][index] = dif[offset]
        result["dea"][index] = dea[offset]
        result["hist"][index] = hist[offset]
    return result


def macd(
    bars: list[dict],
    field: str = "close",
    fast: int = DEFAULT_MACD[0],
    slow: int = DEFAULT_MACD[1],
    signal: int = DEFAULT_MACD[2],
) -> dict[str, list[float | None]]:
    """MACD：`dif` / `dea` / `hist` 三条与 bars 等长的序列（保留 4 位小数）。

    前 `slow + signal - 1` 根统一置 None：这段区间里的柱既不能用于判断也不能用于对账。
    """
    raw = macd_series(_clean_values(bars, field), fast, slow, signal)
    return {key: _round_list(values) for key, values in raw.items()}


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


# ---------------------------------------------------------------------------
# DMI / ADX
# ---------------------------------------------------------------------------


def dmi(
    bars: list[dict],
    n: int = DEFAULT_DMI_N,
    high_field: str = "high",
    low_field: str = "low",
    close_field: str = "close",
) -> dict[str, list[float | None]]:
    """DMI / ADX：`pdi` / `mdi` / `adx`（Wilder 平滑，保留 4 位小数）。

    基于 high / low / close（跨日比较需传同口径复权序列）：
    - +DM / −DM 取当日高低点相对前一日的更大变动方向；TR 用经典口径
      `max(high−low, |high−prevClose|, |low−prevClose|)`；
    - 前 n 根平滑窗口不足：`pdi` / `mdi` 从下标 n 起才有值；
    - `adx` 前 `2n − 1` 根为 None，首个 ADX 取前 n 个 DX 的均值，之后 Wilder 平滑。
    """
    n = _check_window("n", n, 1)
    total = len(bars)
    out: dict[str, list[float | None]] = {
        "pdi": [None] * total,
        "mdi": [None] * total,
        "adx": [None] * total,
    }
    highs = _clean_values(bars, high_field)
    lows = _clean_values(bars, low_field)
    closes = _clean_values(bars, close_field)

    true_ranges: list[float | None] = [None] * total
    plus_dm: list[float | None] = [None] * total
    minus_dm: list[float | None] = [None] * total
    for index in range(1, total):
        high, low = highs[index], lows[index]
        prev_high, prev_low, prev_close = highs[index - 1], lows[index - 1], closes[index - 1]
        if high is None or low is None or prev_high is None or prev_low is None or prev_close is None:
            continue
        true_ranges[index] = max(high - low, abs(high - prev_close), abs(low - prev_close))
        up_move = high - prev_high
        down_move = prev_low - low
        plus_dm[index] = up_move if up_move > down_move and up_move > 0 else 0.0
        minus_dm[index] = down_move if down_move > up_move and down_move > 0 else 0.0

    smoothed_tr: float | None = None
    smoothed_plus = 0.0
    smoothed_minus = 0.0
    seed: list[tuple[float, float, float]] = []
    dx_values: list[float | None] = [None] * total
    for index in range(1, total):
        true_range = true_ranges[index]
        plus = plus_dm[index]
        minus = minus_dm[index]
        if true_range is None or plus is None or minus is None:
            if smoothed_tr is None:
                seed = []
            continue
        if smoothed_tr is None:
            seed.append((true_range, plus, minus))
            if len(seed) != n:
                continue
            smoothed_tr = sum(item[0] for item in seed)
            smoothed_plus = sum(item[1] for item in seed)
            smoothed_minus = sum(item[2] for item in seed)
        else:
            smoothed_tr = smoothed_tr - smoothed_tr / n + true_range
            smoothed_plus = smoothed_plus - smoothed_plus / n + plus
            smoothed_minus = smoothed_minus - smoothed_minus / n + minus

        if smoothed_tr > 0:
            pdi = 100.0 * smoothed_plus / smoothed_tr
            mdi = 100.0 * smoothed_minus / smoothed_tr
        else:
            pdi = 0.0
            mdi = 0.0
        out["pdi"][index] = round(pdi, 4)
        out["mdi"][index] = round(mdi, 4)
        dx_values[index] = 100.0 * abs(pdi - mdi) / (pdi + mdi) if pdi + mdi > 0 else 0.0

    adx: float | None = None
    dx_seed: list[float] = []
    for index in range(n, total):
        dx = dx_values[index]
        if dx is None:
            if adx is None:
                dx_seed = []
            continue
        if adx is None:
            dx_seed.append(dx)
            if len(dx_seed) != n:
                continue
            adx = sum(dx_seed) / n
        else:
            adx = (adx * (n - 1) + dx) / n
        out["adx"][index] = round(adx, 4)
    return out


# ---------------------------------------------------------------------------
# BOLL
# ---------------------------------------------------------------------------


def boll_series(
    closes: Sequence[float | None],
    window: int = DEFAULT_BOLL[0],
    width: float = DEFAULT_BOLL[1],
) -> dict[str, list[float | None]]:
    """布林带数值序列版：`upper` / `mid` / `lower`（完整精度）。

    `mid = MA(window)`，标准差取**总体标准差（ddof=0）**（与主流行情软件一致），
    `upper / lower = mid ± width × std`；窗口内有一个缺失值就整体为 None。
    """
    window = _check_window("window", window, 2)
    width_value = float(width)
    if not math.isfinite(width_value) or width_value <= 0:
        raise ValueError(f"布林带宽 width 必须为正数，收到 {width!r}")

    series = pd.Series([_clean(value) for value in closes], dtype=float)
    mid = series.rolling(window, min_periods=window).mean()
    std = series.rolling(window, min_periods=window).std(ddof=0)
    return {
        "upper": _none_list(mid + width_value * std),
        "mid": _none_list(mid),
        "lower": _none_list(mid - width_value * std),
    }


def boll(
    bars: list[dict],
    window: int = DEFAULT_BOLL[0],
    width: float = DEFAULT_BOLL[1],
    field: str = "close",
) -> dict[str, list[float | None]]:
    """布林带：`upper` / `mid` / `lower`（保留 4 位小数，总体标准差 ddof=0）。"""
    raw = boll_series(_clean_values(bars, field), window, width)
    return {key: _round_list(values) for key, values in raw.items()}


# ---------------------------------------------------------------------------
# KDJ
# ---------------------------------------------------------------------------


def kdj_series(
    highs: Sequence[float | None],
    lows: Sequence[float | None],
    closes: Sequence[float | None],
    n: int = DEFAULT_KDJ[0],
    k_period: int = DEFAULT_KDJ[1],
    d_period: int = DEFAULT_KDJ[2],
) -> dict[str, list[float | None]]:
    """KDJ 数值序列版：`k` / `d` / `j`（完整精度）。

    `RSV = (close − minLow_n) / (maxHigh_n − minLow_n) × 100`，分母为 0 时 RSV 取 50；
    `K = (1 − 1/k_period)·prevK + (1/k_period)·RSV`，`D` 同理，K / D 初值 50；`J = 3K − 2D`。
    n 根高低价不足时（前 n − 1 根）为 None；缺失日沿用前值状态但当日输出 None。
    """
    n = _check_window("n", n, 1)
    k_period = _check_window("k_period", k_period, 1)
    d_period = _check_window("d_period", d_period, 1)

    high_series = pd.Series([_clean(value) for value in highs], dtype=float)
    low_series = pd.Series([_clean(value) for value in lows], dtype=float)
    close_series = pd.Series([_clean(value) for value in closes], dtype=float)
    if not (len(high_series) == len(low_series) == len(close_series)):
        raise ValueError("KDJ 输入的 high / low / close 长度不一致")

    lowest = low_series.rolling(n, min_periods=n).min()
    highest = high_series.rolling(n, min_periods=n).max()
    spread = highest - lowest
    window_ok = spread.notna() & close_series.notna()
    normal = window_ok & (spread != 0)
    zero_spread = window_ok & (spread == 0)

    rsv = pd.Series(np.nan, index=close_series.index, dtype=float)
    rsv.loc[normal] = ((close_series - lowest)[normal] / spread[normal]) * 100.0
    rsv.loc[zero_spread] = 50.0

    k = _ewm_with_seed(rsv, k_period, 50.0).where(rsv.notna())
    d = _ewm_with_seed(k, d_period, 50.0).where(k.notna())
    j = (3.0 * k - 2.0 * d).where(k.notna() & d.notna())
    return {"k": _none_list(k), "d": _none_list(d), "j": _none_list(j)}


def kdj(
    bars: list[dict],
    n: int = DEFAULT_KDJ[0],
    k_period: int = DEFAULT_KDJ[1],
    d_period: int = DEFAULT_KDJ[2],
    high_field: str = "high",
    low_field: str = "low",
    close_field: str = "close",
) -> dict[str, list[float | None]]:
    """KDJ：`k` / `d` / `j`（保留 4 位小数；RSV 分母为 0 取 50，K/D 初值 50）。"""
    raw = kdj_series(
        _clean_values(bars, high_field),
        _clean_values(bars, low_field),
        _clean_values(bars, close_field),
        n,
        k_period,
        d_period,
    )
    return {key: _round_list(values) for key, values in raw.items()}


# ---------------------------------------------------------------------------
# RSI
# ---------------------------------------------------------------------------


def rsi_series(closes: Sequence[float | None], n: int = DEFAULT_RSI_N) -> list[float | None]:
    """RSI 数值序列版（完整精度，Wilder 平滑）。

    首个均值取前 n 个涨跌幅的简单平均，之后 `avg = (prev × (n−1) + 当前) / n`；
    `RSI = 100 − 100 / (1 + avgUp / avgDown)`：`avgDown = 0` 且 `avgUp > 0` 取 100，
    两者均为 0 取 50；不足 n 个涨跌幅（前 n 根）为 None。
    """
    n = _check_window("n", n, 1)
    values = np.asarray(
        [float("nan") if _clean(value) is None else float(value) for value in closes], dtype=float
    )
    total = values.size
    result = np.full(total, np.nan)
    finite = np.isfinite(values)
    if not finite.any():
        return _none_list(result)
    start = int(np.argmax(finite))

    # 缺失日按平盘（沿用前值）参与平滑，但当日输出 None
    prices = _ffill_np(values)[start:]
    changes = np.diff(prices)
    if changes.size < n:
        return _none_list(result)

    gains = np.maximum(changes, 0.0)
    losses = np.maximum(-changes, 0.0)
    alpha = 1.0 / n
    avg_gain = _ewm_series(float(gains[:n].mean()), gains[n:], alpha)
    avg_loss = _ewm_series(float(losses[:n].mean()), losses[n:], alpha)
    with np.errstate(divide="ignore", invalid="ignore"):
        rsi = np.where(
            avg_loss == 0.0,
            np.where(avg_gain > 0.0, 100.0, 50.0),
            100.0 - 100.0 / (1.0 + avg_gain / avg_loss),
        )
    result[start + n : start + n + rsi.size] = rsi
    result[~finite] = np.nan
    return _none_list(result)


def rsi(bars: list[dict], n: int = DEFAULT_RSI_N, field: str = "close") -> list[float | None]:
    """RSI：与 bars 等长（保留 4 位小数）；前 n 根为 None。"""
    return _round_list(rsi_series(_clean_values(bars, field), n))


# ---------------------------------------------------------------------------
# 量比 / OBV / MFI / ATR
# ---------------------------------------------------------------------------


def volume_ratio(bars: list[dict], window: int = DEFAULT_VOLUME_RATIO_WINDOW, field: str = "volume") -> list[float | None]:
    """量比：当日成交量 ÷ 前 window 日均量（**不含当日**）；与 bars 等长（保留 4 位小数）。

    前 window 日里任何一天成交量缺失（或均量为 0）都为 None——不把缺失当 0 拉低均量。
    """
    window = _check_window("window", window, 1)
    volumes = _clean_values(bars, field)
    total = len(volumes)
    out: list[float | None] = [None] * total
    for index in range(window, total):
        today = volumes[index]
        if today is None:
            continue
        previous = volumes[index - window : index]
        if any(value is None for value in previous):
            continue
        average = sum(previous) / window  # type: ignore[arg-type]
        if average <= 0:
            continue
        out[index] = round(today / average, 4)
    return out


def obv(
    bars: list[dict],
    volume_field: str = "volume",
    close_field: str = "close",
    preclose_field: str = "preclose",
) -> list[float | None]:
    """能量潮 OBV：`close > preclose` 加当日量、`<` 减量、相等加 0，逐日累计（保留 4 位小数）。

    方向用当日 `preclose` 比较而不是前一日 `close`，除权日方向不被跳空扭曲。
    某日量价缺失时当日输出 None（累计值保持不变，后续有效日继续累计）。
    """
    total = len(bars)
    out: list[float | None] = [None] * total
    running = 0.0
    for index, bar in enumerate(bars):
        volume = _clean(bar.get(volume_field))
        close = _clean(bar.get(close_field))
        preclose = _clean(bar.get(preclose_field))
        if volume is None or close is None or preclose is None:
            continue
        if close > preclose:
            running += volume
        elif close < preclose:
            running -= volume
        out[index] = round(running, 4)
    return out


def mfi(
    bars: list[dict],
    n: int = DEFAULT_MFI_N,
    high_field: str = "high",
    low_field: str = "low",
    close_field: str = "close",
    volume_field: str = "volume",
) -> list[float | None]:
    """资金流量指标 MFI：典型价 `TP = (high + low + close) / 3`，按 TP 较前一日涨跌分流。

    正 / 负资金流为 `TP × volume`，窗口内 n 个变动求和得资金流量比：
    `MFI = 100 − 100 / (1 + 正流 / 负流)`，即 `100 × 正流 / (正流 + 负流)`；
    负向资金流为 0 且正流 > 0 取 100，双向均为 0 取 50；不足 n 个变动（前 n 根）为 None。
    """
    n = _check_window("n", n, 1)
    total = len(bars)
    typical: list[float | None] = []
    flows: list[float | None] = []
    for bar in bars:
        high = _clean(bar.get(high_field))
        low = _clean(bar.get(low_field))
        close = _clean(bar.get(close_field))
        volume = _clean(bar.get(volume_field))
        if high is None or low is None or close is None:
            typical.append(None)
            flows.append(None)
            continue
        price = (high + low + close) / 3.0
        typical.append(price)
        flows.append(None if volume is None else price * volume)

    positive: list[float | None] = [None] * total
    negative: list[float | None] = [None] * total
    for index in range(1, total):
        price, prev_price, flow = typical[index], typical[index - 1], flows[index]
        if price is None or prev_price is None or flow is None:
            continue
        if price > prev_price:
            positive[index], negative[index] = flow, 0.0
        elif price < prev_price:
            positive[index], negative[index] = 0.0, flow
        else:
            positive[index], negative[index] = 0.0, 0.0

    pos_sum = pd.Series(positive, dtype=float).rolling(n, min_periods=n).sum().to_numpy()
    neg_sum = pd.Series(negative, dtype=float).rolling(n, min_periods=n).sum().to_numpy()
    out: list[float | None] = [None] * total
    for index in range(total):
        pos, neg = float(pos_sum[index]), float(neg_sum[index])
        if not (math.isfinite(pos) and math.isfinite(neg)):
            continue
        if neg == 0.0:
            out[index] = 100.0 if pos > 0.0 else 50.0
        elif pos + neg > 0.0:
            out[index] = round(100.0 * pos / (pos + neg), 4)
    return out


def atr(
    bars: list[dict],
    n: int = DEFAULT_ATR_N,
    high_field: str = "high",
    low_field: str = "low",
    preclose_field: str = "preclose",
) -> list[float | None]:
    """平均真实波幅 ATR（保留 4 位小数）。

    `TR = max(high − low, |high − preclose|, |low − preclose|)`（用当日 `preclose`，
    不用前一日 close，除权日不产生假振幅）；Wilder 平滑：前 n 根为 None，
    首个 ATR 取第 2 ~ n+1 根 TR 的简单平均，之后 `ATR = (prev × (n−1) + TR) / n`。
    """
    n = _check_window("n", n, 1)
    total = len(bars)
    true_ranges: list[float | None] = []
    for bar in bars:
        high = _clean(bar.get(high_field))
        low = _clean(bar.get(low_field))
        preclose = _clean(bar.get(preclose_field))
        if high is None or low is None or preclose is None:
            true_ranges.append(None)
            continue
        true_ranges.append(max(high - low, abs(high - preclose), abs(low - preclose)))

    out: list[float | None] = [None] * total
    seed: list[float] = []
    current: float | None = None
    for index in range(1, total):
        true_range = true_ranges[index]
        if current is None:
            if true_range is None:
                seed = []
                continue
            seed.append(true_range)
            if len(seed) == n:
                current = sum(seed) / n
                out[index] = round(current, 4)
            continue
        if true_range is None:
            continue
        current = (current * (n - 1) + true_range) / n
        out[index] = round(current, 4)
    return out
