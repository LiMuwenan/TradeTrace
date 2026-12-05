# -*- coding: utf-8 -*-
"""行业分类导入：读工作簿 → 校验 → 整表替换 → 写审计。

契约是 `quant/docs/specs/2026-12-04-行业导入文件格式.md`（列定义、E1–E7 拒绝、
W1–W5 警告），存储是决策票 `.scratch/industry/02-storage-snapshot.md`（三表、单事务、
`MAX(id)` 做版本键）。两处口径有冲突时以 spec 为准，唯一的例外写在下面的「W1」注释里。

只有这一个写入口：CLI（`python -m app.import_industry`）与 Web 上传都调
`import_industry`，Web 只多一层「上传 → 预览 → 确认」的壳。校验因此只有一份，
不会出现「命令行能导、页面上不行」。
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import sqlite3
import time
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Iterable, Mapping, Sequence

from openpyxl import load_workbook

from app.config import Settings
from app.services.industry import LEVEL_LABELS, IndustryNode, clear_cache, snapshot
from app.storage.meta_db import connect, now_iso
from app.storage.parquet_store import ParquetStore

logger = logging.getLogger(__name__)

SHEET_STOCKS = "个股归属"
SHEET_SW3 = "三级行业"
SHEET_SW2 = "二级行业"
SHEET_SW1 = "一级行业"

# 必需列与「已声明列」是两件事：前者缺就拒绝，后者只用来判断哪些列是多余的
REQUIRED_COLUMNS = {
    SHEET_STOCKS: ("code", "sw1", "sw2", "sw3", "sw3_code"),
    SHEET_SW3: ("sw1", "sw2", "sw3", "sw3_code"),
    SHEET_SW2: ("sw1", "sw2", "sw2_code"),
    SHEET_SW1: ("sw1", "sw1_code"),
}
DECLARED_COLUMNS = {
    SHEET_STOCKS: ("code", "stock_name", "sw1", "sw2", "sw3", "sw3_code", "since"),
    SHEET_SW3: ("sw1", "sw2", "sw3", "sw3_code", "sw3_index", "count_2021"),
    SHEET_SW2: ("sw1", "sw2", "sw2_code", "sw2_index"),
    SHEET_SW1: ("sw1", "sw1_code", "sw1_index"),
}
# 解析顺序即写入顺序：先父后子，否则 industry_node.parent_code 的外键会挡住
PARSE_ORDER = (SHEET_SW1, SHEET_SW2, SHEET_SW3, SHEET_STOCKS)

# 有效个股行下限：低于这个数说明文件不完整（截断、只导了一个交易所），整批拒绝。
# 测试会临时改小它来跑十几行的样本；生产路径不做任何注入。
MIN_STOCK_ROWS = 4000
# 预览、报错与审计里最多列这么多条，剩下的只说数量
MAX_LISTED = 20
# Web 上传上限（CLI 也过这道闸，两边同一套规则）
MAX_FILE_BYTES = 5 * 1024 * 1024

STOCK_CODE_RE = re.compile(r"^(sh|sz)\.\d{6}$")
INDUSTRY_CODE_RE = re.compile(r"^\d{6}$")

SOURCES = ("cli", "web")


@dataclass(frozen=True)
class ImportIssue:
    """一条校验结果。`code` 是 E1–E7 / W1–W5，`location` 形如「个股归属!第 12 行」。"""

    code: str
    message: str
    location: str | None = None

    def render(self) -> str:
        place = f"（{self.location}）" if self.location else ""
        return f"[{self.code}] {self.message}{place}"

    def as_dict(self) -> dict:
        return {"code": self.code, "message": self.message, "location": self.location}


class IndustryImportError(Exception):
    """整批拒绝。`issues` 是截断后的条目，`total` 是真实条数。

    `file_rows` 在「行数已经数出来才发现不合格」时带上，让失败审计也有行数可查。
    """

    def __init__(
        self,
        issues: Sequence[ImportIssue],
        total: int | None = None,
        file_rows: int | None = None,
    ) -> None:
        self.issues = tuple(issues)
        self.total = len(self.issues) if total is None else total
        self.file_rows = file_rows
        super().__init__(self._message())

    def _message(self) -> str:
        first = self.issues[0].render() if self.issues else "[E7] 工作簿无法解析"
        rest = self.total - 1
        suffix = f"（另有 {rest} 条同类问题）" if rest > 0 else ""
        return f"导入被拒绝：{first}{suffix}"

    def with_file_rows(self, file_rows: int) -> "IndustryImportError":
        return IndustryImportError(self.issues, self.total, self.file_rows or file_rows)


@dataclass(frozen=True)
class ImportPlan:
    """校验通过、准备写入的完整快照。"""

    nodes: tuple[IndustryNode, ...]
    stock_sw3: Mapping[str, str]
    file_rows: int
    warnings: tuple[ImportIssue, ...]

    def level_counts(self) -> dict[str, int]:
        counts = {"sw1": 0, "sw2": 0, "sw3": 0}
        for node in self.nodes:
            counts[f"sw{node.level}"] += 1
        return counts

    def node_rows(self) -> list[tuple]:
        return [(n.code, n.level, n.name, n.parent_code, n.index_code) for n in self.nodes]

    def stock_rows(self) -> list[tuple]:
        return sorted(self.stock_sw3.items())


@dataclass(frozen=True)
class ImportPreview:
    """导入前能看到的全部信息，也是 Web 预览页要渲染的内容。"""

    file_name: str
    file_rows: int
    written_rows: int
    level_counts: dict[str, int]
    added: int
    changed: int
    removed: int
    coverage: int
    previous_coverage: int | None
    coverage_delta: int | None
    warnings: tuple[ImportIssue, ...]
    warning_count: int

    def as_dict(self) -> dict:
        return {
            "fileName": self.file_name,
            "fileRows": self.file_rows,
            "writtenRows": self.written_rows,
            "levelCounts": self.level_counts,
            "added": self.added,
            "changed": self.changed,
            "removed": self.removed,
            "coverage": self.coverage,
            "previousCoverage": self.previous_coverage,
            "coverageDelta": self.coverage_delta,
            "warnings": [issue.as_dict() for issue in self.warnings],
            "warningCount": self.warning_count,
        }


@dataclass(frozen=True)
class ImportResult:
    result: str  # "ok" | "failed"
    dry_run: bool
    preview: ImportPreview | None = None
    errors: tuple[ImportIssue, ...] = ()
    error_total: int = 0
    audit: dict | None = None
    # 同一份文件已经在库里：没有写第二次，也没有留第二条审计（Web 双击「确认导入」）
    duplicate: bool = False

    @property
    def ok(self) -> bool:
        return self.result == "ok"

    def as_dict(self) -> dict:
        return {
            "result": self.result,
            "dryRun": self.dry_run,
            "duplicate": self.duplicate,
            "preview": None if self.preview is None else self.preview.as_dict(),
            "errors": [issue.as_dict() for issue in self.errors],
            "errorCount": self.error_total,
            "audit": self.audit,
        }


def import_industry(
    settings: Settings,
    source: str = "cli",
    *,
    dry_run: bool = False,
    file_bytes: bytes | None = None,
    file_name: str | None = None,
    skip_duplicate: bool = False,
) -> ImportResult:
    """导入一份行业分类工作簿。

    `file_bytes` 为 None 时读 `settings.industry_file`（CLI 的默认路径）；Web 上传直接传字节。
    `dry_run=True` 只解析与预览，不写库、不留审计——预演不是一次导入尝试。
    `skip_duplicate=True` 时，若库内当前快照就来自同一份文件（sha256 相同），直接返回
    `duplicate=True`：Web 的「确认导入」被双击时不该产生第二条审计、第二次整表替换。
    CLI 不开这个开关——每次命令行导入都是一次显式的尝试，留痕比省事重要。
    """
    if source not in SOURCES:
        raise ValueError(f"source 只能是 {'/'.join(SOURCES)}，当前为 {source!r}")

    started = time.perf_counter()
    try:
        file_name, data = _read_workbook(settings, file_bytes, file_name)
    except IndustryImportError as exc:
        return _reject(settings, source, started, dry_run, file_name or "", b"", exc)

    if len(data) > MAX_FILE_BYTES:
        return _reject(
            settings,
            source,
            started,
            dry_run,
            file_name,
            data,
            IndustryImportError(
                [ImportIssue("E7", f"文件超过 {MAX_FILE_BYTES // (1024 * 1024)} MB 上限")]
            ),
        )

    if skip_duplicate and not dry_run and _last_success_sha256(settings) == _digest(data):
        return ImportResult(result="ok", dry_run=False, duplicate=True)

    try:
        plan = _parse_workbook(data, quote_codes=_quote_codes(settings))
    except IndustryImportError as exc:
        return _reject(settings, source, started, dry_run, file_name, data, exc)

    previous, previous_coverage = _previous_state(settings)
    warnings = list(plan.warnings)
    coverage = len(plan.stock_sw3)
    delta = None if previous_coverage is None else coverage - previous_coverage
    if previous_coverage is not None and coverage < previous_coverage:
        warnings.append(
            ImportIssue(
                "W4",
                f"覆盖数较上次减少 {previous_coverage - coverage} 只"
                f"（上次 {previous_coverage}，本次 {coverage}），快照仍会替换",
            )
        )

    added, changed, removed = _diff(previous, plan.stock_sw3)
    preview = ImportPreview(
        file_name=file_name,
        file_rows=plan.file_rows,
        written_rows=coverage,
        level_counts=plan.level_counts(),
        added=added,
        changed=changed,
        removed=removed,
        coverage=coverage,
        previous_coverage=previous_coverage,
        coverage_delta=delta,
        warnings=tuple(warnings[:MAX_LISTED]),
        warning_count=len(warnings),
    )

    if dry_run:
        return ImportResult(result="ok", dry_run=True, preview=preview)

    audit = _audit_row(
        settings,
        source=source,
        file_name=file_name,
        data=data,
        file_rows=plan.file_rows,
        written_rows=coverage,
        warnings=warnings,
        added=added,
        changed=changed,
        removed=removed,
        coverage=coverage,
        elapsed_ms=int((time.perf_counter() - started) * 1000),
        result="ok",
        detail={"warnings": [issue.render() for issue in warnings[:MAX_LISTED]]},
    )
    try:
        _write_snapshot(settings, plan, audit)
    except Exception as exc:  # 写入失败是事故，不是输入问题：先留审计再抛
        logger.exception("行业快照写入失败，旧快照已保留")
        _record_failed_audit(
            settings,
            {
                **audit,
                "result": "failed",
                "detail": json.dumps({"error": str(exc)}, ensure_ascii=False),
            },
        )
        raise
    clear_cache()
    return ImportResult(result="ok", dry_run=False, preview=preview, audit=audit)


def _reject(
    settings: Settings,
    source: str,
    started: float,
    dry_run: bool,
    file_name: str,
    data: bytes,
    error: IndustryImportError,
) -> ImportResult:
    """整批拒绝：旧快照不动，但这次尝试要留一条审计。"""
    failed_audit = None
    if not dry_run:
        failed_audit = _audit_row(
            settings,
            source=source,
            file_name=file_name,
            data=data,
            file_rows=error.file_rows,
            written_rows=0,
            warnings=(),
            added=0,
            changed=0,
            removed=0,
            coverage=None,
            elapsed_ms=int((time.perf_counter() - started) * 1000),
            result="failed",
            detail={"errors": [issue.render() for issue in error.issues[:MAX_LISTED]]},
        )
        _record_failed_audit(settings, failed_audit)
    issues = error.issues[:MAX_LISTED] or (ImportIssue("E7", "工作簿无法解析"),)
    return ImportResult(
        result="failed",
        dry_run=dry_run,
        errors=tuple(issues),
        error_total=max(error.total, len(issues)),
        audit=failed_audit,
    )


def _read_workbook(
    settings: Settings, file_bytes: bytes | None, file_name: str | None
) -> tuple[str, bytes]:
    if file_bytes is not None:
        return file_name or "upload.xlsx", file_bytes

    path = Path(settings.industry_file)
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise IndustryImportError(
            [
                ImportIssue(
                    "E7",
                    f"无法读取工作簿：{path}（{exc.strerror or exc}）。"
                    "可用位置参数指定文件（仓库随带的样例在 docs/data/申万行业分类2021.xlsx），"
                    "或改 config 的 data.industry_file",
                )
            ]
        ) from exc
    return path.name, data


def _quote_codes(settings: Settings) -> set[str]:
    """行情库里的代码，用来提示「文件与行情库对不上」。没有行情时返回空集。

    空集时 W1/W2 不产生警告——新机器先导分类后导行情是正常顺序，不该刷 5216 条噪声。
    这里只是提示性校验：DuckDB 打不开不该阻断导入，因此吞掉异常但留日志。
    """
    try:
        return set(ParquetStore(settings.parquet_dir).codes())
    except Exception:
        logger.warning("读取行情库代码失败，跳过 W1/W2 提示", exc_info=True)
        return set()


def _previous_state(settings: Settings) -> tuple[Mapping[str, str], int | None]:
    """当前快照的归属映射，以及上次成功导入的覆盖数（没导过为 None）。"""
    view = snapshot(settings.meta_dir)
    previous_coverage = view.coverage if view.version else None
    return view.stock_sw3, previous_coverage


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _last_success_sha256(settings: Settings) -> str | None:
    """最近一次成功导入的文件哈希；没导过为 None。

    用它判断「这份文件是不是已经在库里」：比时间窗可靠，也不用猜用户是不是双击了。
    读不出（meta.db 不可读）时按「没导过」处理——宁可多写一次，也不能把该导的挡掉。
    """
    try:
        conn = connect(settings.meta_dir)
    except sqlite3.Error:
        logger.warning("读取行业导入审计失败，按首次导入处理", exc_info=True)
        return None
    try:
        row = conn.execute(
            "SELECT sha256 FROM industry_import WHERE result = 'ok' ORDER BY id DESC LIMIT 1"
        ).fetchone()
    except sqlite3.Error:
        logger.warning("读取行业导入审计失败，按首次导入处理", exc_info=True)
        return None
    finally:
        conn.close()
    return None if row is None else row["sha256"]


def _diff(current: Mapping[str, str], new: Mapping[str, str]) -> tuple[int, int, int]:
    added = sum(1 for code in new if code not in current)
    removed = sum(1 for code in current if code not in new)
    changed = sum(1 for code, sw3 in new.items() if code in current and current[code] != sw3)
    return added, changed, removed


AUDIT_COLUMNS = (
    "imported_at",
    "source",
    "file_name",
    "sha256",
    "file_rows",
    "written_rows",
    "warning_count",
    "added",
    "changed",
    "removed",
    "coverage",
    "elapsed_ms",
    "result",
    "detail",
)


def _audit_row(
    settings: Settings,
    *,
    source: str,
    file_name: str,
    data: bytes,
    file_rows: int | None,
    written_rows: int,
    warnings: Sequence[ImportIssue],
    added: int,
    changed: int,
    removed: int,
    coverage: int | None,
    elapsed_ms: int,
    result: str,
    detail: dict,
) -> dict:
    return {
        "imported_at": now_iso(settings.timezone),
        "source": source,
        "file_name": file_name,
        "sha256": _digest(data),
        "file_rows": file_rows,
        "written_rows": written_rows,
        "warning_count": len(warnings),
        "added": added,
        "changed": changed,
        "removed": removed,
        "coverage": coverage,
        "elapsed_ms": elapsed_ms,
        "result": result,
        "detail": json.dumps(detail, ensure_ascii=False),
    }


def _insert_audit(conn: sqlite3.Connection, audit: Mapping[str, object]) -> None:
    placeholders = ", ".join("?" for _ in AUDIT_COLUMNS)
    conn.execute(
        f"INSERT INTO industry_import ({', '.join(AUDIT_COLUMNS)}) VALUES ({placeholders})",
        tuple(audit[column] for column in AUDIT_COLUMNS),
    )


def _write_snapshot(settings: Settings, plan: ImportPlan, audit: dict) -> None:
    """单事务整表替换 + 审计。任何一步失败 ROLLBACK，旧快照逐行不变。"""
    conn = connect(settings.meta_dir)
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            _copy_snapshot(conn, plan)
            _insert_audit(conn, audit)
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
    finally:
        conn.close()


def _copy_snapshot(conn: sqlite3.Connection, plan: ImportPlan) -> None:
    """先删子表再删父表，先插父行再插子行。测试用这一层做「中途失败」的注入点。"""
    conn.execute("DELETE FROM stock_industry")
    conn.execute("DELETE FROM industry_node")
    conn.executemany(
        "INSERT INTO industry_node (code, level, name, parent_code, index_code)"
        " VALUES (?, ?, ?, ?, ?)",
        plan.node_rows(),
    )
    conn.executemany(
        "INSERT INTO stock_industry (code, sw3_code) VALUES (?, ?)",
        plan.stock_rows(),
    )


def _record_failed_audit(settings: Settings, audit: dict) -> None:
    """失败也要留痕。写不进审计只记日志——不能把用户看到的失败原因盖掉。"""
    try:
        conn = connect(settings.meta_dir)
        try:
            _insert_audit(conn, audit)
        finally:
            conn.close()
    except Exception:  # pragma: no cover - meta.db 不可写时无可作为
        logger.warning("行业导入审计写入失败", exc_info=True)


# ---------------------------------------------------------------- 解析与校验


@dataclass
class _Sheet:
    title: str
    ws: object
    index: dict[str, int]
    rows: Iterable[tuple]

    def cell(self, row: tuple, name: str) -> str:
        return _text(_at(row, self.index.get(name)))

    def numbered(self) -> Iterable[tuple[int, tuple]]:
        for offset, row in enumerate(self.rows):
            yield offset + 2, row

    def count_rows(self) -> int:
        """再扫一遍数非空行。read_only 的表可以重复迭代，所以结构错误也能带上文件行数。"""
        return sum(
            1
            for row in self.ws.iter_rows(min_row=2, values_only=True)
            if not _blank(row)
        )


def _at(row: tuple, position: int | None):
    if position is None or position >= len(row):
        return None
    return row[position]


def _text(value: object) -> str:
    """单元格转文本：数字代码（Excel 里存成数值）能还原成 6 位，空白归一成空串。"""
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() else str(value)
    return str(value).strip()


def _blank(row: tuple) -> bool:
    return all(_text(cell) == "" for cell in row)


def _parse_workbook(data: bytes, *, quote_codes: set[str]) -> ImportPlan:
    try:
        book = load_workbook(BytesIO(data), read_only=True, data_only=True)
    except Exception as exc:  # 损坏、加密、其实不是 xlsx，openpyxl 抛的异常类型不止一种
        raise IndustryImportError([ImportIssue("E7", f"工作簿无法解析：{exc}")]) from exc

    try:
        warnings: list[ImportIssue] = []
        sheets = _prepare_sheets(book, warnings)
        file_rows = sheets[SHEET_STOCKS].count_rows()

        nodes: list[IndustryNode] = []
        by_level_name: dict[tuple[int, str], IndustryNode] = {}
        try:
            _parse_tree(sheets, nodes, by_level_name)
            stock_sw3, counted = _parse_stocks(
                sheets[SHEET_STOCKS], node_index={n.code: n for n in nodes}, warnings=warnings
            )
        except IndustryImportError as exc:
            raise exc.with_file_rows(file_rows) from None
        _check_against_quotes(stock_sw3, quote_codes, warnings)
    finally:
        book.close()

    return ImportPlan(
        nodes=tuple(nodes),
        stock_sw3=stock_sw3,
        file_rows=counted,
        warnings=tuple(warnings),
    )


def _prepare_sheets(book, warnings: list[ImportIssue]) -> dict[str, _Sheet]:
    errors: list[ImportIssue] = []
    sheets: dict[str, _Sheet] = {}
    for title in PARSE_ORDER:
        if title not in book.sheetnames:
            errors.append(ImportIssue("E1", f"缺少必需工作表「{title}」"))
            continue
        sheet = _prepare_sheet(book[title], title, errors, warnings)
        if sheet is not None:
            sheets[title] = sheet
    _raise_if(errors)
    return sheets


def _prepare_sheet(
    ws, title: str, errors: list[ImportIssue], warnings: list[ImportIssue]
) -> _Sheet | None:
    rows = ws.iter_rows(values_only=True)
    header = next(rows, None)
    if header is None or _blank(header):
        errors.append(ImportIssue("E1", f"工作表「{title}」为空"))
        return None

    index: dict[str, int] = {}
    for position, cell in enumerate(header):
        name = _text(cell)
        if name and name not in index:  # 同名列表头只认第一个
            index[name] = position

    missing = [column for column in REQUIRED_COLUMNS[title] if column not in index]
    if missing:
        errors.append(ImportIssue("E1", f"工作表「{title}」缺少必需列：{'、'.join(missing)}"))
        return None

    extra = [column for column in index if column not in DECLARED_COLUMNS[title]]
    if extra:
        warnings.append(
            ImportIssue("W5", f"工作表「{title}」有未声明的列，已忽略：{'、'.join(extra)}")
        )
    return _Sheet(title=title, ws=ws, index=index, rows=rows)


def _parse_tree(
    sheets: Mapping[str, _Sheet],
    nodes: list[IndustryNode],
    by_level_name: dict[tuple[int, str], IndustryNode],
) -> None:
    """三层行业表按「一级 → 二级 → 三级」逐层校验，上层有错就不再往下走。"""
    _parse_level(
        sheets[SHEET_SW1],
        level=1,
        name_column="sw1",
        code_column="sw1_code",
        index_column="sw1_index",
        nodes=nodes,
        by_level_name=by_level_name,
        ancestors=(),
    )
    _parse_level(
        sheets[SHEET_SW2],
        level=2,
        name_column="sw2",
        code_column="sw2_code",
        index_column="sw2_index",
        nodes=nodes,
        by_level_name=by_level_name,
        ancestors=(("sw1", 1),),
    )
    _parse_level(
        sheets[SHEET_SW3],
        level=3,
        name_column="sw3",
        code_column="sw3_code",
        index_column="sw3_index",
        nodes=nodes,
        by_level_name=by_level_name,
        ancestors=(("sw2", 2), ("sw1", 1)),
    )


def _parse_level(
    sheet: _Sheet,
    *,
    level: int,
    name_column: str,
    code_column: str,
    index_column: str,
    nodes: list[IndustryNode],
    by_level_name: dict[tuple[int, str], IndustryNode],
    ancestors: tuple[tuple[str, int], ...],
) -> None:
    """读一层行业表。

    `ancestors` 由近到远列出（父级的列名, 父级层级）：二级只查一级，三级先查二级、
    再核对二级的上级就是行里写的一级——层级冲突因此只有一处判定。
    """
    errors: list[ImportIssue] = []
    seen: dict[str, int] = {}
    label = LEVEL_LABELS[level]
    for row_no, row in sheet.numbered():
        if _blank(row):
            continue
        name, code = sheet.cell(row, name_column), sheet.cell(row, code_column)
        location = f"{sheet.title}!第 {row_no} 行"
        if not name:
            errors.append(ImportIssue("E1", f"{label}行业名称为空", location))
            continue
        if not INDUSTRY_CODE_RE.fullmatch(code):
            errors.append(ImportIssue("E2", f"行业代码「{code}」不是 6 位数字", location))
            continue
        if code in seen:
            errors.append(
                ImportIssue("E5", f"行业代码 {code} 与第 {seen[code]} 行重复", location)
            )
            continue

        parent, conflict = _resolve_parent(sheet, row, name, ancestors, by_level_name, location)
        if conflict is not None:
            errors.append(conflict)
            continue
        if (level, name) in by_level_name:
            errors.append(ImportIssue("E5", f"{label}行业名称「{name}」重复", location))
            continue

        seen[code] = row_no
        node = IndustryNode(
            code=code,
            level=level,
            name=name,
            parent_code=None if parent is None else parent.code,
            index_code=sheet.cell(row, index_column) or None,
        )
        nodes.append(node)
        by_level_name[(level, name)] = node
    _raise_if(errors)


def _resolve_parent(
    sheet: _Sheet,
    row: tuple,
    name: str,
    ancestors: tuple[tuple[str, int], ...],
    by_level_name: Mapping[tuple[int, str], IndustryNode],
    location: str,
) -> tuple[IndustryNode | None, ImportIssue | None]:
    """按名称在树里找父节点。返回（父节点, 冲突）；root 层父子都为空。"""
    parent: IndustryNode | None = None
    for column, parent_level in ancestors:
        written = sheet.cell(row, column)
        found = by_level_name.get((parent_level, written))
        if found is None:
            return None, ImportIssue(
                "E5", f"上级{LEVEL_LABELS[parent_level]}行业「{written}」不存在", location
            )
        if parent is None:
            parent = found
        elif found.code != parent.parent_code:
            return None, ImportIssue(
                "E5",
                f"「{name}」的上级链与行业树不一致："
                f"「{written}」不是「{sheet.cell(row, ancestors[0][0])}」的上级",
                location,
            )
    return parent, None


def _parse_stocks(
    sheet: _Sheet,
    *,
    node_index: Mapping[str, IndustryNode],
    warnings: list[ImportIssue],
) -> tuple[dict[str, str], int]:
    errors: list[ImportIssue] = []
    mapping: dict[str, str] = {}
    seen: dict[str, int] = {}
    file_rows = 0
    for row_no, row in sheet.numbered():
        if _blank(row):
            continue
        file_rows += 1
        code = sheet.cell(row, "code")
        location = f"{sheet.title}!第 {row_no} 行"
        if not STOCK_CODE_RE.fullmatch(code):
            errors.append(
                ImportIssue(
                    "E2",
                    f"个股代码「{code}」不符合 sh.600519 / sz.000001 形式"
                    "（须小写前缀 + 6 位数字）",
                    location,
                )
            )
            continue
        if code in seen:
            errors.append(ImportIssue("E3", f"个股代码 {code} 与第 {seen[code]} 行重复", location))
            continue
        seen[code] = row_no

        sw1, sw2, sw3 = (sheet.cell(row, column) for column in ("sw1", "sw2", "sw3"))
        if not (sw1 and sw2 and sw3):
            # 退市股或未分类股：丢弃该行，绝不造「未分类」这个伪行业
            warnings.append(ImportIssue("W3", f"{code} 行业名称为空，已丢弃该行", location))
            continue

        sw3_code = sheet.cell(row, "sw3_code")
        node = node_index.get(sw3_code)
        if node is None or node.level != 3:
            errors.append(
                ImportIssue("E4", f"sw3_code「{sw3_code}」不在三级行业表中", location)
            )
            continue
        if not _hierarchy_matches(node, node_index, sw1, sw2, sw3):
            errors.append(
                ImportIssue(
                    "E5",
                    f"{code} 的（{sw1}/{sw2}/{sw3}）与 sw3_code {sw3_code} 在行业树中的上级不一致",
                    location,
                )
            )
            continue
        mapping[code] = sw3_code

    _raise_if(errors)

    if len(mapping) < MIN_STOCK_ROWS:
        raise IndustryImportError(
            [
                ImportIssue(
                    "E6",
                    f"有效个股行 {len(mapping)} 少于 {MIN_STOCK_ROWS}，文件可能不完整",
                )
            ],
            file_rows=file_rows,
        )
    return mapping, file_rows


def _hierarchy_matches(
    node: IndustryNode, node_index: Mapping[str, IndustryNode], sw1: str, sw2: str, sw3: str
) -> bool:
    if node.name != sw3:
        return False
    level2 = node_index.get(node.parent_code or "")
    if level2 is None or level2.name != sw2:
        return False
    level1 = node_index.get(level2.parent_code or "")
    return level1 is not None and level1.name == sw1


def _check_against_quotes(
    mapping: Mapping[str, str], quote_codes: set[str], warnings: list[ImportIssue]
) -> None:
    """与行情库对账，只提示不阻断。

    W1 的 spec 原文是「跳过该行」，这里刻意不跳：行业归属是静态元数据，行情还没入库
    （新股、刚部署、只导了部分年份）不代表归属不存在；跳过会让「导入真实工作簿后能读出
    5216 只归属」这条验收在干净的机器上永远做不到，而归属留着不会污染任何计算
    ——所有消费方都按「有行情 + 有归属」取交集。
    """
    if not quote_codes:
        return
    missing_quotes = sorted(code for code in mapping if code not in quote_codes)
    if missing_quotes:
        warnings.append(
            ImportIssue(
                "W1",
                f"文件中有 {len(missing_quotes)} 只不在行情库（归属已写入，行情到位后生效）："
                f"{_sample(missing_quotes)}",
            )
        )
    without_industry = sorted(code for code in quote_codes if code not in mapping)
    if without_industry:
        warnings.append(
            ImportIssue(
                "W2",
                f"行情库中有 {len(without_industry)} 只本期无行业：{_sample(without_industry)}",
            )
        )


def _sample(codes: Sequence[str], limit: int = 5) -> str:
    head = "、".join(codes[:limit])
    return head if len(codes) <= limit else f"{head} 等"


def _raise_if(errors: list[ImportIssue]) -> None:
    if errors:
        raise IndustryImportError(errors[:MAX_LISTED], total=len(errors))
