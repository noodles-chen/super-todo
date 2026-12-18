import asyncio
import hashlib
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote, urljoin, urlparse
from zoneinfo import ZoneInfo

import httpx

from ..models import Task

WEIXIN_LOCAL_SERVICE_URL = "http://127.0.0.1:18911"
BEIJING = ZoneInfo("Asia/Shanghai")


def normalize_weixin_service_url(config: dict[str, Any]) -> str:
    service_url = str(config.get("service_url") or WEIXIN_LOCAL_SERVICE_URL).strip().rstrip("/")
    parsed = urlparse(service_url)
    if parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "localhost"}:
        raise ValueError("微信通知服务必须是本机 HTTP 地址")
    if not parsed.port:
        raise ValueError("微信通知服务地址必须包含端口")
    return service_url


def normalize_weixin_config(config: dict[str, Any]) -> dict[str, Any]:
    service_url = normalize_weixin_service_url(config)
    raw_session_keys = config.get("session_keys")
    if not isinstance(raw_session_keys, list):
        raise ValueError("请选择至少一个微信会话")
    session_keys = list(dict.fromkeys(str(value).strip() for value in raw_session_keys))
    if not session_keys or any(not key for key in session_keys):
        raise ValueError("请选择至少一个微信会话")
    if any(
        len(key) > 100 or not all(character.isalnum() or character in "_-" for character in key)
        for key in session_keys
    ):
        raise ValueError("微信会话标识格式无效")
    return {"service_url": service_url, "session_keys": session_keys}


def format_weixin_task_message(task: Task, reminder_kind: str | None = None) -> str:
    heading = {
        "created": "Super Todo · Alpha123 创建提醒",
        "points_updated": "Super Todo · Alpha123 积分更新提醒",
        "time_updated": "Super Todo · Alpha123 时间更新提醒",
        "points_time_updated": "Super Todo · Alpha123 积分与时间更新提醒",
        "event_soon": "Super Todo · Alpha123 20 分钟提醒",
        "event_5m": "Super Todo · Alpha123 5 分钟提醒",
    }.get(reminder_kind, "Super Todo · Alpha123")
    parts = [heading, task.title]
    if task.body.strip():
        parts.append(task.body.strip())
    if task.external_url and task.external_url not in task.body:
        parts.append(f"详情：{task.external_url}")
    return "\n".join(parts)


def format_alpha123_sell_message(task: Task, alert: dict[str, Any]) -> str:
    token = alert.get("token") or "UNKNOWN"
    name = alert.get("name") or "未知项目"
    parts = ["Super Todo · Alpha123 价格卖出提醒", f"币种：{name}（{token}）"]
    if alert.get("baseline_price"):
        parts.append(f"基准价（空投后 3 分钟）：{alert['baseline_price']}")
    if alert.get("current_price"):
        parts.append(f"最新价：{alert['current_price']}")
    observed_at = alert.get("price_observed_at")
    if observed_at:
        try:
            parsed = datetime.fromisoformat(str(observed_at))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=UTC)
            price_time = parsed.astimezone(BEIJING).strftime("%Y-%m-%d %H:%M:%S")
        except ValueError:
            price_time = str(observed_at)
        parts.append(f"价格获取时间：{price_time}（北京时间）")
    if alert.get("highest_price") and any(
        stage.get("id") == "drawdown_20_10" for stage in alert.get("stages") or []
    ):
        parts.append(f"上涨 80% 后最高价：{alert['highest_price']}")
    for stage in alert.get("stages") or []:
        target = f"（触发价 {stage['target_price']}）" if stage.get("target_price") else ""
        parts.append(f"触发条件：{stage.get('reason') or stage.get('id')}{target}")
    sell_line = f"建议卖出：{alert.get('sell_percent')}%"
    if alert.get("sell_amount"):
        sell_line += f"，约 {alert['sell_amount']} {token}"
    parts.append(sell_line)
    parts.append(f"本次提醒后计划剩余：{alert.get('remaining_percent', 0)}%")
    parts.append("价格来源：Alpha123")
    if task.external_url:
        parts.append(f"详情：{task.external_url}")
    return "\n".join(parts)


class WeixinLocalClient:
    def _client(self, timeout: float) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=timeout)

    async def _linked_sessions(
        self, client: httpx.AsyncClient, service_url: str
    ) -> list[dict[str, Any]]:
        response = await client.get(f"{service_url}/api/linked-sessions")
        response.raise_for_status()
        payload = response.json()
        sessions = payload.get("sessions")
        if not payload.get("ok") or not isinstance(sessions, list):
            raise ValueError("微信会话列表响应无效")
        return sessions

    def _send_url(
        self,
        service_url: str,
        raw_session_key: str,
        linked_session: dict[str, Any] | None,
    ) -> str:
        session_key = quote(raw_session_key, safe="")
        fallback = f"{service_url}/api/sessions/{session_key}/send"
        raw_send_url = linked_session.get("send_url") if linked_session else None
        if not raw_send_url:
            return fallback
        send_url = urljoin(f"{service_url}/", str(raw_send_url))
        service = urlparse(service_url)
        target = urlparse(send_url)
        if (
            target.scheme != service.scheme
            or target.hostname != service.hostname
            or target.port != service.port
        ):
            raise ValueError(f"微信会话 {raw_session_key} 的发送地址不是本机服务地址")
        return send_url

    async def list_sessions(self, config: dict[str, Any]) -> list[dict[str, Any]]:
        service_url = normalize_weixin_service_url(config)
        async with self._client(5) as client:
            return await self._linked_sessions(client, service_url)

    async def test_connection(self, config: dict[str, Any]) -> dict[str, Any]:
        normalized = normalize_weixin_config(config)
        identities = []
        async with self._client(5) as client:
            linked_sessions = {
                str(session.get("session_key")): session
                for session in await self._linked_sessions(client, normalized["service_url"])
                if session.get("session_key")
            }
            for raw_session_key in normalized["session_keys"]:
                linked_session = linked_sessions.get(raw_session_key)
                if linked_session and linked_session.get("type") == "group_outreach":
                    if not linked_session.get("connected") or not linked_session.get("can_send"):
                        raise ValueError(f"微信会话 {raw_session_key} 当前不可发送")
                    identities.append(
                        {
                            "session_key": raw_session_key,
                            "remark": linked_session.get("remark"),
                            "message_count": linked_session.get("message_count", 0),
                        }
                    )
                    continue
                session_key = quote(raw_session_key, safe="")
                response = await client.get(
                    f"{normalized['service_url']}/api/sessions/{session_key}"
                )
                response.raise_for_status()
                payload = response.json()
                if not payload.get("connected"):
                    raise ValueError(f"微信会话 {raw_session_key} 尚未扫码连接")
                if not payload.get("monitor_running"):
                    raise ValueError(f"微信会话 {raw_session_key} 的消息轮询未运行")
                identities.append(
                    {
                        "session_key": raw_session_key,
                        "remark": payload.get("remark"),
                        "message_count": payload.get("message_count", 0),
                    }
                )
        return {"connected": True, "sessions": identities}

    async def send_text(self, config: dict[str, Any], text: str) -> dict[str, Any]:
        normalized = normalize_weixin_config(config)
        deliveries = []
        failures = []
        async with self._client(15) as client:
            linked_sessions = {
                str(session.get("session_key")): session
                for session in await self._linked_sessions(client, normalized["service_url"])
                if session.get("session_key")
            }
            for raw_session_key in normalized["session_keys"]:
                try:
                    send_url = self._send_url(
                        normalized["service_url"],
                        raw_session_key,
                        linked_sessions.get(raw_session_key),
                    )
                    response = await client.post(
                        send_url,
                        json={"text": text},
                    )
                    try:
                        payload = response.json()
                    except ValueError:
                        payload = {}
                    if response.is_error or not payload.get("ok"):
                        detail = payload.get("error") or (
                            f"HTTP {response.status_code} {response.reason_phrase}"
                        )
                        failures.append(
                            {
                                "session_key": raw_session_key,
                                "code": payload.get("code"),
                                "error": str(detail),
                            }
                        )
                        continue
                    deliveries.append(
                        {
                            "session_key": raw_session_key,
                            "record": payload.get("record"),
                        }
                    )
                except Exception as exc:
                    failures.append(
                        {
                            "session_key": raw_session_key,
                            "code": None,
                            "error": str(exc),
                        }
                    )
        return {
            "ok": not failures,
            "deliveries": deliveries,
            "failures": failures,
        }

    async def send_task(
        self,
        config: dict[str, Any],
        task: Task,
        *,
        reminder_kind: str | None = None,
    ) -> dict[str, Any]:
        text = format_weixin_task_message(task, reminder_kind)
        group_key = "group-outreach-current"
        if (
            reminder_kind != "event_5m" or task.source_type != "alpha123"
            or group_key not in (config.get("session_keys") or [])
        ):
            return await self.send_text(config, text)

        normalized = normalize_weixin_config(config)
        other_keys = [key for key in normalized["session_keys"] if key != group_key]
        result = (
            await self.send_text({**normalized, "session_keys": other_keys}, text)
            if other_keys else {"ok": True, "deliveries": [], "failures": []}
        )
        try:
            record = await self._send_alpha_followup(normalized["service_url"], task, text)
            result["deliveries"].append({"session_key": group_key, "record": record})
        except Exception as exc:
            result["failures"].append({"session_key": group_key, "code": None, "error": str(exc)})
        result["ok"] = not result["failures"]
        return result

    async def _send_alpha_followup(self, service_url: str, task: Task, text: str) -> dict[str, Any]:
        if not task.id or task.start_at is None:
            raise ValueError("Alpha 最后提醒缺少活动 ID 或开始时间")
        event_key = f"{task.id}:{task.start_at.isoformat()}"
        request_id = "alpha5-" + hashlib.sha256(event_key.encode()).hexdigest()[:40]
        event_at = task.start_at
        if event_at.tzinfo is None:
            event_at = event_at.replace(tzinfo=UTC)
        expires_at = event_at.astimezone(UTC).isoformat()
        endpoint = f"{service_url}/api/group-outreach/alpha-notifications"
        status_url = f"{endpoint}/{request_id}"
        try:
            async with asyncio.timeout(25), self._client(20) as client:
                # Recover the existing task even if the upstream title/body changed on retry.
                response = await client.get(status_url)
                attempted_start = response.status_code == 404
                if response.status_code == 404:
                    response = await client.post(
                        endpoint, json={
                            "request_id": request_id, "text": text, "expires_at": expires_at,
                        },
                    )
                while True:
                    response.raise_for_status()
                    payload = response.json()
                    record = payload.get("record") or {}
                    if not payload.get("ok") or record.get("request_id") != request_id:
                        raise ValueError(payload.get("error") or "Alpha 通知服务响应无效")
                    # 202 queued is not evidence that the group message was submitted or visible.
                    if record.get("sent_at") and record.get("confirmed_at"):
                        return record
                    if (
                        not attempted_start and record.get("status") == "failed"
                        and record.get("retryable") is True
                    ):
                        # One safe preflight retry per scheduler tick, with the original text/ID.
                        attempted_start = True
                        response = await client.post(endpoint, json={
                            "request_id": request_id,
                            "text": (record.get("request") or {}).get("text") or text,
                            "expires_at": expires_at,
                        })
                        continue
                    if record.get("status") in {
                        "failed", "unknown", "needs_attention", "completed",
                    }:
                        raise ValueError(
                            record.get("error") or "Alpha 通知气泡未确认，未启动语音后续"
                        )
                    await asyncio.sleep(0.25)
                    response = await client.get(status_url)
        except TimeoutError as exc:
            raise ValueError("等待 Alpha 通知发送确认超时；后续重试使用同一活动 ID") from exc
