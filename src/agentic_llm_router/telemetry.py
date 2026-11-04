from __future__ import annotations

import json
import logging
from typing import Protocol

from aiokafka import AIOKafkaProducer
from aiokafka.errors import KafkaError

from agentic_llm_router.errors import InfrastructureError
from agentic_llm_router.models import RoutingEvent

logger = logging.getLogger(__name__)


class EventPublisher(Protocol):
    async def publish(self, event: RoutingEvent) -> None: ...


class LoggingEventPublisher:
    async def publish(self, event: RoutingEvent) -> None:
        logger.info("router_event %s", event.model_dump_json())


class KafkaEventPublisher:
    def __init__(self, producer: AIOKafkaProducer, topic: str) -> None:
        self._producer = producer
        self._topic = topic

    async def start(self) -> None:
        try:
            await self._producer.start()
        except KafkaError as exc:
            raise InfrastructureError(
                "Could not connect to Kafka for routing telemetry"
            ) from exc

    async def publish(self, event: RoutingEvent) -> None:
        try:
            await self._producer.send_and_wait(
                self._topic,
                json.dumps(event.model_dump(mode="json")).encode("utf-8"),
            )
        except KafkaError as exc:
            raise InfrastructureError(
                "Could not publish routing telemetry to Kafka"
            ) from exc

    async def close(self) -> None:
        try:
            await self._producer.stop()
        except KafkaError as exc:
            raise InfrastructureError(
                "Could not stop the Kafka telemetry producer"
            ) from exc
