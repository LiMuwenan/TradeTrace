# -*- coding: utf-8 -*-
"""年份分区 Parquet 的读写。写入只由 `Ingestor` 调用，禁止在别处另开写路径。

- 文件名 `<年份>.parquet`，一个文件内含当年全市场标的；
- 文件内按 (标的, 日期) 排序，便于列裁剪与 row-group 统计；
- 写临时文件再 `os.replace`，进程中断不会留下半个年份文件；
- 查询用 DuckDB 直读，不引入独立数据库服务。
"""
from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import duckdb
import pandas as pd
import pyarrow.parquet as pq
from pyarrow import Table

from app.storage.schema import STORE_COLUMNS, STORE_SCHEMA, normalize_code

ROW_GROUP_SIZE = 122_880


@dataclass(frozen=True)
class MergeResult:
    """一次写入的结果：写入行数与其中覆盖掉的已有行数。"""

    rows: int
    replaced: int


class MarketDataError(RuntimeError):
    """行情数据读取失败（目录不可读、Parquet 损坏等）；接口层据此返回 503。"""


class ParquetStore:
    def __init__(self, root: Path | str) -> None:
        self.root = Path(root)

    def year_path(self, year: int) -> Path:
        return self.root / f"{year}.parquet"

    def year_files(self) -> list[Path]:
        if not self.root.is_dir():
            return []
        return sorted(self.root.glob("*.parquet"))

    def has_date(self, trade_date: str) -> bool:
        """该交易日是否已有数据入库。

        只读当年文件：日 K 不会跨年归档，查 2026-11-26 时去扫 2025 的文件没有意义。
        """
        path = self.year_path(int(trade_date[:4]))
        if not path.is_file():
            return False
        sql = f"SELECT 1 FROM read_parquet(?) WHERE date = ? LIMIT 1"
        return not self._query(sql, [str(path), trade_date]).empty

    def latest_date(self) -> str | None:
        """库内最新交易日；没有任何行情文件时返回 None。"""
        try:
            files = self.year_files()
        except OSError as exc:
            raise MarketDataError("行情数据读取失败") from exc
        if not files:
            return None
        try:
            frame = self._query(f"SELECT max(date) AS latest FROM {self._read_sql()}")
        except (duckdb.Error, OSError) as exc:
            raise MarketDataError("行情数据读取失败") from exc
        if frame.empty:
            return None
        latest = frame.iloc[0]["latest"]
        return None if pd.isna(latest) else str(latest)

    def window_frame(self, end_date: str, lookback: int) -> pd.DataFrame:
        """取截至 `end_date` 的最近 `lookback` 个交易日、全市场标的的窗口数据。

        返回列包含原始 OHLCV/估值字段、`back_factor` 与派生的后复权价
        `adjClose/adjHigh/adjLow`。SQL 只留在 storage 层；调用方拿 DataFrame，
        不关心分区与列名。
        """
        if lookback < 1:
            raise ValueError("lookback 必须 >= 1")
        try:
            files = self.year_files()
        except OSError as exc:
            raise MarketDataError("行情数据读取失败") from exc
        if not files:
            return pd.DataFrame()

        sql = f"""
            WITH bounds AS (
                SELECT min(date) AS start_date
                FROM (
                    SELECT DISTINCT date
                    FROM {self._read_sql()}
                    WHERE date <= ?
                    ORDER BY date DESC
                    LIMIT ?
                )
            )
            SELECT b.code, b.date, b.open, b.high, b.low, b.close, b.volume, b.amount,
                   b.turn, b.pctChg, b.isST, b.tradestatus, b.peTTM, b.pbMRQ, b.pcfNcfTTM,
                   b.back_factor,
                   b.close * b.back_factor AS adjClose,
                   b.high * b.back_factor AS adjHigh,
                   b.low * b.back_factor AS adjLow
            FROM {self._read_sql()} b, bounds
            WHERE b.date >= bounds.start_date AND b.date <= ?
            ORDER BY b.code, b.date
        """
        try:
            return self._query(sql, [end_date, lookback, end_date])
        except (duckdb.Error, OSError) as exc:
            raise MarketDataError("行情数据读取失败") from exc

    def range_frame(
        self,
        start_date: str,
        end_date: str,
        columns: Sequence[str] | None = None,
    ) -> pd.DataFrame:
        """按显式日期区间 `[start_date, end_date]`（含边界）批量读取行情。

        `columns` 为所需列名（缺省全部 `STORE_COLUMNS`），只返回请求列；
        代码统一归一为 `sh.600000` / `sz.000001`，结果按 `(code, date)` 升序。
        DuckDB SQL 只留在存储层，下游拿到的就是排好序的 DataFrame。
        """
        requested = _requested_columns(columns)
        start = _iso_date(start_date, "startDate")
        end = _iso_date(end_date, "endDate")
        if start > end:
            raise ValueError(f"startDate 不能晚于 endDate：{start_date} > {end_date}")

        files = self._files_between(start, end)
        if not files:
            return pd.DataFrame(columns=requested)

        fetch = list(dict.fromkeys(["code", "date", *requested]))
        sql = f"""
            SELECT {', '.join(fetch)}
            FROM {_parquet_files_sql(files)}
            WHERE date >= ? AND date <= ?
        """
        try:
            frame = self._query(sql, [start, end])
        except (duckdb.Error, OSError) as exc:
            raise MarketDataError("行情数据读取失败") from exc

        frame["code"] = _normalize_series(frame["code"])
        frame = frame.sort_values(["code", "date"], kind="mergesort").reset_index(drop=True)
        return frame[requested]

    def merged_range_frame(
        self,
        start_date: str,
        end_date: str,
        columns: Sequence[str] | None = None,
        aliases: Mapping[str, str] | None = None,
    ) -> pd.DataFrame:
        """按换码映射合并后的区间行情读取。

        先把命中 `aliases`（别名 → 主代码）的代码替换为主代码，再按
        `(主代码, date)` 去重：同一天主代码行与别名行并存时优先保留原代码等于
        主代码的行；只有别名行时保留别名行数值、输出代码仍为主代码。
        输出始终包含 `code` 与 `date` 两列（其余按 `columns` 请求），对
        `(code, date)` 唯一，按 `(code, date)` 升序。
        """
        requested = _requested_columns(columns)
        out_columns = ["code", "date", *[c for c in requested if c not in ("code", "date")]]
        lookup: dict[str, str] = {}
        for alias, master in (aliases or {}).items():
            alias_code, master_code = normalize_code(alias), normalize_code(master)
            if alias_code != master_code:
                lookup[alias_code] = master_code

        raw = self.range_frame(start_date, end_date, out_columns)
        if raw.empty or not lookup:
            return raw.reset_index(drop=True)

        frame = raw.copy()
        original = raw["code"].copy()
        frame["code"] = original.map(lambda code: lookup.get(code, code))
        # 原代码不等于合并后代码的行是「别名行」，排序时排到主代码行之后
        frame["__alias_only"] = original.to_numpy() != frame["code"].to_numpy()
        frame = frame.sort_values(
            ["code", "date", "__alias_only"], ascending=[True, True, True], kind="mergesort"
        )
        frame = frame.drop_duplicates(subset=["code", "date"], keep="first")
        frame = frame.sort_values(["code", "date"], kind="mergesort").reset_index(drop=True)
        return frame[out_columns]

    def identical_history_pairs(self, *, min_overlap: int = 250) -> list[tuple[str, str]]:
        """自动识别换码平行代码对，按代码升序返回 `(code_a, code_b)`。

        判定口径：两代码重叠交易日数 ≥ `min_overlap`，且所有重叠日上 `volume`
        非空、> 0，`close` 与 `volume` 完全相等。先按 `(date, close, volume)`
        分组筛出候选对再做配对统计，避免对全市场两两自连接。
        """
        if min_overlap < 1:
            raise ValueError("min_overlap 必须 >= 1")
        try:
            files = self.year_files()
        except OSError as exc:
            raise MarketDataError("行情数据读取失败") from exc
        if not files:
            return []

        sql = f"""
            WITH base AS (
                SELECT code, date, close, volume
                FROM {self._read_sql()}
            ),
            valid AS (
                SELECT code, date, close, volume
                FROM base
                WHERE close IS NOT NULL AND isfinite(close)
                  AND volume IS NOT NULL AND isfinite(volume) AND volume > 0
            ),
            dup_keys AS (
                SELECT date, close, volume
                FROM valid
                GROUP BY date, close, volume
                HAVING count(*) > 1
            ),
            candidates AS (
                SELECT v.code, v.date, v.close, v.volume
                FROM valid v
                JOIN dup_keys k
                  ON v.date = k.date AND v.close = k.close AND v.volume = k.volume
            ),
            same_days AS (
                SELECT a.code AS code_a, b.code AS code_b, count(*) AS same_days
                FROM candidates a
                JOIN candidates b
                  ON a.date = b.date AND a.close = b.close AND a.volume = b.volume
                 AND a.code < b.code
                GROUP BY a.code, b.code
            ),
            overlap AS (
                SELECT s.code_a, s.code_b, count(*) AS overlap_days
                FROM same_days s
                JOIN base a ON a.code = s.code_a
                JOIN base b ON b.code = s.code_b AND b.date = a.date
                GROUP BY s.code_a, s.code_b
            )
            SELECT s.code_a, s.code_b
            FROM same_days s
            JOIN overlap o ON o.code_a = s.code_a AND o.code_b = s.code_b
            WHERE s.same_days >= ? AND s.same_days = o.overlap_days
            ORDER BY s.code_a, s.code_b
        """
        try:
            frame = self._query(sql, [int(min_overlap)])
        except (duckdb.Error, OSError) as exc:
            raise MarketDataError("行情数据读取失败") from exc
        pairs = set()
        for row in frame.itertuples(index=False):
            first, second = sorted((normalize_code(row.code_a), normalize_code(row.code_b)))
            pairs.add((first, second))
        return sorted(pairs)

    def latest_dates(self) -> dict[str, str]:
        """每个标的在库内最晚的交易日（`code → YYYY-MM-DD`）；空库返回空字典。"""
        try:
            files = self.year_files()
        except OSError as exc:
            raise MarketDataError("行情数据读取失败") from exc
        if not files:
            return {}
        sql = f"SELECT code, max(date) AS latest FROM {self._read_sql()} GROUP BY code"
        try:
            frame = self._query(sql)
        except (duckdb.Error, OSError) as exc:
            raise MarketDataError("行情数据读取失败") from exc
        return {
            normalize_code(row.code): str(row.latest)
            for row in frame.itertuples(index=False)
            if row.latest is not None
        }

    def merge(self, rows: pd.DataFrame) -> MergeResult:
        """把新行并入对应年份文件，按 (标的, 日期) 覆盖旧行。"""
        if rows.empty:
            return MergeResult(rows=0, replaced=0)

        self.root.mkdir(parents=True, exist_ok=True)
        years = rows["date"].str.slice(0, 4)
        replaced = 0
        for year, part in rows.groupby(years, sort=True):
            replaced += self._merge_year(int(year), part)
        return MergeResult(rows=len(rows), replaced=replaced)

    def _merge_year(self, year: int, new_rows: pd.DataFrame) -> int:
        """并入一个年份文件，返回被覆盖的已有行数。"""
        path = self.year_path(year)
        incoming = new_rows[STORE_COLUMNS].reset_index(drop=True)

        if path.is_file():
            old = pd.read_parquet(path)
            existing_rows = len(old)
            merged = pd.concat([old[STORE_COLUMNS], incoming], ignore_index=True)
        else:
            existing_rows = 0
            merged = incoming

        # 新行在后，keep="last" 即“同一标的同一天以后写入的为准”
        merged = merged.drop_duplicates(subset=["code", "date"], keep="last")
        merged = merged.sort_values(["code", "date"], kind="mergesort").reset_index(drop=True)

        table = Table.from_pandas(merged, preserve_index=False).cast(STORE_SCHEMA)
        tmp_path = path.with_name(f".{path.name}.tmp")
        try:
            pq.write_table(table, tmp_path, compression="zstd", row_group_size=ROW_GROUP_SIZE)
            os.replace(tmp_path, path)
        finally:
            tmp_path.unlink(missing_ok=True)

        return existing_rows + len(incoming) - len(merged)

    def last_bars(self, before: str) -> dict[str, dict]:
        """取每个标的在 `before` 之前（不含）的最后一行，用于因子前向填充。"""
        files = self.year_files()
        if not files:
            return {}

        sql = f"""
            SELECT code, date, close, back_factor
            FROM (
                SELECT code, date, close, back_factor,
                       row_number() OVER (PARTITION BY code ORDER BY date DESC) AS rn
                FROM {self._read_sql()}
                WHERE date < ?
            )
            WHERE rn = 1
        """
        frame = self._query(sql, [before])
        return {
            row.code: {"date": row.date, "close": _none_if_nan(row.close), "factor": row.back_factor}
            for row in frame.itertuples(index=False)
        }

    def latest_bars(self, codes: list[str]) -> dict[str, dict]:
        """取每个标的的最新一行，用于自选列表的行情摘要。"""
        wanted = list(dict.fromkeys(codes))
        files = self.year_files()
        if not wanted or not files:
            return {}

        placeholders = ", ".join("?" for _ in wanted)
        sql = f"""
            SELECT code, date, close, pctChg, tradestatus
            FROM (
                SELECT code, date, close, pctChg, tradestatus,
                       row_number() OVER (PARTITION BY code ORDER BY date DESC) AS rn
                FROM {self._read_sql()}
                WHERE code IN ({placeholders})
            )
            WHERE rn = 1
        """
        frame = self._query(sql, wanted)
        return {
            row.code: {
                "date": row.date,
                "close": _none_if_nan(row.close),
                "pctChg": _none_if_nan(row.pctChg),
                "suspended": int(row.tradestatus) == 0,
            }
            for row in frame.itertuples(index=False)
        }

    def codes(self) -> list[str]:
        """已入库的全部标的代码，按代码升序。"""
        files = self.year_files()
        if not files:
            return []
        frame = self._query(f"SELECT DISTINCT code FROM {self._read_sql()} ORDER BY code")
        return frame["code"].tolist()

    def series(self, code: str, start: str | None = None, end: str | None = None) -> list[dict]:
        """按标的读取逐日序列，附带后复权价。"""
        files = self.year_files()
        if not files:
            return []

        conditions = ["code = ?"]
        params: list[object] = [code]
        if start:
            conditions.append("date >= ?")
            params.append(start)
        if end:
            conditions.append("date <= ?")
            params.append(end)

        sql = f"""
            SELECT {', '.join(STORE_COLUMNS)}
            FROM {self._read_sql()}
            WHERE {' AND '.join(conditions)}
            ORDER BY date
        """
        frame = self._query(sql, params)
        return [_series_row(row) for row in frame.itertuples(index=False)]

    def stats(self) -> dict:
        """总行数、日期范围、各年份行数。空库返回 0 与 null。"""
        files = self.year_files()
        if not files:
            return {"totalRows": 0, "dateRange": {"start": None, "end": None}, "years": []}

        sql = f"""
            SELECT substr(date, 1, 4) AS year, count(*) AS row_count,
                   min(date) AS start_date, max(date) AS end_date
            FROM {self._read_sql()}
            GROUP BY 1
            ORDER BY 1
        """
        frame = self._query(sql)
        years = [
            {
                "year": int(row.year),
                "rows": int(row.row_count),
                "startDate": row.start_date,
                "endDate": row.end_date,
            }
            for row in frame.itertuples(index=False)
        ]
        return {
            "totalRows": sum(item["rows"] for item in years),
            "dateRange": {"start": years[0]["startDate"], "end": years[-1]["endDate"]},
            "years": years,
        }

    def stored_dates(self) -> set[str]:
        files = self.year_files()
        if not files:
            return set()
        frame = self._query(f"SELECT DISTINCT date FROM {self._read_sql()} ORDER BY date")
        return set(frame["date"].tolist())

    def bar_counts(self, end_date: str) -> dict[str, int]:
        """截至 `end_date`（含）每只标的的有效 K 线根数（`tradestatus = 1` 的行）。

        行业聚合用它判「库内 K 线 ≥ 60 根」。刻意不按窗口内的行数近似：窗口行数等于
        「最近 N 个交易日一天没停牌」，会把历史上停过一天的票挡在外面。
        """
        try:
            files = self.year_files()
        except OSError as exc:
            raise MarketDataError("行情数据读取失败") from exc
        if not files:
            return {}
        sql = f"""
            SELECT code, count(*) AS bars
            FROM {self._read_sql()}
            WHERE date <= ? AND tradestatus = 1
            GROUP BY code
        """
        try:
            frame = self._query(sql, [end_date])
        except (duckdb.Error, OSError) as exc:
            raise MarketDataError("行情数据读取失败") from exc
        return {str(row.code): int(row.bars) for row in frame.itertuples(index=False)}

    def _files_between(self, start_date: str, end_date: str) -> list[Path]:
        """日期区间可能命中的年份文件（只列已存在的，逐年过滤避免多读无关年份）。"""
        try:
            files = self.year_files()
        except OSError as exc:
            raise MarketDataError("行情数据读取失败") from exc
        start_year, end_year = int(start_date[:4]), int(end_date[:4])
        selected = []
        for path in files:
            try:
                year = int(path.stem)
            except ValueError:
                continue
            if start_year <= year <= end_year:
                selected.append(path)
        return selected

    def _read_sql(self) -> str:
        glob = str(self.root / "*.parquet").replace("\\", "/").replace("'", "''")
        return f"read_parquet('{glob}', union_by_name = true)"

    @staticmethod
    def _query(sql: str, params: list[object] | None = None) -> pd.DataFrame:
        connection = duckdb.connect()
        try:
            return connection.execute(sql, params or []).fetchdf()
        finally:
            connection.close()


def _requested_columns(columns: Sequence[str] | None) -> list[str]:
    """校验并去重请求列；未知列给出可直接定位的报错。"""
    if columns is None:
        return list(STORE_COLUMNS)
    requested = [columns] if isinstance(columns, str) else list(columns)
    if not requested:
        raise ValueError("columns 不能为空")
    unknown = [name for name in requested if name not in STORE_COLUMNS]
    if unknown:
        raise ValueError(
            f"未知的行情列：{', '.join(unknown)}；可用列：{', '.join(STORE_COLUMNS)}"
        )
    return list(dict.fromkeys(requested))


def _iso_date(value: str, label: str) -> str:
    try:
        return date.fromisoformat(value).isoformat()
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} 必须是 YYYY-MM-DD 格式：{value!r}") from exc


def _parquet_files_sql(files: Sequence[Path]) -> str:
    literals = ", ".join(
        "'" + str(path).replace("\\", "/").replace("'", "''") + "'" for path in files
    )
    return f"read_parquet([{literals}], union_by_name = true)"


def _normalize_series(series: pd.Series) -> pd.Series:
    """把代码列统一成 `sh.600000` / `sz.000001` 格式。"""
    mapping = {code: normalize_code(code) for code in series.dropna().unique()}
    return series.map(lambda code: mapping.get(code, code))


def _series_row(row) -> dict:
    factor = float(row.back_factor)
    close = _none_if_nan(row.close)
    return {
        "date": row.date,
        "code": row.code,
        "open": _none_if_nan(row.open),
        "high": _none_if_nan(row.high),
        "low": _none_if_nan(row.low),
        "close": close,
        "preclose": _none_if_nan(row.preclose),
        "volume": _none_if_nan(row.volume),
        "amount": _none_if_nan(row.amount),
        "turn": _none_if_nan(row.turn),
        "tradestatus": int(row.tradestatus),
        "pctChg": _none_if_nan(row.pctChg),
        "isST": int(row.isST),
        "backFactor": factor,
        # 后复权价 = 不复权价 × 当行因子；停牌行价格保留但求值方需排除
        "adjOpen": _adjusted(row.open, factor),
        "adjHigh": _adjusted(row.high, factor),
        "adjLow": _adjusted(row.low, factor),
        "adjClose": _adjusted(row.close, factor),
    }


def _none_if_nan(value: object) -> float | None:
    if value is None or pd.isna(value):
        return None
    return float(value)


def _adjusted(value: object, factor: float) -> float | None:
    raw = _none_if_nan(value)
    return None if raw is None else round(raw * factor, 4)
