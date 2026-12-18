import asyncio
import json
import os
import shutil
from pathlib import Path
from typing import Any


class CodexAppServerError(RuntimeError):
    pass


class CodexAppServerClient:
    """Run one ephemeral, read-only Codex turn through the local app-server."""

    REASONING_EFFORT = "low"

    def __init__(self, *, timeout_seconds: int = 180) -> None:
        self.timeout_seconds = timeout_seconds

    @staticmethod
    def executable() -> str:
        executable = shutil.which("codex")
        if executable:
            return executable
        fallback = Path.home() / ".local" / "bin" / "codex"
        if fallback.exists():
            return str(fallback)
        raise CodexAppServerError("未找到 codex 命令，请先安装并登录 Codex Desktop")

    @classmethod
    def app_server_command(cls) -> list[str]:
        return [
            cls.executable(),
            "app-server",
            "-c",
            f'model_reasoning_effort="{cls.REASONING_EFFORT}"',
        ]

    @staticmethod
    def thread_start_params(cwd: Path) -> dict[str, Any]:
        return {
            "cwd": str(cwd),
            "approvalPolicy": "never",
            "sandbox": "read-only",
            "threadSource": "user",
            "ephemeral": True,
        }

    @staticmethod
    def _is_safe_slack_read(request: dict[str, Any]) -> bool:
        params = request.get("params", {})
        metadata = params.get("_meta", {})
        title = str(metadata.get("tool_title", ""))
        return (
            params.get("serverName") == "codex_apps"
            and metadata.get("codex_approval_kind") == "mcp_tool_call"
            and metadata.get("connector_name") == "Slack"
            and any(
                title.startswith(prefix)
                for prefix in ("slack_search", "slack_read", "slack_fetch", "slack_get")
            )
            and not any(word in title for word in ("send", "write", "join", "leave", "delete"))
        )

    async def run(self, prompt: str, *, cwd: Path) -> str:
        command = self.app_server_command()
        executable = Path(command[0]).resolve()
        command[0] = str(executable)
        environment = os.environ.copy()
        environment["PATH"] = str(executable.parent) + os.pathsep + environment.get("PATH", "")
        process = await asyncio.create_subprocess_exec(
            *command,
            cwd=str(cwd),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=16 * 1024 * 1024,
            env=environment,
        )
        if process.stdin is None or process.stdout is None or process.stderr is None:
            raise CodexAppServerError("无法建立 Codex app-server 通信管道")

        stderr_task = asyncio.create_task(process.stderr.read())

        async def send(payload: dict[str, Any]) -> None:
            process.stdin.write(
                json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode() + b"\n"
            )
            await process.stdin.drain()

        async def converse() -> str:
            await send(
                {
                    "method": "initialize",
                    "id": 0,
                    "params": {
                        "clientInfo": {
                            "name": "super_todo",
                            "title": "Super Todo",
                            "version": "0.2.0",
                        },
                        "capabilities": {"experimentalApi": True},
                    },
                }
            )
            await send({"method": "initialized", "params": {}})
            await send(
                {
                    "method": "app/list",
                    "id": 3,
                    "params": {"limit": 100},
                }
            )

            answer = ""
            turn_started = False
            slack_app = None
            while True:
                line = await process.stdout.readline()
                if not line:
                    raise CodexAppServerError("Codex app-server 意外退出")
                try:
                    message = json.loads(line)
                except json.JSONDecodeError:
                    continue

                if message.get("method") == "mcpServer/elicitation/request":
                    accepted = self._is_safe_slack_read(message)
                    result: dict[str, Any] = {"action": "accept" if accepted else "decline"}
                    if accepted:
                        result["content"] = {}
                    await send({"id": message.get("id"), "result": result})
                    continue

                if error := message.get("error"):
                    raise CodexAppServerError(str(error.get("message", "Codex 请求失败")))

                if message.get("id") == 3:
                    result = message.get("result", {})
                    slack_app = next(
                        (
                            app
                            for app in result.get("data", [])
                            if app.get("name", "").lower() == "slack"
                            and app.get("isAccessible")
                            and app.get("isEnabled")
                        ),
                        None,
                    )
                    if not slack_app:
                        if cursor := result.get("nextCursor"):
                            await send(
                                {
                                    "method": "app/list",
                                    "id": 3,
                                    "params": {"limit": 100, "cursor": cursor},
                                }
                            )
                            continue
                        raise CodexAppServerError("Slack Connector 不可用或未启用，扫描未执行")
                    await send(
                        {"method": "thread/start", "id": 1, "params": self.thread_start_params(cwd)}
                    )
                    continue

                if message.get("id") == 1 and not turn_started:
                    thread = message.get("result", {}).get("thread", {})
                    thread_id = thread.get("id")
                    if not thread_id:
                        raise CodexAppServerError("Codex 未返回任务 ID")
                    await send(
                        {
                            "method": "turn/start",
                            "id": 2,
                            "params": {
                                "threadId": thread_id,
                                "input": [
                                    {"type": "text", "text": "$slack\n" + prompt},
                                    {
                                        "type": "mention",
                                        "name": "Slack",
                                        "path": "app://" + slack_app["id"],
                                    },
                                ],
                            },
                        }
                    )
                    turn_started = True
                    continue

                method = message.get("method")
                params = message.get("params", {})
                if method == "item/completed":
                    item = params.get("item", {})
                    if item.get("type") == "agentMessage":
                        answer = str(item.get("text", ""))
                elif method == "turn/completed":
                    turn = params.get("turn", {})
                    if turn.get("status") != "completed":
                        error = turn.get("error", {})
                        raise CodexAppServerError(
                            str(error.get("message", f"Codex 扫描状态：{turn.get('status')}"))
                        )
                    if not answer.strip():
                        raise CodexAppServerError("Codex 未返回扫描结果")
                    return answer

        try:
            return await asyncio.wait_for(converse(), timeout=self.timeout_seconds)
        except TimeoutError as exc:
            raise CodexAppServerError(f"Codex 扫描超过 {self.timeout_seconds} 秒，已终止") from exc
        finally:
            if process.stdin and not process.stdin.is_closing():
                process.stdin.close()
            if process.returncode is None:
                process.terminate()
            try:
                await asyncio.wait_for(process.wait(), timeout=5)
            except TimeoutError:
                process.kill()
                await process.wait()
            stderr = (await stderr_task).decode(errors="replace").strip()
            if process.returncode not in (0, -15) and stderr:
                # The active exception remains authoritative; stderr is intentionally not logged.
                pass
