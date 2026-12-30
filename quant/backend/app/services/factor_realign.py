# -*- coding: utf-8 -*-
"""年度 Parquet `back_factor` 对齐重算工具（默认 dry-run，显式 apply 才写盘）。

口径见 spec §3 与 `app.backtest.adjust`：

- 逐标的（按原代码分组、日期升序、跨所选年份连续）用 `preclose` 收益链算 `adjClose`，
  重算 `back_factor_t = adjClose_t / close_t`；锚点取该标的在所选范围内首行的原始
  `back_factor`（缺失或非正按 1）；
- 重算后任意有效价格行满足 `close × back_factor == adjClose`；`close` 为空的异常行
  沿用前一行有效因子并计入异常计数；
- 默认只读：输出对账报告（各年行数、日期范围、旧/新因子比值极值、改前/改后
  `close×bf` 日收益与 `pctChg` 偏差 >0.5pp 的行数、异常跳变 Top 20），不建备份、不写文件；
- `apply=True`：写盘前先把所有目标年份文件整年复制到备份根目录下的时间戳子目录，
  逐文件核对备份 SHA-256 与原件一致（不一致立即中止、不写任何原文件）；随后逐年份
  用临时文件 + `os.replace` 原子替换，保持年份文件名、行数、schema 与全部非因子列不变；
  写后重读取验证不变量（`close × back_factor == adjClose` 按相对误差 ≤ 1e-9 判定，
  因为早年异常比值累计出的超大复权价上一个 float64 ulp 已远大于绝对 1e-9），
  失败报错并带备份位置；
- 写盘完成后可调用 `after_apply` 回调（预留用于触发换码代码映射刷新，避免工具直接
  import 存储层映射模块造成循环依赖；回调异常记入报告，不掩盖已完成的写盘）。

真实行情目录 `--apply` 属于数据维护动作，执行前请先看 dry-run 对账报告。
"""
from __future__ import annotations

import hashlib
import math
import os
import shutil
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Sequence

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from app.backtest.adjust import AdjustChain, INVARIANT_TOLERANCE
from app.storage.parquet_store import ROW_GROUP_SIZE

# 重算前/后「close×bf 日收益与 pctChg 偏差」的判定阈值（百分点）
DEVIATION_THRESHOLD_PP = 0.5
# 异常跳变样本最多保留条数
TOP_ANOMALIES = 20

_REQUIRED_COLUMNS = (
    "date",
    "code",
    "close",
    "preclose",
    "tradestatus",
    "pctChg",
    "back_factor",
)


class RealignError(RuntimeError):
    """对齐重算失败（文件缺失、备份校验失败、写后校验失败等），消息可直接展示。"""


@dataclass(frozen=True)
class AnomalySample:
    """一条重算前 `close×原始因子` 日收益显著偏离 `pctChg` 的异常跳变样本。"""

    date: str
    code: str
    close: float | None
    preclose: float | None
    old_factor: float | None
    new_factor: float | None
    old_return_pct: float | None
    new_return_pct: float | None
    pct_chg: float | None
    deviation_pp_before: float
    deviation_pp_after: float | None


@dataclass(frozen=True)
class YearRealignReport:
    """单个年份文件的对账结果。`factor_ratio_*` 为「旧因子 ÷ 新因子」的极值。"""

    year: int
    file: str
    rows: int
    start_date: str | None
    end_date: str | None
    factor_ratio_min: float | None
    factor_ratio_max: float | None
    deviation_before: int
    deviation_after: int
    anomalous_rows: int


@dataclass(frozen=True)
class RealignReport:
    """一次重算的对账报告；dry-run 时 `applied=False`、`backup_dir=None`。"""

    parquet_dir: str
    years: list[int]
    apply: bool
    applied: bool
    backup_dir: str | None
    total_rows: int
    deviation_before: int
    deviation_after: int
    anomalous_rows: int
    year_reports: list[YearRealignReport]
    top_anomalies: list[AnomalySample]
    post_check_rows: int = 0
    alias_refresh_error: str | None = None

    def to_dict(self) -> dict:
        """转成可 JSON 序列化的普通字典（供验收报告/日志留档）。"""
        return asdict(self)


@dataclass
class _CodeState:
    """跨年份文件携带的单标的链状态与偏差对账所需的上一行乘积。"""

    chain: AdjustChain
    old_product: float = math.nan
    new_product: float = math.nan


@dataclass
class _YearPlan:
    year: int
    path: Path
    rows: int
    new_factors: np.ndarray
    expected_adj: np.ndarray
    report: YearRealignReport


def parse_years(spec: str | None) -> list[int] | None:
    """解析年份参数：`None` 表示全部年份；支持 `2021`、`2015-2020`、`2015,2017-2018`。"""
    if spec is None:
        return None
    text = str(spec).strip()
    if not text:
        raise ValueError("年份参数为空；需要全部年份请省略 --years")
    years: set[int] = set()
    for part in text.split(","):
        token = part.strip()
        if not token:
            raise ValueError(f"年份参数格式不正确：{spec!r}")
        if "-" in token:
            left, _, right = token.partition("-")
            left, right = left.strip(), right.strip()
            if not left.isdigit() or not right.isdigit():
                raise ValueError(f"年份参数格式不正确：{spec!r}")
            start, end = int(left), int(right)
            if start > end:
                raise ValueError(f"年份范围起点大于终点：{token!r}")
            years.update(range(start, end + 1))
        else:
            if not token.isdigit():
                raise ValueError(f"年份参数格式不正确：{spec!r}")
            years.add(int(token))
    return sorted(years)


def realign_back_factors(
    parquet_dir: Path | str,
    *,
    years: Sequence[int] | None = None,
    backup_dir: Path | str | None = None,
    apply: bool = False,
    after_apply: Callable[[], object] | None = None,
) -> RealignReport:
    """按 `preclose` 收益链对齐重算年度 Parquet 的 `back_factor`。

    - `parquet_dir`：年度 Parquet 目录（`<年份>.parquet`）；
    - `years`：目标年份列表，缺省处理目录下全部年度文件；跨年链按所选范围连续计算；
    - `backup_dir`：备份根目录，缺省为 `<parquet_dir 的父目录>/<目录名>_backup`；
      实际备份落在其下的 `back_factor_realign_<时间戳>` 子目录；
    - `apply`：默认 False（dry-run，只出对账报告）；True 才备份、写盘并做写后校验；
    - `after_apply`：写盘成功后调用的无参回调（预留刷新代码映射）；回调异常记入
      `alias_refresh_error`，不影响已完成的写盘结果。
    """
    root = Path(parquet_dir)
    targets = _resolve_targets(root, years)
    plans, candidates = _build_plans(targets)
    candidates.sort(key=lambda item: (-item.deviation_pp_before, item.date, item.code))
    top_anomalies = candidates[:TOP_ANOMALIES]

    year_reports = [plan.report for plan in plans]
    report_args = {
        "parquet_dir": str(root),
        "years": [year for year, _ in targets],
        "apply": bool(apply),
        "total_rows": sum(item.rows for item in year_reports),
        "deviation_before": sum(item.deviation_before for item in year_reports),
        "deviation_after": sum(item.deviation_after for item in year_reports),
        "anomalous_rows": sum(item.anomalous_rows for item in year_reports),
        "year_reports": year_reports,
        "top_anomalies": top_anomalies,
    }
    if not apply:
        return RealignReport(**report_args, applied=False, backup_dir=None)

    backup_path = _backup_files(targets, root, backup_dir)
    try:
        for plan in plans:
            _write_year(plan)
        verified = _verify_written(plans)
    except RealignError as exc:
        raise RealignError(f"{exc}；备份位于：{backup_path}") from exc

    alias_error: str | None = None
    if after_apply is not None:
        try:
            after_apply()
        except Exception as exc:  # noqa: BLE001 - 回调失败只记入报告，写盘已完成
            alias_error = f"{type(exc).__name__}: {exc}"

    return RealignReport(
        **report_args,
        applied=True,
        backup_dir=str(backup_path),
        post_check_rows=verified,
        alias_refresh_error=alias_error,
    )


def format_report(report: RealignReport) -> str:
    """把对账报告排成适合命令行阅读的纯文本。"""
    mode = "apply（已写入）" if report.applied else "dry-run（未写入任何文件）"
    lines = [
        f"重算模式：{mode}",
        f"行情目录：{report.parquet_dir}",
        f"目标年份：{_year_span(report.years)}（共 {len(report.years)} 年，{report.total_rows} 行）",
        (
            f"close×bf 日收益与 pctChg 偏差 > {DEVIATION_THRESHOLD_PP:g}pp 的行数："
            f"改前 {report.deviation_before} → 改后 {report.deviation_after}"
        ),
        f"空收盘价异常行（沿用前值因子）：{report.anomalous_rows}",
        "",
        "分年份对账（旧/新因子比值 = 改前因子 ÷ 改后因子）：",
        f"{'年份':<6}{'行数':>9}  {'日期范围':<25}{'旧/新因子比值':<27}{'偏差行数 改前→改后':<22}{'异常行':>6}",
    ]
    for item in report.year_reports:
        span = f"{item.start_date or '-'} ~ {item.end_date or '-'}"
        ratio = f"{_fmt(item.factor_ratio_min, '.4f')} ~ {_fmt(item.factor_ratio_max, '.4f')}"
        deviation = f"{item.deviation_before} → {item.deviation_after}"
        lines.append(
            f"{item.year:<6}{item.rows:>9}  {span:<25}{ratio:<27}{deviation:<22}{item.anomalous_rows:>6}"
        )

    lines.extend(["", f"异常跳变 Top {TOP_ANOMALIES}（改前偏差最大的 {len(report.top_anomalies)} 条）："])
    if not report.top_anomalies:
        lines.append("  （无）")
    else:
        lines.append(
            f"  {'日期':<12}{'代码':<12}{'收盘':>10}{'昨收':>10}{'旧因子':>12}{'新因子':>12}"
            f"{'改前收益%':>12}{'改后收益%':>12}{'pctChg':>10}{'偏差pp':>12}"
        )
        for sample in report.top_anomalies:
            lines.append(
                f"  {sample.date:<12}{sample.code:<12}{_fmt(sample.close, '.4f'):>10}"
                f"{_fmt(sample.preclose, '.4f'):>10}{_fmt_factor(sample.old_factor):>12}"
                f"{_fmt_factor(sample.new_factor):>12}{_fmt(sample.old_return_pct, '.2f'):>12}"
                f"{_fmt(sample.new_return_pct, '.2f'):>12}{_fmt(sample.pct_chg, '.4f'):>10}"
                f"{_fmt(sample.deviation_pp_before, '.2f'):>12}"
            )

    lines.append("")
    if report.applied:
        lines.append(f"备份目录：{report.backup_dir}")
        lines.append(
            f"写后校验：通过（{report.post_check_rows} 个有效价格行满足 close×back_factor == adjClose，"
            f"相对误差 < {INVARIANT_TOLERANCE:g}）"
        )
    else:
        lines.append("本次为 dry-run：未创建备份、未写入任何文件；确认对账结果后加 --apply 才会备份并原子替换。")
    if report.alias_refresh_error:
        lines.append(f"代码映射刷新失败：{report.alias_refresh_error}")
    return "\n".join(lines)


def _resolve_targets(root: Path, years: Sequence[int] | None) -> list[tuple[int, Path]]:
    if not root.is_dir():
        raise RealignError(f"行情目录不存在：{root}")
    if years is None:
        targets = [
            (int(path.stem), path)
            for path in root.glob("*.parquet")
            if path.is_file() and path.stem.isdigit()
        ]
        if not targets:
            raise RealignError(f"行情目录下没有年度 Parquet 文件：{root}")
        targets.sort(key=lambda item: item[0])
        return targets

    wanted = sorted({int(year) for year in years})
    if not wanted:
        raise RealignError("目标年份列表为空")
    missing = [year for year in wanted if not (root / f"{year}.parquet").is_file()]
    if missing:
        names = ", ".join(f"{year}.parquet" for year in missing)
        raise RealignError(f"缺少目标年份文件：{names}")
    return [(year, root / f"{year}.parquet") for year in wanted]


def _build_plans(
    targets: list[tuple[int, Path]],
) -> tuple[list[_YearPlan], list[AnomalySample]]:
    states: dict[str, _CodeState] = {}
    candidates: list[AnomalySample] = []
    plans: list[_YearPlan] = []
    for year, path in targets:
        table = _read_table(path)
        plan, year_candidates = _process_year(year, path, table, states)
        plans.append(plan)
        candidates.extend(year_candidates)
    return plans, candidates


def _process_year(
    year: int,
    path: Path,
    table: pa.Table,
    states: dict[str, _CodeState],
) -> tuple[_YearPlan, list[AnomalySample]]:
    missing = [column for column in _REQUIRED_COLUMNS if column not in table.column_names]
    if missing:
        raise RealignError(f"{path.name} 缺少必需列：{', '.join(missing)}")

    rows = table.num_rows
    dates = _string_column(table, "date")
    codes = _string_column(table, "code")
    close = _numeric_column(table, "close")
    preclose = _numeric_column(table, "preclose")
    tradestatus = _numeric_column(table, "tradestatus")
    pct_chg = _numeric_column(table, "pctChg")
    old_factor = _numeric_column(table, "back_factor")

    start_date = str(min(dates)) if rows else None
    end_date = str(max(dates)) if rows else None
    new_factors = np.full(rows, np.nan, dtype=float)
    expected_adj = np.full(rows, np.nan, dtype=float)
    anomalies = 0
    deviation_before = 0
    deviation_after = 0
    ratio_min = math.inf
    ratio_max = -math.inf
    candidates: list[AnomalySample] = []

    if rows:
        order = np.lexsort((dates, codes))
        codes_sorted = codes[order]
        dates_sorted = dates[order]
        close_sorted = close[order]
        preclose_sorted = preclose[order]
        status_sorted = tradestatus[order]
        pct_sorted = pct_chg[order]
        old_bf_sorted = old_factor[order]

        changes = np.flatnonzero(codes_sorted[1:] != codes_sorted[:-1]) + 1
        starts = np.r_[0, changes]
        ends = np.r_[changes, rows]
        for start, end in zip(starts, ends):
            code = str(codes_sorted[start])
            sl = slice(int(start), int(end))
            c_arr = close_sorted[sl]
            pre_arr = preclose_sorted[sl]
            status_arr = status_sorted[sl]
            pct_arr = pct_sorted[sl]
            old_bf_arr = old_bf_sorted[sl]
            date_arr = dates_sorted[sl]

            state = states.get(code)
            if state is None:
                state = _CodeState(chain=AdjustChain(float(old_bf_arr[0])))
                states[code] = state
            adj, factor, anomaly_count = state.chain.advance(c_arr, pre_arr, status_arr, old_bf_arr)
            anomalies += anomaly_count

            positions = order[sl]
            expected_adj[positions] = adj
            new_factors[positions] = factor

            ratio_ok = (
                np.isfinite(old_bf_arr)
                & (old_bf_arr > 0)
                & np.isfinite(factor)
                & (factor > 0)
            )
            if ratio_ok.any():
                ratios = old_bf_arr[ratio_ok] / factor[ratio_ok]
                ratio_min = min(ratio_min, float(ratios.min()))
                ratio_max = max(ratio_max, float(ratios.max()))

            old_product = c_arr * old_bf_arr
            new_product = c_arr * factor
            old_product = np.where(np.isfinite(old_product) & (old_product > 0), old_product, np.nan)
            new_product = np.where(np.isfinite(new_product) & (new_product > 0), new_product, np.nan)
            prev_old = np.empty_like(old_product)
            prev_new = np.empty_like(new_product)
            prev_old[0] = state.old_product
            prev_old[1:] = old_product[:-1]
            prev_new[0] = state.new_product
            prev_new[1:] = new_product[:-1]

            old_return = (old_product / prev_old - 1.0) * 100.0
            new_return = (new_product / prev_new - 1.0) * 100.0
            pct_ok = np.isfinite(pct_arr)
            old_ok = np.isfinite(old_return) & pct_ok
            new_ok = np.isfinite(new_return) & pct_ok
            dev_before = np.full(int(end) - int(start), np.nan, dtype=float)
            dev_after = np.full(int(end) - int(start), np.nan, dtype=float)
            dev_before[old_ok] = np.abs(old_return[old_ok] - pct_arr[old_ok])
            dev_after[new_ok] = np.abs(new_return[new_ok] - pct_arr[new_ok])
            before_mask = old_ok & (dev_before > DEVIATION_THRESHOLD_PP)
            after_mask = new_ok & (dev_after > DEVIATION_THRESHOLD_PP)
            deviation_before += int(before_mask.sum())
            deviation_after += int(after_mask.sum())

            for index in np.flatnonzero(before_mask):
                candidates.append(
                    AnomalySample(
                        date=str(date_arr[index]),
                        code=code,
                        close=_opt_float(c_arr[index]),
                        preclose=_opt_float(pre_arr[index]),
                        old_factor=_opt_float(old_bf_arr[index]),
                        new_factor=_opt_float(factor[index]),
                        old_return_pct=_round(_opt_float(old_return[index])),
                        new_return_pct=_round(_opt_float(new_return[index])),
                        pct_chg=_opt_float(pct_arr[index]),
                        deviation_pp_before=_round(float(dev_before[index])) or 0.0,
                        deviation_pp_after=_round(_opt_float(dev_after[index])),
                    )
                )
            state.old_product = float(old_product[-1])
            state.new_product = float(new_product[-1])

    report = YearRealignReport(
        year=year,
        file=str(path),
        rows=rows,
        start_date=start_date,
        end_date=end_date,
        factor_ratio_min=None if not math.isfinite(ratio_min) else ratio_min,
        factor_ratio_max=None if not math.isfinite(ratio_max) else ratio_max,
        deviation_before=deviation_before,
        deviation_after=deviation_after,
        anomalous_rows=anomalies,
    )
    plan = _YearPlan(
        year=year,
        path=path,
        rows=rows,
        new_factors=new_factors,
        expected_adj=expected_adj,
        report=report,
    )
    return plan, candidates


def _backup_files(
    targets: list[tuple[int, Path]],
    parquet_dir: Path,
    backup_dir: Path | str | None,
) -> Path:
    """把所有目标年度文件整年复制到时间戳备份子目录，并逐文件核对 SHA-256。"""
    root = Path(backup_dir) if backup_dir is not None else parquet_dir.parent / f"{parquet_dir.name}_backup"
    root.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    candidate = root / f"back_factor_realign_{stamp}"
    suffix = 1
    while candidate.exists():
        suffix += 1
        candidate = root / f"back_factor_realign_{stamp}-{suffix}"
    candidate.mkdir(parents=False, exist_ok=False)

    for _year, path in targets:
        original_hash = _sha256(path)
        destination = candidate / path.name
        try:
            shutil.copy2(path, destination)
        except OSError as exc:
            raise RealignError(
                f"复制备份失败：{path.name}（{exc}）；未写入任何原文件；备份目录：{candidate}"
            ) from exc
        backup_hash = _sha256(destination)
        if backup_hash != original_hash:
            raise RealignError(
                f"备份校验失败：{path.name} 的 SHA-256 与原件不一致，已中止且未写入任何原文件；"
                f"备份目录：{candidate}"
            )
    return candidate


def _write_year(plan: _YearPlan) -> None:
    path = plan.path
    table = _read_table(path)
    if table.num_rows != plan.rows:
        raise RealignError(
            f"写入前复核失败：{path.name} 行数由 {plan.rows} 变为 {table.num_rows}"
        )
    index = table.schema.get_field_index("back_factor")
    if index < 0:
        raise RealignError(f"写入前复核失败：{path.name} 缺少 back_factor 列")
    field = table.schema.field(index)
    if field.type != pa.float64():
        raise RealignError(f"写入失败：{path.name} 的 back_factor 列类型不是 float64（{field.type}）")
    column = pa.array(plan.new_factors, type=pa.float64())
    updated = table.set_column(index, field, column)
    tmp_path = path.with_name(f".{path.name}.realign.tmp")
    try:
        pq.write_table(updated, tmp_path, compression="zstd", row_group_size=ROW_GROUP_SIZE)
        os.replace(tmp_path, path)
    except OSError as exc:
        raise RealignError(f"写入 {path.name} 失败：{exc}") from exc
    finally:
        tmp_path.unlink(missing_ok=True)


def _verify_written(plans: list[_YearPlan]) -> int:
    """写后重读每个目标年份，核对行数、因子列与 `close × back_factor == adjClose`。"""
    verified = 0
    for plan in plans:
        table = _read_table(plan.path)
        if table.num_rows != plan.rows:
            raise RealignError(
                f"写后校验失败：{plan.path.name} 行数 {table.num_rows} != {plan.rows}"
            )
        stored_factor = _numeric_column(table, "back_factor")
        if not np.array_equal(stored_factor, plan.new_factors, equal_nan=True):
            raise RealignError(f"写后校验失败：{plan.path.name} 的 back_factor 与计算结果不一致")
        close = _numeric_column(table, "close")
        valid = np.isfinite(close) & (close > 0) & np.isfinite(plan.expected_adj)
        if valid.any():
            if not np.isfinite(stored_factor[valid]).all():
                raise RealignError(
                    f"写后校验失败：{plan.path.name} 存在非有限 back_factor（NaN/Inf）"
                )
            # 恒等式按「相对误差」判定：早年异常比值累计出 1e30 以上复权价时，
            # 一个 float64 ulp 已远大于 1e-9 的绝对容差，绝对判定会把正确结果误判为失败
            scale = np.maximum(1.0, np.abs(plan.expected_adj[valid]))
            relative = np.abs(close[valid] * stored_factor[valid] - plan.expected_adj[valid]) / scale
            if float(relative.max()) > INVARIANT_TOLERANCE:
                bad = int((relative > INVARIANT_TOLERANCE).sum())
                raise RealignError(
                    f"写后校验失败：{plan.path.name} 有 {bad} 行 close×back_factor 与 adjClose "
                    f"误差超过相对容差 {INVARIANT_TOLERANCE:g}（最大相对误差 {float(relative.max()):.3e}）"
                )
        verified += int(valid.sum())
    return verified


def _read_table(path: Path) -> pa.Table:
    try:
        return pq.read_table(path)
    except (OSError, pa.ArrowInvalid) as exc:
        raise RealignError(f"读取 Parquet 失败：{path}（{exc}）") from exc


def _numeric_column(table: pa.Table, name: str) -> np.ndarray:
    values = pd.Series(table.column(name).to_pandas())
    return pd.to_numeric(values, errors="coerce").to_numpy(dtype=float)


def _string_column(table: pa.Table, name: str) -> np.ndarray:
    values = table.column(name).to_pandas().fillna("").astype(str)
    return values.to_numpy(dtype=str)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _opt_float(value: float | None) -> float | None:
    if value is None:
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _round(value: float | None) -> float | None:
    return None if value is None else round(float(value), 4)


def _fmt(value: float | None, spec: str) -> str:
    return "-" if value is None else format(float(value), spec)


def _fmt_factor(value: float | None) -> str:
    """因子值列：常规值保留 4 位小数，早年异常累计出的超大因子用科学计数法（避免打印几十位数字）。"""
    if value is None:
        return "-"
    number = float(value)
    return f"{number:.4e}" if abs(number) >= 1e6 else f"{number:.4f}"


def _year_span(years: list[int]) -> str:
    if not years:
        return "-"
    if len(years) == 1:
        return str(years[0])
    if years == list(range(years[0], years[-1] + 1)):
        return f"{years[0]}-{years[-1]}"
    return ", ".join(str(year) for year in years)
