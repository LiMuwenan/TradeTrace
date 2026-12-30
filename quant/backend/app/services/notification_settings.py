# -*- coding: utf-8 -*-
"""通知设置：配置读写、测试通知、投递记录（08 号票）。

设置在库里（ADR 0009），所以这里既不是配置加载也不是纯查询，而是「用户可改的配置」。
密码类字段读取时不回显，写入时缺省表示不修改、空串表示清空。
"""
from __future__ import annotations

from app.config import Settings
from app.services.notify import AlertNotifier, build_test_alert
from app.storage import notify_store
from app.storage.meta_db import connect, now_iso

# 前端 camelCase → 库字段（dailyLimit / limitEnabled 已随 ADR 0024 废弃，不再映射）
FIELD_MAP = {
    "ntfyServer": "ntfy_server",
    "ntfyTopic": "ntfy_topic",
    "ntfyToken": "ntfy_token",
    "emailTo": "email_to",
    "smtpHost": "smtp_host",
    "smtpPort": "smtp_port",
    "smtpUser": "smtp_user",
    "smtpPassword": "smtp_password",
    "smtpStarttls": "smtp_starttls",
}

STRING_FIELDS = ("ntfy_server", "ntfy_topic", "ntfy_token", "email_to", "smtp_host", "smtp_user", "smtp_password")


class NotifyConfigError(ValueError):
    """配置非法，消息面向用户，可直接展示。"""


def read_config(settings: Settings) -> dict:
    """当前配置（凭据脱敏）+ 当日用量。"""
    conn = connect(settings.meta_dir, settings.timezone)
    try:
        config = notify_store.load_config(conn)
        usage = _usage(conn, settings, config)
    finally:
        conn.close()
    return _public(config, usage)


def update_config(settings: Settings, updates: dict) -> dict:
    """保存配置。`updates` 的键是 camelCase，只处理传入的字段。"""
    normalized = _normalize_updates(updates)
    _validate(normalized)

    conn = connect(settings.meta_dir, settings.timezone)
    try:
        config = notify_store.save_config(conn, normalized, timezone=settings.timezone)
        usage = _usage(conn, settings, config)
    finally:
        conn.close()
    return _public(config, usage)


def test_notification(settings: Settings) -> dict:
    """发一条测试通知，返回实际走的通道与错误摘要（直接投递，不写预警投递日志）。"""
    notifier = AlertNotifier(settings)
    if not notifier.configured:
        return {"ok": False, "channel": None, "error": "尚未配置任何通知通道"}
    outcome = notifier.send_test(build_test_alert(settings))
    return {"ok": outcome.ok, "channel": outcome.channel, "error": outcome.error}


def read_logs(
    settings: Settings, *, trade_date: str | None = None, page: int = 1, page_size: int = 20
) -> dict:
    conn = connect(settings.meta_dir, settings.timezone)
    try:
        rows, total = notify_store.list_logs(
            conn, trade_date=trade_date, page=page, page_size=page_size
        )
    finally:
        conn.close()
    items = [
        {
            "id": int(row["id"]),
            "eventId": None if row["event_id"] is None else int(row["event_id"]),
            "code": row["code"],
            "ruleName": row["rule_name"],
            "tradeDate": row["trade_date"],
            "channel": row["channel"],
            "result": row["result"],
            "detail": row["detail"],
            "attemptedAt": row["attempted_at"],
        }
        for row in rows
    ]
    return {"items": items, "total": total, "page": page, "pageSize": page_size}


def _normalize_updates(updates: dict) -> dict:
    """camelCase → 库字段。字符串空串表示清空，数字与布尔缺省表示不修改。"""
    normalized: dict[str, object] = {}
    for camel, value in updates.items():
        field = FIELD_MAP.get(camel)
        if field is None:
            continue
        if field in STRING_FIELDS:
            text = "" if value is None else str(value).strip()
            if field == "ntfy_server" and not text:
                # 服务地址没有「清空」语义，留空即恢复默认，避免落 None 后拼 URL 报错
                normalized[field] = notify_store.DEFAULT_NTFY_SERVER
                continue
            normalized[field] = text or None
        elif value is not None:
            normalized[field] = value
    return normalized


def _validate(updates: dict) -> None:
    server = updates.get("ntfy_server")
    if server is not None and not str(server).startswith(("http://", "https://")):
        raise NotifyConfigError("ntfy 服务地址需以 http:// 或 https:// 开头")

    email_to = updates.get("email_to")
    if email_to is not None and "@" not in str(email_to):
        raise NotifyConfigError(f"收件邮箱不合法：{email_to}")

    port = updates.get("smtp_port")
    if port is not None and not 1 <= int(port) <= 65535:
        raise NotifyConfigError(f"SMTP 端口非法：{port}，应在 1-65535 之间")



def _usage(conn, settings: Settings, config: notify_store.NotificationConfig) -> dict:
    """投递概览用量。按交易日统计，展示的是最近有投递记录的交易日而不是自然日。"""
    trade_date = notify_store.latest_attempt_date(conn) or now_iso(settings.timezone)[:10]
    return {
        "date": trade_date,
        "attempted": len(notify_store.attempted_ids(conn, trade_date)),
    }


def _public(config: notify_store.NotificationConfig, usage: dict) -> dict:
    return {
        "ntfyServer": config.ntfy_server,
        "ntfyTopic": config.ntfy_topic,
        "ntfyTokenConfigured": bool(config.ntfy_token),
        "emailTo": config.email_to,
        "smtpHost": config.smtp_host,
        "smtpPort": config.smtp_port,
        "smtpUser": config.smtp_user,
        "smtpPasswordConfigured": bool(config.smtp_password),
        "smtpStarttls": config.smtp_starttls,
        "configured": config.configured,
        "ntfyReady": config.ntfy_ready,
        "emailReady": config.email_ready,
        "updatedAt": config.updated_at,
        "usage": usage,
    }
