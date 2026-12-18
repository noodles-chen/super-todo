"""Read available models from the installed, authenticated Codex app server."""

import asyncio
import time

from .agent_protocol import CodexConnection

_cache = None
_expires = 0
_lock = asyncio.Lock()


async def model_catalog():
    global _cache, _expires
    async with _lock:
        if _cache is not None and time.monotonic() < _expires:
            return _cache

        async def ignore(_event):
            pass

        connection = CodexConnection(ignore)
        try:
            await asyncio.wait_for(connection.open(), 20)
            models = []
            cursor = None
            while True:
                page = await connection.call(
                    "model/list", {"limit": 100, "cursor": cursor}, timeout=20
                )
                models.extend(m for m in page["data"] if not m.get("hidden"))
                cursor = page.get("nextCursor")
                if not cursor:
                    break
            config = (await connection.call("config/read", {}, timeout=20))["config"]
            _cache = {
                "models": models,
                "default_model": config.get("model")
                or next((m["model"] for m in models if m.get("isDefault")), ""),
                "default_reasoning_effort": config.get("model_reasoning_effort") or "",
            }
            _expires = time.monotonic() + 60
            return _cache
        finally:
            await connection.close()
