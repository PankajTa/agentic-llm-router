from __future__ import annotations

from typing import Any, Protocol

import litellm

from agentic_llm_router.errors import GatewayError
from agentic_llm_router.models import ModelDefinition, RoutingRequest


class ModelGateway(Protocol):
    async def complete(
        self,
        model: ModelDefinition,
        request: RoutingRequest,
    ) -> dict[str, Any]: ...


class LiteLLMGateway:
    async def complete(
        self,
        model: ModelDefinition,
        request: RoutingRequest,
    ) -> dict[str, Any]:
        try:
            response = await litellm.acompletion(
                model=model.provider_model_id,
                messages=[
                    message.model_dump(mode="json", exclude_none=True)
                    for message in request.messages
                ],
                max_tokens=min(request.max_output_tokens, model.max_output_tokens),
                temperature=request.temperature,
                top_p=request.top_p,
                frequency_penalty=request.frequency_penalty,
                presence_penalty=request.presence_penalty,
                stop=request.stop,
                seed=request.seed,
                tools=request.tools,
                tool_choice=request.tool_choice,
                response_format=request.response_format,
                timeout=max(model.latency_p95_ms / 1000 * 2, 1),
            )
        except litellm.APIError as exc:
            raise GatewayError(
                f"Provider request failed ({type(exc).__name__})",
                retryable=not isinstance(exc, litellm.BadRequestError),
            ) from exc
        return response.model_dump(exclude_none=True)
