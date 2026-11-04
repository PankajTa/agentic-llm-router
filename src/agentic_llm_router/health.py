from __future__ import annotations

import time
from typing import Protocol

from redis.asyncio import Redis
from redis.exceptions import RedisError

from agentic_llm_router.errors import InfrastructureError


class HealthStore(Protocol):
    async def is_healthy(self, model_id: str) -> bool: ...

    async def record_success(self, model_id: str) -> None: ...

    async def record_failure(self, model_id: str) -> None: ...


class InMemoryHealthStore:
    def __init__(self, *, failure_cooldown_seconds: int = 60) -> None:
        self._failure_cooldown_seconds = failure_cooldown_seconds
        self._unhealthy_until: dict[str, float] = {}

    async def is_healthy(self, model_id: str) -> bool:
        unhealthy_until = self._unhealthy_until.get(model_id)
        if unhealthy_until is None:
            return True
        if unhealthy_until <= time.monotonic():
            del self._unhealthy_until[model_id]
            return True
        return False

    async def record_success(self, model_id: str) -> None:
        self._unhealthy_until.pop(model_id, None)

    async def record_failure(self, model_id: str) -> None:
        self._unhealthy_until[model_id] = (
            time.monotonic() + self._failure_cooldown_seconds
        )


class RedisHealthStore:
    def __init__(
        self,
        client: Redis,
        *,
        failure_cooldown_seconds: int,
    ) -> None:
        self._client = client
        self._failure_cooldown_seconds = failure_cooldown_seconds

    async def is_healthy(self, model_id: str) -> bool:
        try:
            return await self._client.get(self._key(model_id)) is None
        except RedisError as exc:
            raise InfrastructureError("Could not read model health from Redis") from exc

    async def record_success(self, model_id: str) -> None:
        try:
            await self._client.delete(self._key(model_id))
        except RedisError as exc:
            raise InfrastructureError("Could not clear model health in Redis") from exc

    async def record_failure(self, model_id: str) -> None:
        try:
            await self._client.set(
                self._key(model_id),
                "unhealthy",
                ex=self._failure_cooldown_seconds,
            )
        except RedisError as exc:
            raise InfrastructureError("Could not record model health in Redis") from exc

    async def close(self) -> None:
        await self._client.aclose()

    @staticmethod
    def _key(model_id: str) -> str:
        return f"router:model-health:{model_id}"
