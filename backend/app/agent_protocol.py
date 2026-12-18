"""JSON-RPC transport. Owns no task policy and never creates fallback sessions."""

import asyncio
import json
import os
from pathlib import Path
from typing import Any

from .connectors.codex_client import CodexAppServerClient


class CodexConnection:
    def __init__(self, on_event):
        self.on_event = on_event
        self.process = None
        self.reader = None
        self.stderr = None
        self.pending: dict[int, asyncio.Future] = {}
        self.sequence = 0
        self.closed = asyncio.Event()

    async def open(self):
        executable = Path(CodexAppServerClient.executable()).resolve()
        environment = os.environ.copy()
        environment["PATH"] = str(executable.parent) + os.pathsep + environment.get("PATH", "")
        self.process = await asyncio.create_subprocess_exec(
            str(executable),
            "app-server",
            "--stdio",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=16 * 1024 * 1024,
            env=environment,
        )
        self.reader = asyncio.create_task(self._read())
        self.stderr = asyncio.create_task(self._drain_stderr())
        await self.call(
            "initialize",
            {
                "clientInfo": {"name": "super_todo_board", "version": "1.0.0"},
                "capabilities": {"experimentalApi": True},
            },
        )
        await self.send({"method": "initialized"})

    async def _drain_stderr(self):
        while await self.process.stderr.read(8192):
            pass  # Drain, never expose connector credentials in raw stderr.

    async def send(self, payload):
        if not self.process or self.process.returncode is not None:
            raise RuntimeError("Codex 连接已关闭")
        self.process.stdin.write((json.dumps(payload, ensure_ascii=False) + "\n").encode())
        await self.process.stdin.drain()

    async def call(self, method: str, params: dict[str, Any], timeout=90):
        self.sequence += 1
        request_id = self.sequence
        future = asyncio.get_running_loop().create_future()
        self.pending[request_id] = future
        try:
            await self.send({"id": request_id, "method": method, "params": params})
            return await asyncio.wait_for(future, timeout)
        finally:
            self.pending.pop(request_id, None)

    async def _read(self):
        try:
            while line := await self.process.stdout.readline():
                message = json.loads(line)
                if "method" not in message and message.get("id") in self.pending:
                    future = self.pending[message["id"]]
                    if not future.done():
                        if "error" in message:
                            future.set_exception(
                                RuntimeError(message["error"].get("message", "Codex 请求失败"))
                            )
                        else:
                            future.set_result(message.get("result", {}))
                else:
                    await self.on_event(message)
        finally:
            self.closed.set()
            for future in list(self.pending.values()):
                if not future.done():
                    future.set_exception(RuntimeError("Codex 连接中断，请重试接续原会话"))

    async def close(self):
        if self.process and self.process.returncode is None:
            self.process.stdin.close()
            try:
                await asyncio.wait_for(self.process.wait(), 5)
            except TimeoutError:
                self.process.terminate()
                try:
                    await asyncio.wait_for(self.process.wait(), 3)
                except TimeoutError:
                    self.process.kill()
                    await self.process.wait()
        for task in (self.reader, self.stderr):
            if task and not task.done():
                task.cancel()
        await asyncio.gather(*(t for t in (self.reader, self.stderr) if t), return_exceptions=True)
