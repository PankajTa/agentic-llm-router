from __future__ import annotations

import hmac
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from http import HTTPStatus

from aiokafka import AIOKafkaProducer
from fastapi import Depends, FastAPI, Header, HTTPException, status
from fastapi.responses import JSONResponse
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from pydantic import ConfigDict, Field, TypeAdapter, ValidationError
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import create_async_engine

from agentic_llm_router.classifier import RulesTaskClassifier, TaskClassifier
from agentic_llm_router.errors import RouterError
from agentic_llm_router.gateway import LiteLLMGateway, ModelGateway
from agentic_llm_router.health import (
    HealthStore,
    InMemoryHealthStore,
    RedisHealthStore,
)
from agentic_llm_router.models import ModelDefinition, RoutingRequest
from agentic_llm_router.observability import configure_tracing
from agentic_llm_router.registry import (
    InMemoryModelRegistry,
    ModelRegistry,
    PostgresModelRegistry,
)
from agentic_llm_router.router import ModelRouter
from agentic_llm_router.settings import Settings
from agentic_llm_router.telemetry import (
    EventPublisher,
    KafkaEventPublisher,
    LoggingEventPublisher,
)


class ChatCompletionRequest(RoutingRequest):
    model_config = ConfigDict(extra="forbid")

    model: str = Field(default="auto", min_length=1, max_length=128)
    stream: bool = False


def create_app(
    settings: Settings | None = None,
    *,
    registry: ModelRegistry | None = None,
    classifier: TaskClassifier | None = None,
    gateway: ModelGateway | None = None,
    health_store: HealthStore | None = None,
    event_publisher: EventPublisher | None = None,
) -> FastAPI:
    config = settings or Settings()
    if registry is None:
        if config.database_url:
            engine = create_async_engine(config.database_url, pool_pre_ping=True)
            registry = PostgresModelRegistry(engine)
        else:
            try:
                catalog = TypeAdapter(list[ModelDefinition]).validate_json(
                    config.model_catalog_json
                )
            except ValidationError as exc:
                raise ValueError(
                    "MODEL_CATALOG_JSON must contain valid model definitions"
                ) from exc
            registry = InMemoryModelRegistry(catalog)

    if health_store is None:
        health_store = (
            RedisHealthStore(
                Redis.from_url(config.redis_url, decode_responses=True),
                failure_cooldown_seconds=config.health_failure_cooldown_seconds,
            )
            if config.redis_url
            else InMemoryHealthStore(
                failure_cooldown_seconds=config.health_failure_cooldown_seconds
            )
        )
    if event_publisher is None:
        event_publisher = (
            KafkaEventPublisher(
                AIOKafkaProducer(bootstrap_servers=config.kafka_bootstrap_servers),
                config.kafka_topic,
            )
            if config.kafka_bootstrap_servers
            else LoggingEventPublisher()
        )

    router = ModelRouter(
        registry=registry,
        classifier=classifier or RulesTaskClassifier(),
        gateway=gateway or LiteLLMGateway(),
        health_store=health_store,
        event_publisher=event_publisher,
        max_fallback_attempts=config.max_fallback_attempts,
    )
    router_api_keys = tuple(
        key.strip() for key in config.router_api_keys.split(",") if key.strip()
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        publisher_started = False
        try:
            initialize = getattr(registry, "initialize", None)
            if initialize is not None:
                await initialize()
            start_publisher = getattr(event_publisher, "start", None)
            if start_publisher is not None:
                await start_publisher()
                publisher_started = True
            yield
        finally:
            close_publisher = getattr(event_publisher, "close", None)
            close_health = getattr(health_store, "close", None)
            close_registry = getattr(registry, "close", None)
            try:
                if publisher_started and close_publisher is not None:
                    await close_publisher()
            finally:
                try:
                    if close_health is not None:
                        await close_health()
                finally:
                    if close_registry is not None:
                        await close_registry()

    app = FastAPI(
        title="Agentic LLM Router",
        description="Policy-first routing for LLM and SLM deployments through LiteLLM.",
        version="0.1.0",
        lifespan=lifespan,
    )
    configure_tracing(config.otel_exporter_otlp_endpoint)
    app.state.router = router
    app.state.registry = registry

    @app.exception_handler(RouterError)
    async def router_error_handler(_, exc: RouterError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": {"code": exc.code, "message": str(exc)}},
        )

    async def require_admin_key(x_admin_key: str | None) -> None:
        if not config.admin_api_key:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Model registry administration is disabled",
            )
        if x_admin_key is None or not hmac.compare_digest(
            x_admin_key, config.admin_api_key
        ):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or missing model registry administration key",
            )

    async def require_router_key(
        authorization: str | None = Header(default=None, alias="Authorization"),
    ) -> None:
        if not router_api_keys:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Routing is disabled until ROUTER_API_KEYS is configured",
            )
        scheme, separator, key = (authorization or "").partition(" ")
        if (
            not separator
            or scheme.casefold() != "bearer"
            or not key
            or not any(hmac.compare_digest(key, valid) for valid in router_api_keys)
        ):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or missing routing API key",
                headers={"WWW-Authenticate": "Bearer"},
            )

    @app.get("/health/live", tags=["health"])
    async def live() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/health/ready", tags=["health"])
    async def ready() -> dict[str, str]:
        await registry.list_models()
        return {"status": "ready"}

    @app.post("/v1/route", tags=["routing"])
    async def route(
        request: RoutingRequest,
        _: None = Depends(require_router_key),
    ) -> dict:
        return (await router.route(request)).model_dump(mode="json")

    @app.post("/v1/chat/completions", tags=["gateway"])
    async def chat_completions(
        request: ChatCompletionRequest,
        _: None = Depends(require_router_key),
    ) -> dict:
        if request.stream:
            raise HTTPException(
                status_code=HTTPStatus.UNPROCESSABLE_ENTITY,
                detail="Streaming responses are not supported by this router version",
            )
        request_data = request.model_dump(exclude={"model", "stream"})
        request_data["preferred_model_id"] = (
            None if request.model == "auto" else request.model
        )
        route_request = RoutingRequest(**request_data)
        result = await router.route(route_request)
        response = dict(result.response)
        response["model"] = result.model_id
        response["routing"] = {
            "provider": result.provider,
            "attempts": result.attempts,
            "estimated_cost_usd": result.estimated_cost_usd,
            "task": result.classification.task.value,
            "tier": result.classification.tier.value,
            "risk": result.risk.value,
            "requires_human_approval": result.requires_human_approval,
        }
        return response

    @app.get("/admin/models", tags=["registry"])
    async def list_models(
        x_admin_key: str | None = Header(default=None, alias="X-Admin-Key"),
    ) -> list[dict]:
        await require_admin_key(x_admin_key)
        models = await registry.list_models()
        return [model.model_dump(mode="json") for model in models]

    @app.put("/admin/models/{model_id}", tags=["registry"])
    async def upsert_model(
        model_id: str,
        model: ModelDefinition,
        x_admin_key: str | None = Header(default=None, alias="X-Admin-Key"),
    ) -> dict:
        await require_admin_key(x_admin_key)
        if model.model_id != model_id:
            raise HTTPException(
                status_code=HTTPStatus.UNPROCESSABLE_ENTITY,
                detail="The path model_id must match the model definition",
            )
        await registry.upsert(model)
        return model.model_dump(mode="json")

    FastAPIInstrumentor.instrument_app(app)
    return app


app = create_app()
