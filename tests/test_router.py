from typing import Any

import pytest

from agentic_llm_router.classifier import RulesTaskClassifier
from agentic_llm_router.errors import (
    AllModelsFailedError,
    GatewayError,
    NoEligibleModelError,
)
from agentic_llm_router.health import InMemoryHealthStore
from agentic_llm_router.models import (
    ModelDefinition,
    ModelTier,
    PrivacyLevel,
    RiskLevel,
    RoutingEvent,
    RoutingRequest,
    TaskType,
)
from agentic_llm_router.registry import InMemoryModelRegistry
from agentic_llm_router.router import ModelRouter


def model(
    model_id: str,
    *,
    tier: ModelTier = ModelTier.SLM,
    quality: float = 0.8,
    cost: float = 0.01,
    latency_ms: int = 100,
    privacy_levels: set[PrivacyLevel] | None = None,
    enabled: bool = True,
) -> ModelDefinition:
    return ModelDefinition(
        model_id=model_id,
        provider="test",
        provider_model_id=f"test/{model_id}",
        tier=tier,
        task_capabilities={TaskType.SUMMARIZATION},
        context_window=4096,
        max_output_tokens=1024,
        quality_by_task={TaskType.SUMMARIZATION: quality},
        latency_p95_ms=latency_ms,
        input_cost_per_million=cost,
        output_cost_per_million=cost,
        reliability=0.95,
        privacy_levels=privacy_levels or {PrivacyLevel.PUBLIC},
        enabled=enabled,
    )


class FakeGateway:
    def __init__(
        self,
        failures: dict[str, bool] | None = None,
    ) -> None:
        self.failures = failures or {}
        self.calls: list[str] = []

    async def complete(
        self,
        selected: ModelDefinition,
        _: RoutingRequest,
    ) -> dict[str, Any]:
        self.calls.append(selected.model_id)
        if selected.model_id in self.failures:
            raise GatewayError(
                "provider unavailable", retryable=self.failures[selected.model_id]
            )
        return {"choices": [{"message": {"content": selected.model_id}}]}


class FakePublisher:
    def __init__(self) -> None:
        self.events: list[RoutingEvent] = []

    async def publish(self, event: RoutingEvent) -> None:
        self.events.append(event)


def make_router(
    models: list[ModelDefinition],
    gateway: FakeGateway,
    health: InMemoryHealthStore | None = None,
    publisher: FakePublisher | None = None,
) -> ModelRouter:
    return ModelRouter(
        registry=InMemoryModelRegistry(models),
        classifier=RulesTaskClassifier(),
        gateway=gateway,
        health_store=health or InMemoryHealthStore(),
        event_publisher=publisher or FakePublisher(),
        max_fallback_attempts=3,
    )


def summary_request(**kwargs: Any) -> RoutingRequest:
    return RoutingRequest(
        task=TaskType.SUMMARIZATION,
        messages=[{"role": "user", "content": "Summarize this short report."}],
        **kwargs,
    )


async def test_prefers_qualified_slm_for_simple_task() -> None:
    slm = model("small", quality=0.8, cost=0.01)
    llm = model(
        "large",
        tier=ModelTier.LLM,
        quality=0.95,
        cost=0.5,
        latency_ms=600,
    )
    gateway = FakeGateway()

    result = await make_router([llm, slm], gateway).route(summary_request())

    assert result.model_id == "small"
    assert result.classification.tier == ModelTier.SLM
    assert gateway.calls == ["small"]


async def test_retries_on_next_eligible_model_after_transient_failure() -> None:
    gateway = FakeGateway({"small": True})
    publisher = FakePublisher()
    router = make_router(
        [
            model("small", quality=0.8, cost=0.01),
            model("large", tier=ModelTier.LLM, quality=0.95, cost=0.5),
        ],
        gateway,
        publisher=publisher,
    )

    result = await router.route(summary_request())

    assert result.model_id == "large"
    assert result.attempts == ["small", "large"]
    assert len(publisher.events) == 1
    assert publisher.events[0].outcome == "success"


async def test_records_failure_and_opens_circuit_after_retry_exhaustion() -> None:
    health = InMemoryHealthStore()
    publisher = FakePublisher()
    router = make_router(
        [
            model("small", quality=0.8),
            model("large", tier=ModelTier.LLM, quality=0.95),
        ],
        FakeGateway({"small": True, "large": True}),
        health=health,
        publisher=publisher,
    )

    with pytest.raises(AllModelsFailedError):
        await router.route(summary_request())

    assert not await health.is_healthy("small")
    assert not await health.is_healthy("large")
    assert publisher.events[0].outcome == "failure"


async def test_policy_filters_models_before_ranking() -> None:
    router = make_router(
        [
            model("public-only"),
            model(
                "approved-private",
                privacy_levels={PrivacyLevel.CONFIDENTIAL},
            ),
        ],
        FakeGateway(),
    )

    result = await router.route(
        summary_request(privacy_level=PrivacyLevel.CONFIDENTIAL)
    )

    assert result.model_id == "approved-private"


async def test_quality_and_cost_budgets_are_hard_constraints() -> None:
    router = make_router([model("small")], FakeGateway())

    with pytest.raises(NoEligibleModelError):
        await router.route(summary_request(min_quality=0.95))

    with pytest.raises(NoEligibleModelError):
        await router.route(summary_request(max_cost_usd=0.000001))


async def test_disabled_models_are_never_selected() -> None:
    router = make_router([model("disabled", enabled=False)], FakeGateway())

    with pytest.raises(NoEligibleModelError):
        await router.route(summary_request())


async def test_tool_requests_only_route_to_tool_capable_models() -> None:
    capable = model("tool-capable")
    incapable = model("plain")
    capable.supports_tools = True
    router = make_router([incapable, capable], FakeGateway())

    result = await router.route(summary_request(require_tools=True))

    assert result.model_id == "tool-capable"


async def test_classifier_routes_complex_tasks_to_llm_tier() -> None:
    classification = await RulesTaskClassifier().classify(
        RoutingRequest(
            messages=[{"role": "user", "content": "Analyze this production incident."}]
        )
    )

    assert classification.task == TaskType.INCIDENT_ANALYSIS
    assert classification.tier == ModelTier.LLM


async def test_high_risk_requires_quality_floor_and_human_approval() -> None:
    router = make_router([model("high-quality", quality=0.9)], FakeGateway())

    result = await router.route(summary_request(risk=RiskLevel.HIGH))

    assert result.requires_human_approval
    assert result.risk == RiskLevel.HIGH
    assert result.classification.tier == ModelTier.LLM


async def test_critical_risk_rejects_models_below_quality_floor() -> None:
    router = make_router([model("not-qualified", quality=0.9)], FakeGateway())

    with pytest.raises(NoEligibleModelError):
        await router.route(summary_request(risk=RiskLevel.CRITICAL))


def test_chat_history_supports_assistant_tool_calls_and_tool_results() -> None:
    request = RoutingRequest(
        messages=[
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [{"id": "call-1", "type": "function"}],
            },
            {
                "role": "tool",
                "tool_call_id": "call-1",
                "content": "tool result",
            },
        ]
    )

    assert request.messages[0].tool_calls[0]["id"] == "call-1"
    assert request.messages[1].tool_call_id == "call-1"
