"""Validate the scanner's reported search coverage before advancing its cursor."""

import json
import logging
import re
from datetime import UTC, datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

AUDIT_PATH = Path(__file__).resolve().parents[3] / "logs" / "slack-scans.jsonl"


class SlackSearchReport(BaseModel):
    scope: Literal["direct", "mentions", "direct_empty_check", "mentions_empty_check"]
    query: str = Field(max_length=80)
    channel_types: Literal["im,mpim", "public_channel,private_channel"]
    after: str = Field(pattern=r"^\d{1,20}$")
    before: str = Field(pattern=r"^\d{1,20}$")
    pages: int = Field(ge=1, strict=True)
    exhausted: Literal[True]
    message_count: int = Field(ge=0, strict=True)


def unix_seconds(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return str(int(value.timestamp()))


def validate_slack_user_id(user_id: str) -> str:
    if not re.fullmatch(r"[UW][A-Z0-9]{8,}", user_id):
        raise ValueError("请配置 SUPER_TODO_SLACK_USER_ID 为已确认的当前 Slack 用户 ID")
    return user_id


def validate_search_reports(
    reports: list[SlackSearchReport],
    scan_from: datetime,
    scan_to: datetime,
    candidate_count: int,
    user_id: str,
) -> None:
    user_id = validate_slack_user_id(user_id)
    expected = {
        "direct": ("", "im,mpim"),
        "mentions": (f"<@{user_id}>", "public_channel,private_channel"),
        "direct_empty_check": ("to:me", "im,mpim"),
        "mentions_empty_check": (user_id, "public_channel,private_channel"),
    }
    by_scope = {}
    for report in reports:
        if report.scope in by_scope:
            raise ValueError("Slack 搜索记录重复")
        if (report.query, report.channel_types) != expected[report.scope]:
            raise ValueError("Slack 搜索条件不符合扫描约定")
        if (report.after, report.before) != (unix_seconds(scan_from), unix_seconds(scan_to)):
            raise ValueError("Slack 搜索时间范围不符合扫描窗口")
        by_scope[report.scope] = report
    if not {"direct", "mentions"} <= by_scope.keys():
        raise ValueError("Slack 搜索记录缺少私聊或频道覆盖")
    if by_scope["direct"].message_count == 0 and "direct_empty_check" not in by_scope:
        raise ValueError("Slack 私聊空结果尚未复核")
    if by_scope["mentions"].message_count == 0 and "mentions_empty_check" not in by_scope:
        raise ValueError("Slack 频道 @ 消息空结果尚未复核")
    if candidate_count > sum(report.message_count for report in reports):
        raise ValueError("Slack 候选数量超过搜索消息数量")


def record_scan_audit(
    scan_from: datetime,
    scan_to: datetime,
    reports: list[SlackSearchReport],
    candidate_count: int,
    *,
    accepted: bool,
) -> None:
    # Keep only bounded query metadata, never message bodies, titles or model prose.
    AUDIT_PATH.parent.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(AUDIT_PATH, maxBytes=1_000_000, backupCount=3, encoding="utf-8")
    record = {
        "recorded_at": datetime.now(UTC).isoformat(),
        "after": unix_seconds(scan_from),
        "before": unix_seconds(scan_to),
        "accepted": accepted,
        "candidate_count": candidate_count,
        "reported_searches": [report.model_dump() for report in reports],
    }
    try:
        handler.emit(logging.LogRecord(__name__, logging.INFO, "", 0, json.dumps(record), (), None))
    finally:
        handler.close()
