# -*- coding: utf-8 -*-
"""交易计划：模板元数据、预览、创建、列表/详情与生命周期状态机（04 号票）。

口径（spec《quant 买卖闭环》「计划生命周期与状态机」）：

- 四态：`pending` 待入场 → `holding` 持有中 → `exited` 已离场；`pending` 也可转
  `invalidated` 已失效（`expired` / `cancelled`）。状态单调，终态不回退；
- 同一标的同时只允许一张未结束计划（`pending` / `holding`），重复创建返回冲突；
- 待入场有效期 10 个交易日（按库内行情交易日序列计）：有效窗口为建档日起（含）
  的前 10 个交易日，第 11 个交易日起仍未入场自动转 `invalidated`（`expired`），
  列表 / 详情读取与后续每日求值共用同一判断；
- 计划独立于 `alert_rule` / `rule_state_event`：本模块不写那两张表，也不把计划标的
  加进自选；
- 建计划时是否已持有（`was_held`）按当前持仓快照按代码合并后的 `shares > 0`
  记录（1 / 0），从未同步过快照时为未知（NULL）；收到生效的新快照后按快照对账。
"""
from __future__ import annotations

import copy
import re
import sqlite3
from datetime import date, datetime
from zoneinfo import ZoneInfo

from app.config import Settings
from app.services import grid as grid_service
from app.services import holdings as holdings_service
from app.services import plan_templates
from app.storage import plan_store
from app.storage.holdings_store import parse_utc
from app.storage.index_catalog import is_index_code
from app.storage.meta_db import connect, now_iso
from app.storage.parquet_store import MarketDataError, ParquetStore
from app.storage.schema import IngestError, normalize_code

DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 100
VALIDITY_TRADING_DAYS = 10

STATUS_PENDING = "pending"
STATUS_HOLDING = "holding"
STATUS_EXITED = "exited"
STATUS_INVALIDATED = "invalidated"
STATUSES = (STATUS_PENDING, STATUS_HOLDING, STATUS_EXITED, STATUS_INVALIDATED)
STATUS_LABELS = {
    STATUS_PENDING: "待入场",
    STATUS_HOLDING: "持有中",
    STATUS_EXITED: "已离场",
    STATUS_INVALIDATED: "已失效",
}

REASON_MANUAL = "manual"
REASON_SNAPSHOT = "snapshot"
REASON_NEW_CYCLE = "newCycle"
REASON_EXPIRED = "expired"
REASON_CANCELLED = "cancelled"
REASON_GRID = "grid"
REASON_COMPLETED = "completed"
REASON_BREAKOUT = "breakout"

EVENT_ENTRY_ALERT = "entry_alert"
EVENT_EXIT_ALERT = "exit_alert"
EVENT_ENTRY_CONFIRM = "entry_confirm"
EVENT_EXIT_CONFIRM = "exit_confirm"
EVENT_AUTO_EXIT = "auto_exit"
EVENT_EXPIRED = "expired"
EVENT_CANCELLED = "cancelled"
EVENT_GRID_LEVEL_FIX = "grid_level_fix"
EVENT_LABELS = {
    EVENT_ENTRY_ALERT: "入场提醒",
    EVENT_EXIT_ALERT: "离场提醒",
    EVENT_ENTRY_CONFIRM: "入场确认",
    EVENT_EXIT_CONFIRM: "离场确认",
    EVENT_AUTO_EXIT: "自动离场",
    EVENT_EXPIRED: "到期失效",
    EVENT_CANCELLED: "取消",
    EVENT_GRID_LEVEL_FIX: "格位修正",
}

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class PlanError(Exception):
    """交易计划业务异常基类。"""


class PlanValidationError(PlanError):
    """入参 / 计划内容不合法，对应 400。"""


class PlanConflictError(PlanError):
    """状态冲突：已有未结束计划或当前状态不允许该动作，对应 409。"""


class PlanNotFoundError(PlanError):
    """计划不存在，对应 404。"""


def _today(settings: Settings) -> date:
    """服务器本地（配置时区）的日期；测试可替换这个函数固定「今天」。"""
    return datetime.now(ZoneInfo(settings.timezone)).date()


def _load_trading_dates(settings: Settings) -> list[str]:
    """库内行情交易日序列（升序）；行情不可读时按空序列处理，不阻断计划读取。"""
    try:
        dates = ParquetStore(settings.parquet_dir).stored_dates()
    except (MarketDataError, OSError):
        return []
    return sorted(dates)


def _normalize_plan_code(settings: Settings, raw: object) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise PlanValidationError("标的代码不能为空")
    try:
        code = normalize_code(raw)
    except IngestError as exc:
        raise PlanValidationError("标的代码格式应为 sh.600000 / sz.000001") from exc
    if is_index_code(settings.meta_dir, code):
        raise PlanValidationError("交易计划仅支持个股，不支持指数")
    return code


def _require_template(template: object) -> dict:
    spec = plan_templates.get_template(template)
    if spec is None:
        raise PlanValidationError(f"未知的计划模板：{template}")
    if spec["calibration"]["status"] == plan_templates.FAILED:
        raise PlanValidationError(
            f"交易计划模板「{spec['label']}」未通过回测验证，暂不可用"
        )
    return spec


def _resolve_params(spec: dict, params: object) -> dict:
    try:
        return plan_templates.resolve_params(spec, params)
    except ValueError as exc:
        raise PlanValidationError(str(exc)) from exc


def _validate_date(value: object, field: str) -> str:
    if not isinstance(value, str) or not _DATE_RE.match(value):
        raise PlanValidationError(f"{field} 应为 YYYY-MM-DD")
    try:
        date.fromisoformat(value)
    except ValueError as exc:
        raise PlanValidationError(f"{field} 不是合法日期") from exc
    return value


# --- 待入场到期（读取与后续每日求值共用） ---------------------------------


def pending_expiry_date(created_date: str, trading_dates: list[str]) -> str | None:
    """建档日起（含）第 10 个交易日的日期；不足 10 个交易日返回 None。"""
    window = [day for day in trading_dates if day >= created_date]
    if len(window) < VALIDITY_TRADING_DAYS:
        return None
    return window[VALIDITY_TRADING_DAYS - 1]


def _due_expiry(plan: dict, trading_dates: list[str], as_of: str) -> str | None:
    """若该计划在 `as_of` 当日已超过有效期，返回到期日；否则返回 None。

    有效期覆盖前 10 个交易日（建档日起算，含建档日若为交易日）；第 11 个交易日
    及以后仍未入场才转为已失效。
    """
    if plan["status"] != STATUS_PENDING:
        return None
    expiry = pending_expiry_date(plan["created_date"], trading_dates)
    if expiry is not None and as_of > expiry:
        return expiry
    return None


def _expire_pending_in_tx(
    conn: sqlite3.Connection,
    settings: Settings,
    trading_dates: list[str],
    as_of: str,
) -> list[int]:
    """在调用方已开启的写事务里，把到期未入场的待入场计划转为已失效。"""
    if not trading_dates:
        return []
    now = now_iso(settings.timezone)
    expired: list[int] = []
    for plan in plan_store.list_plans(conn, status=STATUS_PENDING):
        expiry = _due_expiry(plan, trading_dates, as_of)
        if expiry is None:
            continue
        updated = plan_store.transition_plan(
            conn,
            plan["id"],
            from_status=STATUS_PENDING,
            to_status=STATUS_INVALIDATED,
            status_reason=REASON_EXPIRED,
            updated_at=now,
            ended_at=now,
            ended=True,
        )
        if not updated:
            continue
        plan_store.insert_event(
            conn,
            plan_id=plan["id"],
            trade_date=expiry,
            event_type=EVENT_EXPIRED,
            payload={
                "reason": REASON_EXPIRED,
                "createdDate": plan["created_date"],
                "expiryDate": expiry,
            },
            created_at=now,
        )
        expired.append(plan["id"])
    return expired


def _expire_due(
    settings: Settings,
    *,
    as_of: str | None = None,
    trading_dates: list[str] | None = None,
) -> list[int]:
    """读取入口共用的到期检查：没有待入场计划不读行情，没有到期计划不开写事务。"""
    day = as_of or _today(settings).isoformat()
    conn = connect(settings.meta_dir, settings.timezone)
    try:
        pending = plan_store.list_plans(conn, status=STATUS_PENDING)
    finally:
        conn.close()
    if not pending:
        return []
    dates = _load_trading_dates(settings) if trading_dates is None else trading_dates
    if not dates:
        return []
    if not any(_due_expiry(plan, dates, day) for plan in pending):
        return []
    with plan_store.write_tx(settings.meta_dir, settings.timezone) as tx:
        return _expire_pending_in_tx(tx, settings, dates, day)


def expire_pending(
    settings: Settings,
    *,
    as_of: str | None = None,
    trading_dates: list[str] | None = None,
) -> list[int]:
    """每日求值与读取入口共用的到期检查（公开入口）。"""
    return _expire_due(settings, as_of=as_of, trading_dates=trading_dates)


# --- 读取与输出映射 --------------------------------------------------------


def list_templates() -> dict:
    """可选的交易计划模板元数据。"""
    return {"items": plan_templates.public_templates()}


def _resolve_plan_capital(raw: object) -> float:
    try:
        return grid_service.resolve_plan_capital(raw)
    except grid_service.GridInputError as exc:
        raise PlanValidationError(str(exc)) from exc


def _grid_computation(
    settings: Settings,
    *,
    code: str,
    resolved_params: dict,
    plan_capital: object,
    day: str,
) -> tuple[float, dict]:
    """网格预览 / 创建共用的计算入口：返回（计划资金, 网格结果）。"""
    capital = _resolve_plan_capital(plan_capital)
    computed = grid_service.compute_grid(
        settings, code, resolved_params, capital, day
    )
    return capital, computed


def preview_plan(
    settings: Settings,
    *,
    code: object,
    template: object,
    params: object = None,
    plan_capital: object = None,
) -> dict:
    """校验代码、模板与参数并返回参考信息；不落库、不检查已有计划。

    网格模板额外返回 `planCapital` 与服务端计算出的 `grid` 预览（上下沿、格距、
    格数、每档价位与股数、总预算、资金校验错误与适用性原因）。
    """
    normalized = _normalize_plan_code(settings, code)
    spec = _require_template(template)
    resolved = _resolve_params(spec, params)
    result = {
        "code": normalized,
        "template": spec["id"],
        "templateLabel": spec["label"],
        "templateType": spec["type"],
        "templateTypeLabel": spec["typeLabel"],
        "description": spec["description"],
        "params": resolved,
        "calibration": copy.deepcopy(spec["calibration"]),
    }
    if spec["type"] == plan_templates.TEMPLATE_TYPE_GRID:
        capital, computed = _grid_computation(
            settings,
            code=normalized,
            resolved_params=resolved,
            plan_capital=plan_capital,
            day=_today(settings).isoformat(),
        )
        result["planCapital"] = capital
        result["grid"] = computed
    return result


def _was_held_at_creation(settings: Settings, code: str) -> int | None:
    """建计划时按当前快照合并后的 shares > 0 判定是否已持有；从未同步为未知（None）。"""
    current = holdings_service.current_holdings(settings)
    if not current["synced"]:
        return None
    held = any(
        item["code"] == code and int(item["shares"]) > 0 for item in current["items"]
    )
    return 1 if held else 0


def create_plan(
    settings: Settings,
    *,
    code: object,
    template: object,
    params: object = None,
    plan_capital: object = None,
    names: dict[str, str] | None = None,
) -> dict:
    normalized = _normalize_plan_code(settings, code)
    spec = _require_template(template)
    resolved = _resolve_params(spec, params)
    day = _today(settings).isoformat()
    capital: float | None = None
    grid_payload: dict | None = None
    if spec["type"] == plan_templates.TEMPLATE_TYPE_GRID:
        # 与 preview 同一计算入口；任何一项不通过都拒绝创建，不落库
        capital, computed = _grid_computation(
            settings,
            code=normalized,
            resolved_params=resolved,
            plan_capital=plan_capital,
            day=day,
        )
        if not computed["ok"]:
            raise PlanValidationError("；".join(computed["errors"]))
        grid_payload = grid_service.storage_payload(computed)
    was_held = _was_held_at_creation(settings, normalized)

    dates = _load_trading_dates(settings)
    now = now_iso(settings.timezone)
    # 先把到期的旧计划落成已失效，再在同一事务里检查活跃计划；冲突回滚不影响到期结果
    _expire_due(settings, as_of=day, trading_dates=dates)
    with plan_store.write_tx(settings.meta_dir, settings.timezone) as conn:
        if plan_store.find_active_plan(conn, normalized) is not None:
            raise PlanConflictError("该标的已有未结束的交易计划，不能重复创建")
        try:
            plan_id = plan_store.insert_plan(
                conn,
                code=normalized,
                template=spec["id"],
                params=resolved,
                created_date=day,
                created_at=now,
                was_held=was_held,
                plan_capital=capital,
                grid=grid_payload,
            )
        except sqlite3.IntegrityError as exc:
            raise PlanConflictError("该标的已有未结束的交易计划，不能重复创建") from exc
    return get_plan(settings, plan_id, names=names, expire=False)


def list_plans(
    settings: Settings,
    *,
    status: str | None = None,
    page: int = 1,
    page_size: int = DEFAULT_PAGE_SIZE,
    names: dict[str, str] | None = None,
) -> dict:
    if page < 1:
        raise PlanValidationError("page 从 1 开始")
    if not 1 <= page_size <= MAX_PAGE_SIZE:
        raise PlanValidationError(f"pageSize 应在 1-{MAX_PAGE_SIZE} 之间")
    if status is not None and status not in STATUSES:
        raise PlanValidationError(
            f"未知的计划状态：{status}，可选 {'/'.join(STATUSES)}"
        )

    _expire_due(settings)
    conn = connect(settings.meta_dir, settings.timezone)
    try:
        plans = plan_store.list_plans(
            conn, status=status, limit=page_size, offset=(page - 1) * page_size
        )
        total = plan_store.count_plans(conn, status=status)
    finally:
        conn.close()
    name_map = names or {}
    return {
        "items": [_plan_to_dict(plan, name_map) for plan in plans],
        "total": total,
        "page": page,
        "pageSize": page_size,
    }


def get_plan(
    settings: Settings,
    plan_id: int,
    *,
    names: dict[str, str] | None = None,
    expire: bool = True,
) -> dict:
    if expire:
        _expire_due(settings)
    conn = connect(settings.meta_dir, settings.timezone)
    try:
        plan = plan_store.get_plan(conn, plan_id)
        if plan is None:
            raise PlanNotFoundError(f"交易计划不存在：{plan_id}")
        events = plan_store.list_events(conn, plan_id)
    finally:
        conn.close()
    return _detail(plan, events, names or {}, settings)


# --- 持仓快照对账（07 号票） ----------------------------------------------


def _is_swing_plan(plan: dict) -> bool:
    spec = plan_templates.get_template(plan["template"])
    return bool(spec and spec["type"] == plan_templates.TEMPLATE_TYPE_SWING)


def _auto_exit_plan(
    conn: sqlite3.Connection,
    plan: dict,
    *,
    reason: str,
    trade_date: str,
    payload: dict,
    now: str,
) -> bool:
    """对账收口：持有中 → 已离场，只记事件，不产生推送、不占每日额度。"""
    updated = plan_store.transition_plan(
        conn,
        plan["id"],
        from_status=STATUS_HOLDING,
        to_status=STATUS_EXITED,
        status_reason=reason,
        updated_at=now,
        ended_at=now,
        ended=True,
    )
    if not updated:
        return False
    plan_store.insert_event(
        conn,
        plan_id=plan["id"],
        trade_date=trade_date,
        event_type=EVENT_AUTO_EXIT,
        payload=payload,
        created_at=now,
    )
    return True


def reconcile_with_snapshot(
    settings: Settings,
    *,
    trade_date: str | None = None,
) -> list[int]:
    """收到新快照生效后对账未结束计划：快照匹配入场、快照消失/新周期收口。

    只写 `trade_plan` / `plan_event`，不产生推送、不占每日额度，也不为
    新周期自动建计划。返回本次发生状态变化的计划 id 列表。
    """
    current = holdings_service.current_holdings(settings)
    if not current["synced"]:
        return []
    by_code = {item["code"]: item for item in current["items"]}
    day = trade_date or _today(settings).isoformat()
    # 与读取入口同一口径：超过 10 个交易日的待入场计划先转已失效，不能再被快照匹配入场
    _expire_due(settings, as_of=day)

    conn = connect(settings.meta_dir, settings.timezone)
    try:
        pending = plan_store.list_plans(conn, status=STATUS_PENDING)
        holding = plan_store.list_plans(conn, status=STATUS_HOLDING)
    finally:
        conn.close()
    if not pending and not holding:
        return []

    changed: list[int] = []
    with plan_store.write_tx(settings.meta_dir, settings.timezone) as conn:
        now = now_iso(settings.timezone)

        for plan in pending:
            # 仅「建计划时未持有」才允许快照自动匹配；已持有或从未同步只能手动确认
            if plan["was_held"] != 0:
                continue
            item = by_code.get(plan["code"])
            if item is None:
                continue
            cycle_start = item["cycleStartDate"]
            if cycle_start < plan["created_date"]:
                continue
            updated = plan_store.transition_plan(
                conn,
                plan["id"],
                from_status=STATUS_PENDING,
                to_status=STATUS_HOLDING,
                status_reason=REASON_SNAPSHOT,
                updated_at=now,
                entry_date=cycle_start,
                entry_source=REASON_SNAPSHOT,
            )
            if not updated:
                continue
            plan_store.insert_event(
                conn,
                plan_id=plan["id"],
                trade_date=cycle_start,
                event_type=EVENT_ENTRY_CONFIRM,
                payload={"entryDate": cycle_start, "source": REASON_SNAPSHOT},
                created_at=now,
            )
            changed.append(plan["id"])

        for plan in holding:
            item = by_code.get(plan["code"])
            if item is not None:
                reference_date = plan["entry_date"] or plan["created_date"]
                if item["cycleStartDate"] > reference_date:
                    if _auto_exit_plan(
                        conn,
                        plan,
                        reason=REASON_NEW_CYCLE,
                        trade_date=day,
                        payload={
                            "reason": REASON_NEW_CYCLE,
                            "entryDate": plan["entry_date"],
                            "cycleStartDate": item["cycleStartDate"],
                        },
                        now=now,
                    ):
                        changed.append(plan["id"])
                continue

            # 快照里代码消失：仅入场来源为 snapshot 的持有中波段计划自动收口；
            # 手动来源与网格计划不因消失结束（网格规则由 08/09 号票落地）。
            if plan["entry_source"] == REASON_SNAPSHOT and _is_swing_plan(plan):
                if _auto_exit_plan(
                    conn,
                    plan,
                    reason=REASON_SNAPSHOT,
                    trade_date=day,
                    payload={"reason": REASON_SNAPSHOT},
                    now=now,
                ):
                    changed.append(plan["id"])
    return changed


# --- 生命周期动作 ----------------------------------------------------------


def confirm_entry(
    settings: Settings,
    plan_id: int,
    *,
    entry_date: object,
    names: dict[str, str] | None = None,
) -> dict:
    """手动确认入场：仅待入场 → 持有中（`manual`），并选入场日。"""
    entry_day = _validate_date(entry_date, "entryDate")
    dates = _load_trading_dates(settings)
    today = _today(settings).isoformat()
    now = now_iso(settings.timezone)
    _expire_due(settings, as_of=today, trading_dates=dates)

    with plan_store.write_tx(settings.meta_dir, settings.timezone) as conn:
        plan = plan_store.get_plan(conn, plan_id)
        if plan is None:
            raise PlanNotFoundError(f"交易计划不存在：{plan_id}")
        if plan["status"] != STATUS_PENDING:
            label = STATUS_LABELS.get(plan["status"], plan["status"])
            raise PlanConflictError(f"当前状态为「{label}」，不能确认入场")
        plan_store.transition_plan(
            conn,
            plan_id,
            from_status=STATUS_PENDING,
            to_status=STATUS_HOLDING,
            status_reason=REASON_MANUAL,
            updated_at=now,
            entry_date=entry_day,
            entry_source=REASON_MANUAL,
        )
        plan_store.insert_event(
            conn,
            plan_id=plan_id,
            trade_date=entry_day,
            event_type=EVENT_ENTRY_CONFIRM,
            payload={"entryDate": entry_day, "source": REASON_MANUAL},
            created_at=now,
        )
    return get_plan(settings, plan_id, names=names, expire=False)


def confirm_exit(
    settings: Settings,
    plan_id: int,
    *,
    names: dict[str, str] | None = None,
) -> dict:
    """手动确认离场：仅持有中 → 已离场（`manual`）。"""
    dates = _load_trading_dates(settings)
    today = _today(settings).isoformat()
    now = now_iso(settings.timezone)
    _expire_due(settings, as_of=today, trading_dates=dates)

    with plan_store.write_tx(settings.meta_dir, settings.timezone) as conn:
        plan = plan_store.get_plan(conn, plan_id)
        if plan is None:
            raise PlanNotFoundError(f"交易计划不存在：{plan_id}")
        if plan["status"] != STATUS_HOLDING:
            label = STATUS_LABELS.get(plan["status"], plan["status"])
            raise PlanConflictError(f"当前状态为「{label}」，不能确认离场")
        plan_store.transition_plan(
            conn,
            plan_id,
            from_status=STATUS_HOLDING,
            to_status=STATUS_EXITED,
            status_reason=REASON_MANUAL,
            updated_at=now,
            ended_at=now,
            ended=True,
        )
        plan_store.insert_event(
            conn,
            plan_id=plan_id,
            trade_date=today,
            event_type=EVENT_EXIT_CONFIRM,
            payload={"exitDate": today, "source": REASON_MANUAL},
            created_at=now,
        )
    return get_plan(settings, plan_id, names=names, expire=False)


def fix_grid_level(
    settings: Settings,
    plan_id: int,
    *,
    level: object,
    filled: object,
    names: dict[str, str] | None = None,
) -> dict:
    """格位手动修正：网格计划运行期间改回未成交或补记成交；不产生推送、不占额度。"""
    if isinstance(level, bool) or not isinstance(level, int) or level < 1:
        raise PlanValidationError("档位编号应为正整数")
    if not isinstance(filled, bool):
        raise PlanValidationError("filled 必须是布尔值")
    dates = _load_trading_dates(settings)
    today = _today(settings).isoformat()
    now = now_iso(settings.timezone)
    _expire_due(settings, as_of=today, trading_dates=dates)

    with plan_store.write_tx(settings.meta_dir, settings.timezone) as conn:
        plan = plan_store.get_plan(conn, plan_id)
        if plan is None:
            raise PlanNotFoundError(f"交易计划不存在：{plan_id}")
        spec = plan_templates.get_template(plan["template"])
        if not spec or spec["type"] != plan_templates.TEMPLATE_TYPE_GRID:
            raise PlanConflictError("仅网格计划支持格位修正")
        if plan["status"] not in (STATUS_PENDING, STATUS_HOLDING):
            label = STATUS_LABELS.get(plan["status"], plan["status"])
            raise PlanConflictError(f"当前状态为「{label}」，不能修正格位")
        grid_raw = plan["grid"]
        if not grid_raw or not grid_raw.get("levels"):
            raise PlanConflictError("该网格计划没有可修正的档位台账")
        try:
            updated_grid, changed, level_data = grid_service.apply_manual_level_fix(
                grid_raw, level, filled
            )
        except KeyError as exc:
            raise PlanValidationError(f"网格计划不存在第 {level} 档") from exc

        if plan["status"] == STATUS_PENDING and filled:
            plan_store.transition_plan(
                conn,
                plan_id,
                from_status=STATUS_PENDING,
                to_status=STATUS_HOLDING,
                status_reason=REASON_MANUAL,
                updated_at=now,
                entry_date=today,
                entry_source=REASON_MANUAL,
            )
            changed = True
        if changed:
            plan_store.update_grid(conn, plan_id, updated_grid, now)
            plan_store.insert_event(
                conn,
                plan_id=plan_id,
                trade_date=today,
                event_type=EVENT_GRID_LEVEL_FIX,
                payload={
                    "level": int(level),
                    "filled": filled,
                    "status": level_data["status"],
                    "heldShares": int(level_data.get("heldShares") or 0),
                },
                created_at=now,
            )
    return get_plan(settings, plan_id, names=names, expire=False)


def cancel_plan(
    settings: Settings,
    plan_id: int,
    *,
    names: dict[str, str] | None = None,
) -> dict:
    """取消待入场计划：仅待入场 → 已失效（`cancelled`）。"""
    dates = _load_trading_dates(settings)
    today = _today(settings).isoformat()
    now = now_iso(settings.timezone)
    _expire_due(settings, as_of=today, trading_dates=dates)

    with plan_store.write_tx(settings.meta_dir, settings.timezone) as conn:
        plan = plan_store.get_plan(conn, plan_id)
        if plan is None:
            raise PlanNotFoundError(f"交易计划不存在：{plan_id}")
        if plan["status"] != STATUS_PENDING:
            label = STATUS_LABELS.get(plan["status"], plan["status"])
            raise PlanConflictError(f"当前状态为「{label}」，不能取消")
        plan_store.transition_plan(
            conn,
            plan_id,
            from_status=STATUS_PENDING,
            to_status=STATUS_INVALIDATED,
            status_reason=REASON_CANCELLED,
            updated_at=now,
            ended_at=now,
            ended=True,
        )
        plan_store.insert_event(
            conn,
            plan_id=plan_id,
            trade_date=today,
            event_type=EVENT_CANCELLED,
            payload={"reason": REASON_CANCELLED},
            created_at=now,
        )
    return get_plan(settings, plan_id, names=names, expire=False)


# --- 响应映射 --------------------------------------------------------------


def _plan_to_dict(plan: dict, names: dict[str, str]) -> dict:
    spec = plan_templates.get_template(plan["template"])
    return {
        "id": plan["id"],
        "code": plan["code"],
        "name": names.get(plan["code"], ""),
        "template": plan["template"],
        "templateLabel": spec["label"] if spec else plan["template"],
        "templateType": spec["type"] if spec else None,
        "params": plan["params"],
        "status": plan["status"],
        "statusLabel": STATUS_LABELS.get(plan["status"], plan["status"]),
        "statusReason": plan["status_reason"],
        "createdDate": plan["created_date"],
        "entryDate": plan["entry_date"],
        "entrySource": plan["entry_source"],
        "entryEdgeState": plan["entry_edge_state"],
        "wasHeld": None if plan["was_held"] is None else bool(plan["was_held"]),
        "planCapital": plan["plan_capital"],
        "grid": plan["grid"],
        "createdAt": plan["created_at"],
        "updatedAt": plan["updated_at"],
        "endedAt": plan["ended_at"],
    }


def _event_to_dict(event: dict) -> dict:
    event_type = event["event_type"]
    return {
        "id": event["id"],
        "tradeDate": event["trade_date"],
        "type": event_type,
        "label": EVENT_LABELS.get(event_type, event_type),
        "payload": event["payload"],
        "pushedAt": event["pushed_at"],
        "pushChannel": event["push_channel"],
        "createdAt": event["created_at"],
    }


def _holdings_view(settings: Settings, plan: dict) -> dict:
    """计划详情里的持仓对照：按代码合并后的真实持仓/成本与快照新鲜度。"""
    current = holdings_service.current_holdings(settings)
    if not current["synced"]:
        return {
            "synced": False,
            "generatedAt": None,
            "storedAt": None,
            "asOf": None,
            "stale": False,
            "inSnapshot": False,
            "shares": None,
            "avgCost": None,
            "cycleCost": None,
            "cycleStartDate": None,
            "accounts": [],
        }
    item = next(
        (entry for entry in current["items"] if entry["code"] == plan["code"]), None
    )
    generated_at = current["generatedAt"]
    as_of = (
        parse_utc(generated_at)
        .astimezone(ZoneInfo(settings.timezone))
        .date()
        .isoformat()
    )
    return {
        "synced": True,
        "generatedAt": generated_at,
        "storedAt": current["storedAt"],
        "asOf": as_of,
        "stale": bool(current["stale"]),
        "inSnapshot": item is not None,
        "shares": int(item["shares"]) if item else 0,
        "avgCost": item["avgCost"] if item else None,
        "cycleCost": item["cycleCost"] if item else None,
        "cycleStartDate": item["cycleStartDate"] if item else None,
        "accounts": copy.deepcopy(item["accounts"]) if item else [],
    }


def _plan_hints(plan: dict, holdings_view: dict) -> list[str]:
    hints: list[str] = []
    active = plan["status"] in (STATUS_PENDING, STATUS_HOLDING)

    if plan["status"] == STATUS_PENDING and plan["was_held"] in (None, 1):
        hints.append("请确认是否已入场")

    if not holdings_view["synced"]:
        if active:
            hints.append("尚未同步持仓")
    elif holdings_view["stale"] and active:
        hints.append(f"持仓数据截至 {holdings_view['asOf']}")

    if (
        plan["status"] == STATUS_HOLDING
        and _is_swing_plan(plan)
        and holdings_view["synced"]
        and not holdings_view["inSnapshot"]
    ):
        hints.append("快照中未找到该持仓，请手动确认离场")

    if (
        plan["status"] == STATUS_EXITED
        and plan["status_reason"] == REASON_MANUAL
        and holdings_view["synced"]
        and holdings_view["inSnapshot"]
    ):
        hints.append("已手动确认离场，但持仓快照仍显示持有该标的，请核对")

    return hints


def _detail(
    plan: dict, events: list[dict], names: dict[str, str], settings: Settings
) -> dict:
    holdings_view = _holdings_view(settings, plan)
    exit_events = [event for event in events if event["event_type"] == EVENT_EXIT_ALERT]
    exit_event = exit_events[-1] if exit_events else None
    exit_action = (
        (exit_event.get("payload") or {}).get("action") if exit_event else None
    )
    exit_triggered = (
        exit_event is not None
        and plan["status"] == STATUS_HOLDING
        and exit_action in (None, "exit")
    )
    hints = _plan_hints(plan, holdings_view)
    if exit_triggered:
        hints.append("已触发离场（待确认）")
    return {
        **_plan_to_dict(plan, names),
        "events": [_event_to_dict(event) for event in events],
        "holdings": holdings_view,
        "hints": hints,
        "exitTriggered": exit_triggered,
        "exitAlert": None if not exit_triggered else _event_to_dict(exit_event),
    }
