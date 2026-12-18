from abc import ABC, abstractmethod
from typing import Any


class TaskSourceAdapter(ABC):
    kind: str

    @abstractmethod
    async def test_connection(self, config: dict[str, Any]) -> dict[str, Any]:
        """Validate credentials and return non-sensitive identity details."""

    @abstractmethod
    async def sync(self, config: dict[str, Any]) -> int:
        """Discover and ingest new tasks, returning the created count."""
