from typing import Any

import httpx

from agentic_llm_router.api import create_app
from agentic_llm_router.models import ModelDefinition, ModelTier, PrivacyLevel, TaskType
from agentic_llm_router.registry import InMemoryModelRegistry
from agentic_llm_router.settings import Settings


class FakeGateway:
    async def complete(self, model: ModelDefinition, _: Any) -> dict[str, Any]:
        return {
            "id": "completion-id",
            "object": "chat.completion",
            "choices": [{"message": {"role": "assistant", "content": model.model_id}}],
        }


def registry_model() -> ModelDefinition:
    return ModelDefinition(
        model_id="summary-small",
        provider="test",
        provider_model_id="test/summary-small",
        tier=ModelTier.SLM,
        task_capabilities={TaskType.SUMMARIZATION},
        context_window=4096,
        max_output_tokens=1024,
        quality_by_task={TaskType.SUMMARIZATION: 0.9},
        latency_p95_ms=100,
        input_cost_per_million=0.01,
        output_cost_per_million=0.01,
        reliability=0.99,
        privacy_levels={PrivacyLevel.PUBLIC},
    )


async def test_chat_completions_uses_router_and_returns_openai_shape() -> None:
    app = create_app(
        Settings(admin_api_key="registry-secret", router_api_keys="client-secret"),
        registry=InMemoryModelRegistry([registry_model()]),
        gateway=FakeGateway(),
    )

    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.post(
                "/v1/chat/completions",
                json={
                    "model": "auto",
                    "task": "summarization",
                    "max_tokens": 256,
                    "messages": [{"role": "user", "content": "Summarize this report"}],
                },
                headers={"Authorization": "Bearer client-secret"},
            )

    assert response.status_code == 200
    assert response.json()["model"] == "summary-small"
    assert response.json()["choices"][0]["message"]["content"] == "summary-small"
    assert response.json()["routing"]["tier"] == "slm"
    assert response.json()["routing"]["requires_human_approval"] is False


async def test_admin_model_registry_requires_key() -> None:
    app = create_app(
        Settings(admin_api_key="registry-secret", router_api_keys="client-secret"),
        registry=InMemoryModelRegistry(),
        gateway=FakeGateway(),
    )

    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            rejected = await client.get("/admin/models")
            accepted = await client.get(
                "/admin/models", headers={"X-Admin-Key": "registry-secret"}
            )

    assert rejected.status_code == 401
    assert accepted.status_code == 200
    assert accepted.json() == []


async def test_streaming_is_rejected_explicitly() -> None:
    app = create_app(
        Settings(router_api_keys="client-secret"),
        registry=InMemoryModelRegistry([registry_model()]),
        gateway=FakeGateway(),
    )

    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.post(
                "/v1/chat/completions",
                json={
                    "model": "auto",
                    "stream": True,
                    "task": "summarization",
                    "messages": [{"role": "user", "content": "Summarize this report"}],
                },
                headers={"Authorization": "Bearer client-secret"},
            )

    assert response.status_code == 422
    assert "Streaming responses are not supported" in response.json()["detail"]


async def test_routing_requires_a_configured_valid_api_key() -> None:
    app = create_app(
        Settings(router_api_keys="client-secret"),
        registry=InMemoryModelRegistry([registry_model()]),
        gateway=FakeGateway(),
    )

    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            missing = await client.post(
                "/v1/route",
                json={
                    "task": "summarization",
                    "messages": [{"role": "user", "content": "Summarize"}],
                },
            )
            invalid = await client.post(
                "/v1/route",
                headers={"Authorization": "Bearer wrong-key"},
                json={
                    "task": "summarization",
                    "messages": [{"role": "user", "content": "Summarize"}],
                },
            )

    assert missing.status_code == 401
    assert invalid.status_code == 401


async def test_routing_fails_closed_when_no_api_key_is_configured() -> None:
    app = create_app(registry=InMemoryModelRegistry(), gateway=FakeGateway())

    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.post(
                "/v1/route",
                json={
                    "task": "summarization",
                    "messages": [{"role": "user", "content": "Summarize"}],
                },
            )

    assert response.status_code == 503
