# -*- coding: utf-8 -*-
"""持仓与成本同步：协议 v1 的接收校验、按代码合并与新鲜度读取。

协议：`docs/protocols/2026-12-20-持仓与成本同步协议.md`（v1）。

- 写入只经 `holdings_store.apply_snapshot`：整份快照原子替换、只留当前一份；
- 按代码合并只做跨账户加总，不重算建仓周期：`avgCost = |ΣcycleCost| ÷ Σshares`
  （四舍五入 4 位），`cycleStartDate` 取最早，`name` 取 `shares` 最大那条；
- 从未同步过快照时返回 `synced: false` 与空列表，不按 0 持仓或假持仓推断。
"""
from __future__ import annotations

import math
import re
from datetime import date, datetime, timedelta, timezone

from app.config import Settings
from app.storage import holdings_store
from app.storage.holdings_store import parse_utc
from app.storage.schema import IngestError, normalize_code

SCHEMA_VERSION = 1
STALE_AFTER = timedelta(days=7)

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class HoldingsError(Exception):
    """持仓同步业务异常基类。"""


class SnapshotBadRequest(HoldingsError):
    """请求体结构 / 类型问题，对应 400。"""


class SnapshotInvalid(HoldingsError):
    """语义校验失败，对应 422。"""


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value: object) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def _required(payload: dict, key: str):
    if key not in payload:
        raise SnapshotBadRequest(f"缺少必填字段：{key}")
    return payload[key]


def _text(item: dict, key: str, prefix: str, *, non_empty: bool = False) -> str:
    if key not in item:
        raise SnapshotBadRequest(f"缺少必填字段：{prefix}.{key}")
    value = item[key]
    if not isinstance(value, str):
        raise SnapshotBadRequest(f"{prefix}.{key} 必须是字符串")
    if non_empty and not value.strip():
        raise SnapshotBadRequest(f"{prefix}.{key} 不能为空")
    return value


def _date_text(item: dict, key: str, prefix: str) -> str:
    value = _text(item, key, prefix)
    if not _DATE_RE.match(value):
        raise SnapshotInvalid(f"{prefix}.{key} 应为 YYYY-MM-DD")
    try:
        date.fromisoformat(value)
    except ValueError as exc:
        raise SnapshotInvalid(f"{prefix}.{key} 不是合法日期") from exc
    return value


def _number_field(item: dict, key: str, prefix: str) -> float:
    value = _required_item(item, key, prefix)
    if not _is_number(value):
        raise SnapshotBadRequest(f"{prefix}.{key} 必须是数字")
    return float(value)


def _required_item(item: dict, key: str, prefix: str):
    if key not in item:
        raise SnapshotBadRequest(f"缺少必填字段：{prefix}.{key}")
    return item[key]


def _normalize_unmapped(raw: object) -> list[dict]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise SnapshotBadRequest("unmapped 必须是数组")
    items: list[dict] = []
    for index, item in enumerate(raw):
        prefix = f"unmapped[{index}]"
        if not isinstance(item, dict):
            raise SnapshotBadRequest(f"{prefix} 必须是对象")
        items.append(
            {
                "accountName": _text(item, "accountName", prefix),
                "name": _text(item, "name", prefix),
                "reason": _text(item, "reason", prefix),
            }
        )
    return items


def _parse_holdings(
    raw: object,
) -> tuple[list[dict], list[dict]]:
    """校验 holdings 并归一代码；返回 (可入库明细行, skipped 记录)。"""
    if not isinstance(raw, list):
        raise SnapshotBadRequest("holdings 必须是数组")

    rows: list[dict] = []
    skipped: list[dict] = []
    seen_raw: set[tuple[str, str]] = set()
    seen_normalized: set[tuple[str, str]] = set()

    for index, item in enumerate(raw):
        prefix = f"holdings[{index}]"
        if not isinstance(item, dict):
            raise SnapshotBadRequest(f"{prefix} 必须是对象")

        account_id = _text(item, "accountId", prefix, non_empty=True)
        account_name = _text(item, "accountName", prefix)
        if "code" not in item:
            raise SnapshotBadRequest(f"缺少必填字段：{prefix}.code")
        code = item["code"]
        if not isinstance(code, str):
            raise SnapshotInvalid(f"{prefix}.code 必须是字符串")
        name = _text(item, "name", prefix, non_empty=True)

        shares = _required_item(item, "shares", prefix)
        if not _is_int(shares):
            raise SnapshotBadRequest(f"{prefix}.shares 必须是整数")
        if shares <= 0:
            raise SnapshotInvalid(f"{prefix}.shares 必须为正整数")

        avg_cost = _number_field(item, "avgCost", prefix)
        if avg_cost < 0:
            raise SnapshotInvalid(f"{prefix}.avgCost 不能为负数")
        cycle_cost = _number_field(item, "cycleCost", prefix)
        cycle_start_date = _date_text(item, "cycleStartDate", prefix)

        raw_pair = (account_id, code)
        if raw_pair in seen_raw:
            raise SnapshotInvalid("holdings 中存在重复的 (accountId, code)")
        seen_raw.add(raw_pair)

        try:
            normalized = normalize_code(code)
        except IngestError:
            skipped.append({"accountId": account_id, "code": code, "reason": "invalidCode"})
            continue

        normalized_pair = (account_id, normalized)
        if normalized_pair in seen_normalized:
            raise SnapshotInvalid("holdings 中存在重复的 (accountId, code)")
        seen_normalized.add(normalized_pair)

        rows.append(
            {
                "account_id": account_id,
                "code": normalized,
                "account_name": account_name,
                "name": name,
                "shares": shares,
                "avg_cost": avg_cost,
                "cycle_cost": cycle_cost,
                "cycle_start_date": cycle_start_date,
            }
        )
    return rows, skipped


def receive_snapshot(settings: Settings, payload: object) -> dict:
    """协议 v1 接收入口：校验 → 归一 → 原子生效 → 返回响应 `data`。"""
    if not isinstance(payload, dict):
        raise SnapshotBadRequest("请求体应为 JSON 对象")

    schema_version = _required(payload, "schemaVersion")
    if not _is_int(schema_version):
        raise SnapshotBadRequest("schemaVersion 必须是整数")
    if schema_version != SCHEMA_VERSION:
        raise SnapshotInvalid("schemaVersion 仅支持 1")

    snapshot_id = payload.get("snapshotId")
    if not isinstance(snapshot_id, str) or not snapshot_id.strip():
        raise SnapshotBadRequest("snapshotId 必须是非空字符串")

    generated_raw = _required(payload, "generatedAt")
    if not isinstance(generated_raw, str):
        raise SnapshotBadRequest("generatedAt 必须是字符串")
    try:
        generated_at = parse_utc(generated_raw).isoformat().replace("+00:00", "Z")
    except ValueError as exc:
        raise SnapshotInvalid("generatedAt 应为 ISO 8601 UTC 时间") from exc

    revision = _required(payload, "dataRevision")
    if not _is_int(revision):
        raise SnapshotBadRequest("dataRevision 必须是整数")
    if revision < 0:
        raise SnapshotInvalid("dataRevision 不能为负数")

    rows, skipped = _parse_holdings(_required(payload, "holdings"))
    unmapped = _normalize_unmapped(payload.get("unmapped", []))
    stored_at = _utcnow().astimezone(timezone.utc).isoformat(timespec="seconds").replace(
        "+00:00", "Z"
    )

    candidate = {
        "snapshot_id": snapshot_id,
        "generated_at": generated_at,
        "stored_at": stored_at,
        "data_revision": revision,
        "row_count": len(rows),
        "code_count": len({row["code"] for row in rows}),
        "account_count": len({row["account_id"] for row in rows}),
        "skipped": skipped,
        "unmapped": unmapped,
    }
    outcome, effective = holdings_store.apply_snapshot(settings.meta_dir, candidate, rows)
    if outcome == holdings_store.OUTCOME_ACCEPTED:
        # 新快照生效后立即对账未结束计划；自动收口只记计划事件，不推送、不占额度
        from app.services import plans as plans_service

        plans_service.reconcile_with_snapshot(settings)
    return {
        "schemaVersion": SCHEMA_VERSION,
        "outcome": outcome,
        "snapshotId": effective["snapshot_id"],
        "generatedAt": effective["generated_at"],
        "storedAt": effective["stored_at"],
        "rowCount": effective["row_count"],
        "codeCount": effective["code_count"],
        "accountCount": effective["account_count"],
        "skipped": effective["skipped"],
    }


def current_holdings(settings: Settings) -> dict:
    """quant 页面读取当前快照：按代码合并后的持仓 + 状态。"""
    snapshot = holdings_store.read_snapshot(settings.meta_dir)
    if snapshot is None:
        return {
            "synced": False,
            "generatedAt": None,
            "storedAt": None,
            "stale": False,
            "items": [],
            "unmapped": [],
        }
    age = _utcnow() - parse_utc(snapshot["generated_at"])
    return {
        "synced": True,
        "generatedAt": snapshot["generated_at"],
        "storedAt": snapshot["stored_at"],
        "stale": age > STALE_AFTER,
        "items": merge_by_code(snapshot["rows"]),
        "unmapped": snapshot["unmapped"],
    }


def merge_by_code(rows: list[dict]) -> list[dict]:
    """按代码合并跨账户持仓（协议 §4.2 唯一公式）：只加总，不重算周期。"""
    groups: dict[str, list[dict]] = {}
    for row in rows:
        groups.setdefault(row["code"], []).append(row)

    items: list[dict] = []
    for code in sorted(groups):
        members = sorted(groups[code], key=lambda row: row["account_id"])
        shares = sum(int(row["shares"]) for row in members)
        cycle_cost = sum(float(row["cycle_cost"]) for row in members)
        representative = min(
            members, key=lambda row: (-int(row["shares"]), row["account_id"])
        )
        items.append(
            {
                "code": code,
                "name": representative["name"],
                "shares": shares,
                "avgCost": round(abs(cycle_cost) / shares, 4),
                "cycleCost": round(cycle_cost, 2),
                "cycleStartDate": min(row["cycle_start_date"] for row in members),
                "accounts": [
                    {
                        "accountId": row["account_id"],
                        "accountName": row["account_name"],
                        "name": row["name"],
                        "shares": int(row["shares"]),
                        "avgCost": float(row["avg_cost"]),
                        "cycleCost": float(row["cycle_cost"]),
                        "cycleStartDate": row["cycle_start_date"],
                    }
                    for row in members
                ],
            }
        )
    return items
