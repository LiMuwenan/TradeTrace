# -*- coding: utf-8 -*-
"""规则定义的读写编排（06 号票）：列表聚合、新建、修改、启停。

三条纪律来自票面与 ADR 0007：
- **新建/启用前必须静默回放**，否则状态从「未触发」硬起，次日会炸出假预警；
- **改参数与停用必须先写 `exit` 收尾**，避免旧口径的「满足」被新口径沿用；
- **本模块是规则的唯一写入口**，05 的 TOML 种子导入已随本票上线删除。
"""
from __future__ import annotations

import logging

from app.config import Settings
from app.services import rule_eval
from app.storage import rule_store
from app.storage.index_catalog import is_index_code
from app.storage.meta_db import Rule, RuleValidationError, connect, now_iso
from app.storage.rule_store import MIN_WINDOW
from app.storage.watchlist_store import KIND_STOCK, load_watchlist

logger = logging.getLogger(__name__)

RULE_TYPE_LABELS = {
    "breakout": "突破",
    "oversold": "超跌",
    "volume_surge": "放量",
    "volume_shrink": "缩量",
    "ma_cross": "均线穿越",
}

SCOPE_LABELS = {"watchlist": "全部自选", "single": "指定单只"}


def _window_param(help_text: str, default: int) -> dict:
    return {
        "name": "window",
        "label": "时间窗",
        "help": help_text,
        "unit": "交易日",
        "min": MIN_WINDOW,
        "max": None,
        "step": 1,
        "default": default,
    }


def _threshold_param(*, help_text: str, unit: str, default: float, maximum: float | None = None) -> dict:
    return {
        "name": "threshold",
        "label": "阈值",
        "help": help_text,
        "unit": unit,
        "min": 0,  # 校验要求大于 0，min 只作为输入框提示
        "max": maximum,
        "step": 0.1,
        "default": default,
    }


# 规则类型的现场说明：单一事实源。
#
# 判定式必须与 signals.signal_at 的分支一致（窗口含不含当日、比较方向、需要几根 K 线），
# 阈值有无必须与 rule_store 的 THRESHOLD_RULE_TYPES 一致——两处不一致时，表单会让用户
# 填一个后端会悄悄丢掉的字段。测试 test_rule_types_api.py 会把这些约束钉住。
RULE_TYPE_METADATA: tuple[dict, ...] = (
    {
        "type": "breakout",
        "label": RULE_TYPE_LABELS["breakout"],
        "what": "收盘价突破前 N 日最高收盘",
        "how": "当日后复权价 > 前 N 个交易日最高后复权价（不含当日）",
        "windowRole": "前 N 个交易日，不含当日；需要 N+1 根 K 线",
        "thresholdRole": None,
        "params": [
            _window_param("参与比较的交易日数，不含当日", 60),
        ],
        "dataNeeded": "至少 N+1 个交易日；停牌日不参与窗口",
        "notFor": "不适用于判断长期趋势；创出新高不等于继续上涨",
        "caveats": [
            "比较的是后复权价，除权日不会造成假突破",
            "N 日窗口不含当日，比较对象是前 N 日最高后复权价",
        ],
        "example": {"text": "示例数据：某股前 60 日最高后复权收盘 12.32 元，当日收盘 12.40 元，判定为突破。"},
    },
    {
        "type": "oversold",
        "label": RULE_TYPE_LABELS["oversold"],
        "what": "从前期高点回落达到阈值",
        "how": "（前 N 日最高后复权价 − 当日后复权价）÷ 前 N 日最高后复权价 × 100 ≥ 阈值",
        "windowRole": "前 N 个交易日，不含当日；需要 N+1 根 K 线",
        "thresholdRole": "回落百分比：较前 N 日最高后复权价回落的百分比，单位 %，取值 (0, 100]",
        "params": [
            _window_param("参与比较的交易日数，不含当日", 60),
            _threshold_param(
                help_text="回落百分比，例如 20 表示较前 N 日最高价回落 20%",
                unit="%",
                default=20.0,
                maximum=100.0,
            ),
        ],
        "dataNeeded": "至少 N+1 个交易日；停牌日不参与窗口",
        "notFor": "不适用于没有明确前期高点的横盘或单边下跌行情",
        "caveats": [
            "窗口不含当日，避免当天下跌把参照高点算低",
            "这里的「回撤」是从前 N 日最高点算起，不是从历史最高点算起",
        ],
        "example": {"text": "示例数据：某股前 60 日最高后复权收盘 20.00 元，当日收盘 15.00 元，回落 25%，阈值 20% 时判定为超跌。"},
    },
    {
        "type": "volume_surge",
        "label": RULE_TYPE_LABELS["volume_surge"],
        "what": "成交量放大到均量的阈值倍数",
        "how": "当日成交量 ÷ 前 N 日均量 ≥ 阈值（均值不含当日，用原始成交量）",
        "windowRole": "前 N 个交易日均量，不含当日；需要 N+1 根 K 线",
        "thresholdRole": "量比下限：当日成交量 ÷ 前 N 日均量，1.5 表示放量到均量的 1.5 倍",
        "params": [
            _window_param("参与均量计算的交易日数，不含当日", 5),
            _threshold_param(
                help_text="量比下限，例如 1.5 表示放量到 N 日均量的 1.5 倍",
                unit="倍",
                default=1.5,
            ),
        ],
        "dataNeeded": "至少 N+1 个交易日；窗口内有缺失成交量时不判定",
        "notFor": "不适用于判断涨跌方向；放量也可能是出货",
        "caveats": [
            "量比 = 当日成交量 ÷ 前 N 日均量，均值不含当日",
            "用原始成交量，不复权",
        ],
        "example": {"text": "示例数据：某股当日成交 150 万手，前 5 日均量 100 万手，量比 1.5，阈值 1.5 时判定为放量。"},
    },
    {
        "type": "volume_shrink",
        "label": RULE_TYPE_LABELS["volume_shrink"],
        "what": "成交量缩到均量的阈值比例",
        "how": "当日成交量 ÷ 前 N 日均量 ≤ 阈值（均值不含当日，用原始成交量）",
        "windowRole": "前 N 个交易日均量，不含当日；需要 N+1 根 K 线",
        "thresholdRole": "量比上限：当日成交量 ÷ 前 N 日均量，0.6 表示缩量到均量的 0.6 倍",
        "params": [
            _window_param("参与均量计算的交易日数，不含当日", 5),
            _threshold_param(
                help_text="量比上限，例如 0.6 表示缩量到 N 日均量的 0.6 倍",
                unit="倍",
                default=0.6,
            ),
        ],
        "dataNeeded": "至少 N+1 个交易日；窗口内有缺失成交量时不判定",
        "notFor": "不适用于判断底部；缩量之后仍可能继续下跌",
        "caveats": [
            "量比 = 当日成交量 ÷ 前 N 日均量，均值不含当日",
            "用原始成交量，不复权",
        ],
        "example": {"text": "示例数据：某股当日成交 50 万手，前 5 日均量 100 万手，量比 0.5，阈值 0.6 时判定为缩量。"},
    },
    {
        "type": "ma_cross",
        "label": RULE_TYPE_LABELS["ma_cross"],
        "what": "收盘价上穿或下穿 N 日均线",
        "how": "当日后复权价 > N 日均线（均线含当日）；跌破时解除触发态",
        "windowRole": "N 个交易日，含当日；需要 N 根 K 线",
        "thresholdRole": None,
        "params": [
            _window_param("均线包含的交易日数，含当日", 20),
        ],
        "dataNeeded": "至少 N 个交易日；停牌日不参与窗口",
        "notFor": "不适用于震荡行情；均线附近反复穿越会产生多次触发",
        "caveats": [
            "均线含当日，窗口为 N 个交易日",
            "上穿当日进入触发态，下穿只解除、不产生新的预警（边沿触发）",
        ],
        "example": {"text": "示例数据：某股 20 日均线 10.00 元，昨收 9.90 元、今收 10.10 元，判定为上穿。"},
    },
)


def list_rule_types() -> dict:
    """规则类型说明；每次返回新对象，调用方改不到模块常量。"""
    return {
        "items": [
            {
                **item,
                "params": [dict(param) for param in item["params"]],
                "caveats": list(item["caveats"]),
                "example": dict(item["example"]),
            }
            for item in RULE_TYPE_METADATA
        ]
    }

# 改这些字段会让旧口径的判定失效，必须写一条 exit 收尾
_CLOSING_FIELDS = ("window", "threshold")


def list_rules(settings: Settings) -> dict:
    """规则列表：附加覆盖标的数与最近一次真实触发日。"""
    conn = connect(settings.meta_dir, settings.timezone)
    try:
        rules = rule_store.list_rules(conn)
        last_dates = rule_store.last_enter_dates(conn)
    finally:
        conn.close()

    watchlist = {entry.code for entry in load_watchlist(settings.meta_dir) if entry.kind == KIND_STOCK}
    items = [_to_item(rule, watchlist, last_dates.get(rule.id)) for rule in rules]
    return {
        "items": items,
        "total": len(items),
        "enabledCount": sum(1 for item in items if item["enabled"]),
    }


def create_rule(
    settings: Settings,
    *,
    type: str,
    name: str,
    scope: str,
    scope_code: str | None,
    window: int,
    threshold: float | None,
) -> dict:
    """新建规则：先建为停用态，回放补齐历史状态后才启用。

    回放失败时规则留在停用态（不会参与求值），失败原因放进返回值的 `replay.error`，
    用户可在列表里重试启用——这比「建好了但状态错的规则在跑」安全得多。此时接口仍返回
    201 并带上规则 id：抛错会让用户以为没建成，再点一次就多出一条重复规则。
    """
    if scope == "single" and scope_code and is_index_code(settings.meta_dir, scope_code):
        raise RuleValidationError("指数暂不支持规则预警，请选择股票")

    conn = connect(settings.meta_dir, settings.timezone)
    try:
        rule = rule_store.create_rule(
            conn,
            type=type,
            name=name,
            scope=scope,
            scope_code=scope_code,
            window=window,
            threshold=threshold,
            enabled=False,
            timezone=settings.timezone,
        )
    finally:
        conn.close()

    replay = _replay(settings, rule.id)
    if "error" in replay:
        return {**_to_item(rule, _watchlist(settings), None), "replay": replay}
    enabled = _enable(settings, rule.id)
    return {**_to_item(enabled, _watchlist(settings), None), "replay": replay}


def update_rule(
    settings: Settings,
    rule_id: int,
    *,
    name: str,
    window: int,
    threshold: float | None,
) -> dict:
    """修改名称与判定参数。参数变化时先按旧口径收尾，新参数从次日求值起算。"""
    conn = connect(settings.meta_dir, settings.timezone)
    try:
        existing = rule_store.get_rule(conn, rule_id)
        if existing is None:
            raise LookupError(f"规则不存在：{rule_id}")

        changed = existing.window != int(window) or existing.threshold != threshold
        closed = (
            rule_store.close_states(
                conn, rule_id, reason="rule_changed", timezone=settings.timezone
            )
            if changed
            else []
        )
        rule = rule_store.update_rule(
            conn,
            rule_id,
            name=name,
            window=window,
            threshold=threshold,
            timezone=settings.timezone,
        )
        last_dates = rule_store.last_enter_dates(conn)
    finally:
        conn.close()

    assert rule is not None
    return {
        **_to_item(rule, _watchlist(settings), last_dates.get(rule.id)),
        "closedCodes": closed,
    }


def set_enabled(settings: Settings, rule_id: int, enabled: bool) -> dict:
    """停用（收尾当前触发态）或启用（先回放补历史）。重复调用幂等。"""
    conn = connect(settings.meta_dir, settings.timezone)
    try:
        existing = rule_store.get_rule(conn, rule_id)
        if existing is None:
            raise LookupError(f"规则不存在：{rule_id}")
        already = existing.enabled
    finally:
        conn.close()

    if already == enabled:
        return {"rule": existing.as_dict(), "changed": False, "replay": None}

    if not enabled:
        conn = connect(settings.meta_dir, settings.timezone)
        try:
            closed = rule_store.close_states(
                conn, rule_id, reason="rule_disabled", timezone=settings.timezone
            )
            rule = rule_store.set_enabled(conn, rule_id, False)
        finally:
            conn.close()
        assert rule is not None
        return {
            "rule": rule.as_dict(),
            "changed": True,
            "closedCodes": closed,
            "replay": None,
        }

    # 启用：先补历史（停用期间可能本该触发），再把规则放回求值范围
    replay = _replay(settings, rule_id, until=now_iso(settings.timezone)[:10])
    if "error" in replay:
        # 回放没成功就不启用：状态还停在停用时的收尾上，放回求值范围会炸出假预警
        return {"rule": existing.as_dict(), "changed": False, "replay": replay}
    rule = _enable(settings, rule_id)
    return {"rule": rule.as_dict(), "changed": True, "replay": replay}


def _replay(settings: Settings, rule_id: int, *, until: str | None = None) -> dict:
    """静默回放；失败不抛出，把原因放进返回值。

    回放要读全历史行情，目录不可读、数据缺列都可能炸。此时规则已经入库，抛错只会
    让用户以为写入失败并重试建出一条重复规则；留在停用态等用户重试才是安全的失败方式。
    """
    try:
        return rule_eval.replay_rule(settings, rule_id, until=until)
    except Exception as exc:  # noqa: BLE001 - 任何回放失败都要降级成「停用态 + 原因」
        logger.warning("规则 %s 回放失败：%s", rule_id, exc)
        return {"error": str(exc) or exc.__class__.__name__}


def _enable(settings: Settings, rule_id: int) -> Rule:
    conn = connect(settings.meta_dir, settings.timezone)
    try:
        rule = rule_store.set_enabled(conn, rule_id, True)
    finally:
        conn.close()
    if rule is None:  # pragma: no cover - 回放与启用之间规则被删才会走到
        raise LookupError(f"规则不存在：{rule_id}")
    return rule


def _watchlist(settings: Settings) -> set[str]:
    """规则的作用范围只含股票：指数暂不支持规则与预警。"""
    return {
        entry.code for entry in load_watchlist(settings.meta_dir) if entry.kind == KIND_STOCK
    }


def _to_item(rule: Rule, watchlist: set[str], last_triggered: str | None) -> dict:
    return {
        **rule.as_dict(),
        "typeLabel": RULE_TYPE_LABELS.get(rule.type, rule.type),
        "scopeLabel": SCOPE_LABELS.get(rule.scope, rule.scope),
        # 「覆盖多少只标的」在新建后立刻要能看到（06 票验收标准第 6 条）
        "scopeCount": 1 if rule.scope == "single" else len(watchlist),
        "lastTriggeredAt": last_triggered,
    }


def validate_scope_change(scope: str | None) -> None:
    """标的范围不可原地修改：换范围会改变历史事件的归属，只能新建一条规则。"""
    if scope is not None:
        raise RuleValidationError("标的范围不可修改，如需换范围请新建规则")
