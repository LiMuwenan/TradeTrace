# -*- coding: utf-8 -*-
"""通知通道：ntfy 优先、邮件兜底，并记录每次投递的结果（08 号票）。

口径（08 票 + ADR 0008 / 0009）：
- 只投递预警（`enter`、非回放）；投递失败不抛给求值流程，只记录；
- ntfy 走短超时的出站 HTTP（局域网服务不能接收公网入站），超时即降级邮件；
- 设置页的测试通知不占每日额度（`notification_log.event_id` 为空）。

正文必须自足：手机在外网收到推送时看不到服务端页面，必须能从正文判断是否值得回家查看。
"""
from __future__ import annotations

import logging
import smtplib
import urllib.parse
import urllib.request
from dataclasses import dataclass
from email.message import EmailMessage
from typing import Callable, Protocol

from app.config import Settings
from app.storage import notify_store
from app.storage.meta_db import connect, now_iso

logger = logging.getLogger(__name__)

NTFY_TIMEOUT = 5.0
SMTP_TIMEOUT = 10.0

# 出站请求必须显式声明 UA：自建 ntfy 走 Cloudflare 时，
# 默认的 `Python-urllib/3.x` 会被 WAF 直接拦成 403（error code: 1010）
NTFY_USER_AGENT = "quant-notifier/1.0"

DISCLAIMER = "本内容仅为数据分析，不构成投资建议"


@dataclass(frozen=True)
class PushOutcome:
    ok: bool
    channel: str | None = None
    error: str | None = None


class Notifier(Protocol):
    """一条预警的投递。实现方自行决定用哪个通道。"""

    configured: bool

    def send(self, alert: dict) -> PushOutcome: ...


class NullNotifier:
    """未配置任何通道时的占位实现：不投递，也不标记已推送，预警留在库里等重跑补推。"""

    configured = False

    def send(self, alert: dict) -> PushOutcome:  # pragma: no cover - 占位实现
        return PushOutcome(ok=False, error="通知通道尚未配置")

    def send_report(self, report: dict) -> PushOutcome:  # pragma: no cover - 占位实现
        return PushOutcome(ok=False, error="通知通道尚未配置")


class AlertNotifier:
    """ntfy → 邮件 的降级链，投递结果写 `notification_log`。"""

    def __init__(
        self,
        settings: Settings,
        *,
        ntfy_sender: Callable[[notify_store.NotificationConfig, dict], None] | None = None,
        email_sender: Callable[[notify_store.NotificationConfig, dict], None] | None = None,
    ) -> None:
        self.settings = settings
        self._ntfy_sender = ntfy_sender or post_ntfy
        self._email_sender = email_sender or send_email

    @property
    def configured(self) -> bool:
        return self._config().configured

    def send(self, alert: dict) -> PushOutcome:
        if alert.get("kind") == "plan":
            return self._deliver(
                self._config(),
                plan_alert_payload(alert),
                event_id=None,
                trade_date=str(alert.get("tradeDate") or ""),
                plan_event_id=alert.get("id"),
            )
        return self._deliver(
            self._config(),
            _alert_payload(alert),
            event_id=alert.get("id"),
            trade_date=str(alert.get("tradeDate") or ""),
        )

    def send_test(self, alert: dict) -> PushOutcome:
        """设置页的测试通知：不占每日额度，但照常记录结果。"""
        return self._deliver(
            self._config(),
            _alert_payload(alert),
            event_id=None,
            trade_date=str(alert.get("tradeDate") or ""),
        )

    def send_report(self, report: dict) -> PushOutcome:
        """日报：1–3 条消息逐条投递，仍走同一条降级链、仍不占每日预警额度。

        配置只读一次；每条独立记日志，某条失败不影响其余继续发。整体成功的判据是
        **每条都成功**——只要有任意一条没送到，这一天就算没投递，留给补投重发。
        """
        config = self._config()
        trade_date = str(report.get("tradeDate") or "")
        outcomes = [
            (
                message,
                self._deliver(
                    config,
                    {"subject": message["subject"], "text": message["text"]},
                    event_id=None,
                    trade_date=trade_date,
                    message_name=message["name"],
                ),
            )
            for message in report_messages(report)
        ]

        failed = [(message, outcome) for message, outcome in outcomes if not outcome.ok]
        channel = next((outcome.channel for _, outcome in outcomes if outcome.ok), None)
        if failed:
            return PushOutcome(
                ok=False,
                channel=channel,
                error="；".join(
                    f"{message['name']}：{outcome.error}" for message, outcome in failed
                ),
            )
        return PushOutcome(ok=True, channel=channel)

    def _deliver(
        self,
        config: notify_store.NotificationConfig,
        payload: dict,
        *,
        event_id: int | None,
        trade_date: str,
        message_name: str | None = None,
        plan_event_id: int | None = None,
    ) -> PushOutcome:
        errors: list[str] = []
        if config.ntfy_ready:
            try:
                self._ntfy_sender(config, payload)
                self._log(
                    trade_date,
                    event_id,
                    "ntfy",
                    notify_store.RESULT_OK,
                    message_name,
                    plan_event_id=plan_event_id,
                )
                return PushOutcome(ok=True, channel="ntfy")
            except Exception as exc:  # 网络、超时、鉴权失败一律降级
                logger.warning("ntfy 推送失败，尝试邮件兜底：%s", exc)
                errors.append(f"ntfy：{exc}")

        if config.email_ready:
            try:
                self._email_sender(config, payload)
                result = notify_store.RESULT_FALLBACK if errors else notify_store.RESULT_OK
                self._log(
                    trade_date,
                    event_id,
                    "email",
                    result,
                    _detail(message_name, "；".join(errors)),
                    plan_event_id=plan_event_id,
                )
                return PushOutcome(ok=True, channel="email")
            except Exception as exc:
                logger.warning("邮件发送失败：%s", exc)
                errors.append(f"邮件：{exc}")

        detail = "；".join(errors) or "未配置任何通知通道"
        self._log(
            trade_date,
            event_id,
            None,
            notify_store.RESULT_FAILED,
            _detail(message_name, detail),
            plan_event_id=plan_event_id,
        )
        return PushOutcome(ok=False, error=detail)

    def _config(self) -> notify_store.NotificationConfig:
        conn = connect(self.settings.meta_dir, self.settings.timezone)
        try:
            return notify_store.load_config(conn)
        finally:
            conn.close()

    def _log(
        self,
        trade_date: str,
        event_id: int | None,
        channel: str | None,
        result: str,
        detail: str | None,
        *,
        plan_event_id: int | None = None,
    ) -> None:
        try:
            conn = connect(self.settings.meta_dir, self.settings.timezone)
            try:
                notify_store.log_attempt(
                    conn,
                    event_id=event_id,
                    plan_event_id=plan_event_id,
                    trade_date=trade_date,
                    channel=channel,
                    result=result,
                    detail=detail,
                    timezone=self.settings.timezone,
                )
            finally:
                conn.close()
        except Exception as exc:  # 记录失败不能反过来把一次成功投递变成异常
            logger.warning("投递记录写入失败：%s", exc)


def alert_title(alert: dict) -> str:
    name = str(alert.get("name") or "").strip()
    head = f"{alert.get('code', '')} {name}".strip()
    return f"{head} {alert.get('ruleName') or ''} 触发".strip()


def alert_text(alert: dict) -> str:
    """推送正文。纯文本、不依赖 Markdown 渲染，任何阅读器里都能读。"""
    lines = [
        alert_title(alert),
        "",
        f"指标：{_metric_line(alert)}",
        f"判定价：{_number(alert.get('price'))}（后复权）",
        f"数据日期：{alert.get('tradeDate') or '—'}",
        "",
        DISCLAIMER,
    ]
    return "\n".join(lines)


def _metric_line(alert: dict) -> str:
    rule_type = str(alert.get("ruleType") or "")
    value = _number(alert.get("value"))
    threshold = _number(alert.get("threshold"))
    window = alert.get("window")
    if rule_type == "oversold":
        return f"回落 {value}%（阈值 {threshold}%）"
    if rule_type in ("volume_surge", "volume_shrink"):
        return f"量比 {value}（阈值 {threshold}）"
    if rule_type == "ma_cross":
        return f"均线 {value}（前 {window} 日）" if window else f"均线 {value}"
    if rule_type == "breakout":
        return f"前 {window} 日最高 {value}" if window else f"区间最高 {value}"
    return f"触发值 {value}"


def _number(value: object) -> str:
    if value is None:
        return "—"
    try:
        return f"{float(value):.2f}"
    except (TypeError, ValueError):
        return str(value)


def build_test_alert(settings: Settings) -> dict:
    """设置页测试通知的内容，形状与真实预警一致，便于一次验证排版。"""
    return {
        "id": None,
        "code": "sh.600000",
        "name": "测试标的",
        "ruleId": 0,
        "ruleType": "breakout",
        "ruleName": "测试通知",
        "value": 12.34,
        "threshold": None,
        "price": 12.56,
        "window": 60,
        "tradeDate": now_iso(settings.timezone)[:10],
    }


def _alert_payload(alert: dict) -> dict:
    """通道收到的最小投递单元：标题 + 正文。日报与预警共用它。"""
    return {"subject": alert_title(alert), "text": alert_text(alert)}


# --- 计划提醒正文（06 号票：与规则预警共用通道与投递日志，文案自成一体） ------


def plan_alert_title(alert: dict) -> str:
    action = str(alert.get("action") or "")
    label = "离场提醒" if action == "exit" else ("卖出提醒" if action == "sell" else "入场提醒")
    name = str(alert.get("name") or "").strip()
    head = f"{alert.get('code', '')} {name}".strip()
    return f"{head} {label}".strip()


def plan_alert_text(alert: dict) -> str:
    """计划逐条提醒正文：动作、标的、模板、依据/条件与价位、数据日期、免责声明。"""
    action = str(alert.get("action") or "")
    payload = alert.get("payload") or {}
    conditions = payload.get("conditions") or []
    lines = [plan_alert_title(alert), ""]
    template_label = alert.get("templateLabel") or alert.get("template")
    if template_label:
        lines.append(f"模板：{template_label}")

    if action in ("exit", "sell"):
        lines.append("离场条件：" if action == "exit" else "卖出条件：")
        if conditions:
            for condition in conditions:
                text = _plan_condition_text(condition)
                price = condition.get("price") if isinstance(condition, dict) else None
                if price is not None and _number(price) not in text:
                    text += f"（价位 {_number(price)}）"
                lines.append(f"- {text}")
        else:
            lines.append("- 无")
        if payload.get("entryDate"):
            lines.append(f"入场日：{payload['entryDate']}")
    else:
        if conditions:
            lines.append(
                "触发依据：" + "；".join(_plan_condition_text(item) for item in conditions)
            )

    summary = str(payload.get("summary") or "").strip()
    if summary and alert.get("template") == "grid":
        lines.append(f"摘要：{summary}")

    levels = _plan_levels(payload)
    if levels:
        lines.append(f"关键价位：{' / '.join(levels)}（后复权）")
    lines.append(f"数据日期：{alert.get('tradeDate') or '—'}")
    holdings_as_of = payload.get("holdingsAsOf")
    if holdings_as_of:
        suffix = "（陈旧）" if payload.get("holdingsStale") else ""
        lines.append(f"持仓数据截至 {holdings_as_of}{suffix}")
    lines.append("")
    lines.append(DISCLAIMER)
    return "\n".join(lines)


def _plan_condition_text(condition: object) -> str:
    if not isinstance(condition, dict):
        return str(condition)
    label = str(condition.get("label") or "")
    detail = str(condition.get("detail") or "")
    if detail and detail not in label:
        return f"{label}（{detail}）" if label else detail
    return label


def _plan_levels(payload: dict) -> list[str]:
    grid_levels = payload.get("levels")
    if isinstance(grid_levels, list) and grid_levels:
        formatted = [
            _grid_level_text(level)
            for level in grid_levels
            if isinstance(level, dict)
        ]
        formatted = [text for text in formatted if text]
        if formatted:
            return formatted
    items: list[tuple[str, str]] = [
        ("entryRef", "入场参考"),
        ("initialStop", "初始止损"),
        ("trailingLine", "移动止盈线"),
        ("targetPrice", "+1R 目标"),
    ]
    levels: list[str] = []
    for key, label in items:
        value = payload.get(key)
        if value is not None:
            levels.append(f"{label} {_number(value)}")
    return levels


def _grid_level_text(level: dict) -> str:
    label = level.get("label") or level.get("name")
    if not label:
        index = level.get("index")
        label = f"第 {int(index) + 1} 档" if isinstance(index, int) else "档位"
    parts = [str(label)]
    if level.get("price") is not None:
        parts.append(_grid_number(level.get("price")))
    if level.get("shares") is not None:
        parts.append(f"{level['shares']} 股")
    return " ".join(parts)


def _grid_number(value: object) -> str:
    """网格后复权价可能不是整分：保留有效小数位，避免把 10.376 四舍五入成 10.38。"""
    if value is None:
        return "—"
    try:
        text = f"{float(value):.4f}".rstrip("0").rstrip(".")
    except (TypeError, ValueError):
        return str(value)
    return text or "0"


def plan_alert_payload(alert: dict) -> dict:
    return {"subject": plan_alert_title(alert), "text": plan_alert_text(alert)}


def _detail(message_name: str | None, text: str | None) -> str | None:
    """投递记录的错误摘要前缀上消息名，才能在日志里看出是哪一条出的问题。"""
    if not message_name:
        return text
    return f"{message_name}：{text}" if text else message_name


# --- 日报消息：按「要不要动手」拆成三条（行业维度 08 号实现票） ------------

# 单条推送的字节预算。ntfy 默认单条上限 4096，留出余量；超出就按段落边界续发。
# 与自建 ntfy 的 `max-message-size` 耦合，调大上限时应改成读配置而不是改这个常量。
MESSAGE_MAX_BYTES = 3800

# 消息名同时是投递记录里 `detail` 的前缀，日志与正文对得上
MESSAGE_ACTION = "行动条"
MESSAGE_WATCH = "观察条"
MESSAGE_MARKET = "市场条"


def report_date(report: dict) -> str:
    return str(report.get("dataDate") or report.get("tradeDate") or "—")


def action_subject(report: dict) -> str:
    return f"{report_date(report)} 收盘日报"


def watch_subject(report: dict) -> str:
    return f"{report_date(report)} 收盘日报 · 均线与自选"


def market_subject(report: dict, count: int | None = None) -> str:
    total = len(_moves(report)) if count is None else count
    return f"{report_date(report)} 收盘日报 · 行业异动（{total} 个）"


def report_messages(report: dict) -> list[dict]:
    """把日报拆成 1–3 条消息（超预算时再加续发条），顺序固定 行动 → 观察 → 市场。

    分组依据是收到消息后要做的动作，不是内容主题：行动条出现即代表今天有事，
    观察条每天必发兼任心跳，市场条与持仓无关、想看才看。成品是唯一出口——
    呈现与切分只在这里拼一次，测试也断言这里，避免第二套渲染路径漂移。
    """
    messages: list[dict] = []
    if (
        (report.get("triggers") or [])
        or (report.get("nearMisses") or [])
        or (report.get("planAlerts") or [])
    ):
        messages += _pack(
            MESSAGE_ACTION, action_subject(report), _header(report), _action_sections(report)
        )

    messages += _pack(
        MESSAGE_WATCH,
        watch_subject(report),
        _header(report, _count_summary(report)),
        _watch_sections(report),
    )

    moves = _moves(report)
    if moves:
        messages += _pack(
            MESSAGE_MARKET,
            market_subject(report, len(moves)),
            _header(report),
            _market_sections(moves),
        )
    return messages


def _count_summary(report: dict) -> str:
    """行动条被跳过时，「今天有没有事」仍要读得到，所以观察条首行给出计数。"""
    plan_alerts = len(report.get("planAlerts") or [])
    triggers = len(report.get("triggers") or [])
    near = len(report.get("nearMisses") or [])
    return f"计划 {plan_alerts} / 触发 {triggers} / 接近 {near}"


def _header(report: dict, extra: str | None = None) -> str:
    line = f"数据日期：{report_date(report)}"
    return f"{line} · {extra}" if extra else line


def _action_sections(report: dict) -> list[list[str]]:
    plan_alerts = report.get("planAlerts") or []
    triggers = report.get("triggers") or []
    near = report.get("nearMisses") or []
    return [
        _plan_alerts_section(plan_alerts),
        [f"触发（{len(triggers)} 条）", *_report_items(triggers)],
        [f"接近阈值（{len(near)} 条）", *_report_items(near)],
    ]


def _plan_alerts_section(items: list[dict]) -> list[str]:
    """行动条顶部的独立计划段：计划提醒不混进规则触发，也不设「接近阈值」段。"""
    title = f"计划提醒（{len(items)} 条）"
    if not items:
        return [title, "- 无"]
    lines = [f"- {_plan_alert_line(item)}" for item in items[:REPORT_MAX_ITEMS]]
    if len(items) > REPORT_MAX_ITEMS:
        lines.append(f"- 另有 {len(items) - REPORT_MAX_ITEMS} 条，见 Web 日报")
    return [title, *lines]


def _plan_alert_line(item: dict) -> str:
    """`入场提醒 · sh.600519 贵州茅台 · 趋势突破 · 触发依据：... · 关键价位 ...（后复权）`。"""
    action = str(item.get("action") or "")
    label = (
        "离场提醒"
        if action == "exit"
        else ("卖出提醒" if action == "sell" else "入场提醒")
    )
    head = f"{item.get('code', '')} {item.get('name') or ''}".strip()
    parts = [label, head]
    template_label = item.get("templateLabel") or item.get("template")
    if template_label:
        parts.append(str(template_label))
    basis = _plan_alert_summary(item)
    if basis:
        parts.append(f"触发依据：{basis}")
    levels = _plan_alert_levels(item)
    if levels:
        suffix = f"（{item['priceBasis']}）" if item.get("priceBasis") else ""
        parts.append(f"关键价位 {' / '.join(levels)}{suffix}")
    as_of = item.get("holdingsAsOf")
    if as_of:
        stale = "（陈旧）" if item.get("holdingsStale") else ""
        parts.append(f"持仓数据截至 {as_of}{stale}")
    return " · ".join(parts)


def _plan_alert_summary(item: dict) -> str:
    summary = str(item.get("summary") or "").strip()
    if summary:
        return summary
    labels = [
        str(condition.get("label") or "")
        for condition in item.get("conditions") or []
        if isinstance(condition, dict)
    ]
    return "；".join(label for label in labels if label)


def _plan_alert_levels(item: dict) -> list[str]:
    grid_levels = [_grid_level_text(level) for level in item.get("levels") or []]
    if grid_levels:
        return grid_levels
    return _plan_levels(item)


def _grid_level_text(level: dict) -> str:
    label = level.get("label") or level.get("name")
    if not label:
        index = level.get("index")
        label = f"第 {int(index) + 1} 档" if isinstance(index, int) else "档位"
    parts = [str(label)]
    if level.get("price") is not None:
        parts.append(_grid_number(level.get("price")))
    if level.get("shares") is not None:
        parts.append(f"{level['shares']} 股")
    return " ".join(parts)


def _watch_sections(report: dict) -> list[list[str]]:
    summary = report.get("watchlistSummary") or {}
    sections = [_ma_section(report.get("maPositions") or {})]
    holding = _holding_plans_section(report.get("holdingPlans") or [])
    if holding:
        sections.append(holding)
    sections.append(_summary_block(summary))
    return sections


def _holding_plans_section(items: list[dict]) -> list[str] | None:
    """观察条的「持有中计划」段：无持有中计划时整段省略，位置在均线到线之后。"""
    if not items:
        return None
    lines = [f"持有中计划（{len(items)} 条）"]
    lines += [f"- {_holding_plan_line(item)}" for item in items[:REPORT_MAX_ITEMS]]
    if len(items) > REPORT_MAX_ITEMS:
        lines.append(f"- 另有 {len(items) - REPORT_MAX_ITEMS} 条，见 Web")
    return lines


def _holding_plan_line(item: dict) -> str:
    head = f"{item.get('code', '')} {item.get('name') or ''}".strip()
    parts = [head, f"入场 {item.get('entryDate') or '—'}"]
    synced = bool(item.get("holdingsSynced"))
    cost = item.get("cost")
    parts.append(f"成本 {_number(cost)}" if synced and cost is not None else "成本 —")
    close = item.get("latestClose")
    if close is None:
        parts.append("最新收盘 —")
    else:
        suffix = f"（{item['priceBasis']}）" if item.get("priceBasis") else ""
        parts.append(f"最新收盘 {_number(close)}{suffix}")
    distances: list[str] = []
    if item.get("stopDistancePct") is not None:
        distances.append(f"距止损 {_signed_pct(item['stopDistancePct'])}")
    if item.get("targetDistancePct") is not None:
        distances.append(f"距止盈 {_signed_pct(item['targetDistancePct'])}")
    if distances:
        parts.append(" / ".join(distances))
    parts.append(
        "已触发离场（待确认）" if item.get("exitTriggered") else "离场条件未触发"
    )
    if not synced:
        parts.append("尚未同步持仓")
    else:
        if item.get("holdingsStale"):
            as_of = item.get("holdingsAsOf")
            parts.append(
                f"持仓数据截至 {as_of}（陈旧）" if as_of else "持仓数据陈旧"
            )
        if not item.get("inSnapshot"):
            parts.append("快照中未找到该持仓")
    return " · ".join(parts)


def _signed_pct(value: object) -> str:
    try:
        return f"{float(value):+.2f}%"
    except (TypeError, ValueError):
        return str(value)


def _summary_block(summary: dict) -> list[str]:
    lines = [
        f"自选涨跌（{summary.get('total', 0)} 只）",
        f"涨 {summary.get('up', 0)} / 跌 {summary.get('down', 0)} / 平 {summary.get('flat', 0)}",
    ]
    if summary.get("suspended"):
        lines.append(f"其中停牌 {summary['suspended']} 只")
    return lines


def _moves(report: dict) -> list[dict]:
    block = report.get("industryMoves") or {}
    if block.get("unavailable"):
        return []
    return [item for item in block.get("items") or [] if item.get("pct") is not None]


def _market_sections(items: list[dict]) -> list[list[str]]:
    return [[f"行业异动（{len(items)} 个）", *(_move_line(item) for item in items)]]


def _move_line(item: dict) -> str:
    return (
        f"- {item.get('name') or ''} {float(item['pct']):+.2f}%，"
        f"上涨 {item.get('upCount', 0)}/{item.get('sampleCount', 0)}"
    )


def _render(header: str, blocks: list[list[str]]) -> str:
    return "\n\n".join([header, *("\n".join(block) for block in blocks)])


def _bytes(text: str) -> int:
    return len(text.encode("utf-8"))


def _pack(
    message_name: str,
    subject: str,
    header: str,
    blocks: list[list[str]],
    *,
    limit: int = MESSAGE_MAX_BYTES,
) -> list[dict]:
    """按字节预算切成若干条；除第一条外主题加「（续）」，正文仍以数据日期开头。

    段标题里的计数是**当日总量**，续发条沿用同一个数：它是「今天一共 20 条触发，
    这是后半截」的意思，不按每片重算条数——重算会让「触发（20 条）」变成「触发（9 条）」，
    读起来像是当天只有 9 条。
    """
    if not blocks:
        return []
    return [
        {
            "name": message_name if index == 0 else f"{message_name}（续）",
            "subject": subject if index == 0 else f"{subject}（续）",
            "text": _render(header, chunk),
        }
        for index, chunk in enumerate(_chunk(header, blocks, limit))
    ]


def _chunk(header: str, blocks: list[list[str]], limit: int) -> list[list[list[str]]]:
    """整条放得下就一条；放不下按段落边界切，一段都放不下才进 `_split_block`。"""
    chunks: list[list[list[str]]] = []
    pending: list[list[str]] = []

    def fits(block: list[str]) -> bool:
        return _bytes(_render(header, [*pending, block])) <= limit

    for block in blocks:
        if fits(block):
            pending.append(block)
            continue
        if pending:
            chunks.append(pending)
            pending = []
        for part in _split_block(block, header, limit):
            if pending and not fits(part):
                chunks.append(pending)
                pending = []
            pending.append(part)
    if pending:
        chunks.append(pending)
    return chunks or [[]]


def _split_block(block: list[str], header: str, limit: int) -> list[list[str]]:
    """单段自身超限：先在行边界对半切，切到只剩一行才按字符切（永不切出半个汉字）。"""
    if _bytes(_render(header, [block])) <= limit:
        return [block]

    if len(block) == 1:  # 没有段标题的裸行：预算要扣掉头部与分隔空行
        budget = limit - _bytes(_render(header, [])) - 1
        return [[piece] for piece in _char_chunks(block[0], budget)]

    title, lines = block[0], block[1:]
    if len(lines) == 1:
        budget = limit - _bytes(_render(header, [[title]])) - 1
        return [[title, piece] for piece in _char_chunks(lines[0], budget)]

    half = len(lines) // 2
    return [
        *_split_block([title, *lines[:half]], header, limit),
        *_split_block([title, *lines[half:]], header, limit),
    ]


def _char_chunks(text: str, budget: int) -> list[str]:
    """按字符累计切分，保证每片都落在完整字符之间。"""
    budget = max(budget, 1)
    chunks: list[str] = []
    current: list[str] = []
    size = 0
    for char in text:
        width = len(char.encode("utf-8"))
        if current and size + width > budget:
            chunks.append("".join(current))
            current, size = [], 0
        current.append(char)
        size += width
    if current:
        chunks.append("".join(current))
    return chunks


REPORT_MAX_ITEMS = 20

# 触及四态的方向词：不写笼统的「触及」，也不暗示能还原盘中先后顺序（日线只有 OHLC）
TOUCH_LABELS = {
    "cross_up": "上穿",
    "cross_down": "下穿",
    "touch_up": "上探未过",
    "touch_down": "下探回升",
}


def _report_items(items: list[dict]) -> list[str]:
    if not items:
        return ["- 无"]
    lines = [f"- {_trigger_line(item)}" for item in items[:REPORT_MAX_ITEMS]]
    if len(items) > REPORT_MAX_ITEMS:
        lines.append(f"- 另有 {len(items) - REPORT_MAX_ITEMS} 条，见 Web 日报")
    return lines


def _ma_section(block: dict) -> list[str]:
    """「均线到线」段落：标题 + 正文。

    数据不可用与「今日无到线」必须分开说：前者是算不出来，后者是算过了一条都没有。
    把前者写成后者等于对用户撒谎——用户据此判断的是「手上这几只今天真的没碰到线」。
    """
    if block.get("unavailable"):
        return ["均线到线（数据不可用）", "- 均线数据不可用，本次日报未能计算到线"]
    items = block.get("items") or []
    return [f"均线到线（{len(items)} 条）", *_ma_lines(items)]


def _ma_lines(items: list[dict]) -> list[str]:
    """「均线到线」段落：每只票一行，上限与「触发 / 接近阈值」两段一致。"""
    if not items:
        # 无到线不是数据缺失，不能用「暂无数据」——那会被读成投递失败
        return ["- 今日无到线"]
    lines = [f"- {_ma_line(item)}" for item in items[:REPORT_MAX_ITEMS]]
    if len(items) > REPORT_MAX_ITEMS:
        lines.append(f"- 另有 {len(items) - REPORT_MAX_ITEMS} 条，见 Web")
    return lines


def _ma_line(item: dict) -> str:
    """`sh.600000 浦发银行 · MA20 下探回升，收盘 +0.8%（连续 3 天在上方）`。

    同一标的的多条均线并成一段（`MA5、MA20 下探回升`）；方向不同则各自成段，
    均线名按窗口从小到大排。
    """
    touches = sorted(
        (touch for touch in item.get("touches") or [] if touch.get("touchType") in TOUCH_LABELS),
        key=lambda touch: touch.get("window") or 0,
    )
    head = f"{item.get('code', '')} {item.get('name') or ''}".strip()
    if not touches:
        return head

    groups: list[tuple[str, list[str]]] = []
    for touch in touches:
        label = TOUCH_LABELS[str(touch["touchType"])]
        name = f"MA{touch.get('window')}"
        if groups and groups[-1][0] == label:
            groups[-1][1].append(name)
        else:
            groups.append((label, [name]))
    body = "、".join(f"{'、'.join(names)} {label}" for label, names in groups)
    return f"{head} · {body}{_ma_detail(touches[0])}"


def _ma_detail(touch: dict) -> str:
    """紧跟方向词的收盘偏离与连续同侧天数；缺数时宁可不说，也不给 0。"""
    deviation = touch.get("deviationPct")
    if deviation is None:
        return ""
    detail = f"，收盘 {float(deviation):+.2f}%"
    streak = touch.get("streakDays")
    if streak:
        side = "上方" if touch.get("closeSide") == "above" else "下方"
        detail += f"（连续 {int(streak)} 天在{side}）"
    return detail


def _trigger_line(item: dict) -> str:
    head = f"{item.get('code', '')} {item.get('name') or ''}".strip()
    return f"{head} · {item.get('ruleName') or ''} · {_metric_line(item)}"


def post_ntfy(config: notify_store.NotificationConfig, payload: dict) -> None:
    """出站 HTTP 推送。超时必须短：一次网络抖动不能拖死整个求值请求。"""
    topic = urllib.parse.quote(str(config.ntfy_topic or ""), safe="")
    url = f"{config.ntfy_server.rstrip('/')}/{topic}"
    request = urllib.request.Request(url, data=payload["text"].encode("utf-8"), method="POST")
    request.add_header("User-Agent", NTFY_USER_AGENT)
    if config.ntfy_token:
        request.add_header("Authorization", f"Bearer {config.ntfy_token}")
    # 标题不放进 HTTP 头：头部按 latin-1 编码，中文会乱码；正文本身已自足
    with urllib.request.urlopen(request, timeout=NTFY_TIMEOUT) as response:
        status = getattr(response, "status", 200)
        if not 200 <= status < 300:
            raise RuntimeError(f"ntfy 返回 HTTP {status}")


def send_email(config: notify_store.NotificationConfig, payload: dict) -> None:
    message = EmailMessage()
    message["Subject"] = payload["subject"]
    message["From"] = config.smtp_user or str(config.email_to)
    message["To"] = str(config.email_to)
    message.set_content(payload["text"])

    with smtplib.SMTP(
        str(config.smtp_host), int(config.smtp_port or 25), timeout=SMTP_TIMEOUT
    ) as smtp:
        if config.smtp_starttls:
            smtp.starttls()
        if config.smtp_user and config.smtp_password:
            smtp.login(config.smtp_user, config.smtp_password)
        smtp.send_message(message)
