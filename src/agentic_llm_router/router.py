from __future__ import annotations

import logging
import math
import time
from dataclasses import dataclass
from uuid import uuid4

from agentic_llm_router.classifier import TaskClassifier
from agentic_llm_router.errors import (
    AllModelsFailedError,
    GatewayError,
    NoEligibleModelError,
)
from agentic_llm_router.gateway import ModelGateway
from agentic_llm_router.health import HealthStore
from agentic_llm_router.models import (
    Classification,
    ModelDefinition,
    RiskLevel,
    RoutingEvent,
    RoutingRequest,
    RoutingResult,
    TaskType,
)
from agentic_llm_router.registry import ModelRegistry
from agentic_llm_router.telemetry import EventPublisher

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class _Candidate:
    model: ModelDefinition
    quality: float
    estimated_cost_usd: float


class ModelRouter:
    def __init__(
        self,
        *,
        registry: ModelRegistry,
        classifier: TaskClassifier,
        gateway: ModelGateway,
        health_store: HealthStore,
        event_publisher: EventPublisher,
        max_fallback_attempts: int = 3,
    ) -> None:
        if max_fallback_attempts < 1:
            raise ValueError("max_fallback_attempts must be at least one")
        self._registry = registry
        self._classifier = classifier
        self._gateway = gateway
        self._health_store = health_store
        self._event_publisher = event_publisher
        self._max_fallback_attempts = max_fallback_attempts

    async def route(self, request: RoutingRequest) -> RoutingResult:
        request_id = str(uuid4())
        started = time.perf_counter()
        classification = await self._classifier.classify(request)
        models = await self._registry.list_models()
        candidates = await self._eligible_candidates(
            request=request,
            task=classification.task,
            models=models,
        )
        if not candidates:
            raise NoEligibleModelError(
                "No approved model satisfies the policy for task "
                f"'{classification.task.value}'"
            )
        ranked = self._rank_candidates(request, classification, candidates)
        eligible_count = len(ranked)
        attempts: list[str] = []
        last_error: GatewayError | None = None

        for candidate in ranked[: self._max_fallback_attempts]:
            attempts.append(candidate.model.model_id)
            try:
                response = await self._gateway.complete(candidate.model, request)
            except GatewayError as exc:
                last_error = exc
                logger.warning(
                    "Model request failed for model_id=%s error_type=%s",
                    candidate.model.model_id,
                    type(exc).__name__,
                )
                if exc.retryable:
                    await self._health_store.record_failure(candidate.model.model_id)
                    continue
                break
            await self._health_store.record_success(candidate.model.model_id)
            await self._event_publisher.publish(
                RoutingEvent(
                    request_id=request_id,
                    tenant_id=request.tenant_id,
                    task=classification.task,
                    risk=request.risk,
                    model_id=candidate.model.model_id,
                    attempts=attempts,
                    outcome="success",
                    latency_ms=(time.perf_counter() - started) * 1000,
                    estimated_cost_usd=candidate.estimated_cost_usd,
                )
            )
            return RoutingResult(
                model_id=candidate.model.model_id,
                provider=candidate.model.provider,
                response=response,
                attempts=attempts,
                estimated_cost_usd=candidate.estimated_cost_usd,
                classification=classification,
                risk=request.risk,
                requires_human_approval=request.risk
                in {RiskLevel.HIGH, RiskLevel.CRITICAL},
            )

        await self._event_publisher.publish(
            RoutingEvent(
                request_id=request_id,
                tenant_id=request.tenant_id,
                task=classification.task,
                risk=request.risk,
                model_id=None,
                attempts=attempts,
                outcome="failure",
                latency_ms=(time.perf_counter() - started) * 1000,
                failure_reason=type(last_error).__name__
                if last_error
                else "no_candidate_succeeded",
            )
        )
        raise AllModelsFailedError(
            f"All {len(attempts)} attempted model deployment(s) failed; "
            f"{eligible_count} deployment(s) met routing policy"
        ) from last_error

    async def _eligible_candidates(
        self,
        *,
        request: RoutingRequest,
        task: TaskType,
        models: list[ModelDefinition],
    ) -> list[_Candidate]:
        prompt_tokens = max(
            1,
            math.ceil(
                sum(len(message.content or "") for message in request.messages) / 4
            ),
        )
        quality_floor = max(
            request.min_quality,
            {
                RiskLevel.LOW: 0.0,
                RiskLevel.MEDIUM: 0.65,
                RiskLevel.HIGH: 0.85,
                RiskLevel.CRITICAL: 0.95,
            }[request.risk],
        )
        candidates: list[_Candidate] = []
        for model in models:
            if not model.enabled or not model.approved:
                continue
            if (
                task not in model.task_capabilities
                or request.modality not in model.modalities
            ):
                continue
            if request.max_output_tokens > model.max_output_tokens:
                continue
            if prompt_tokens + request.max_output_tokens > model.context_window:
                continue
            if request.require_tools or request.tools:
                if not model.supports_tools:
                    continue
            if request.privacy_level not in model.privacy_levels:
                continue
            if request.allowed_regions and not (
                request.allowed_regions & model.regions
            ):
                continue
            if request.max_latency_ms and model.latency_p95_ms > request.max_latency_ms:
                continue
            quality = model.quality_by_task.get(task, 0.0)
            if quality < quality_floor:
                continue
            if not await self._health_store.is_healthy(model.model_id):
                continue
            estimated_cost = (
                prompt_tokens * model.input_cost_per_million
                + request.max_output_tokens * model.output_cost_per_million
            ) / 1_000_000
            if (
                request.max_cost_usd is not None
                and estimated_cost > request.max_cost_usd
            ):
                continue
            candidates.append(
                _Candidate(
                    model=model,
                    quality=quality,
                    estimated_cost_usd=estimated_cost,
                )
            )
        return candidates

    @staticmethod
    def _rank_candidates(
        request: RoutingRequest,
        classification: Classification,
        candidates: list[_Candidate],
    ) -> list[_Candidate]:
        lowest_cost = min(candidate.estimated_cost_usd for candidate in candidates)
        fastest_latency = min(
            candidate.model.latency_p95_ms for candidate in candidates
        )

        def score(candidate: _Candidate) -> float:
            latency_score = (
                min(1.0, request.max_latency_ms / candidate.model.latency_p95_ms)
                if request.max_latency_ms
                else fastest_latency / candidate.model.latency_p95_ms
            )
            cost_score = (
                lowest_cost / candidate.estimated_cost_usd
                if candidate.estimated_cost_usd
                else 1.0
            )
            tier_score = 1.0 if candidate.model.tier == classification.tier else 0.5
            preference_bonus = (
                0.05 if candidate.model.model_id == request.preferred_model_id else 0
            )
            return (
                0.4 * candidate.quality
                + 0.15 * candidate.model.reliability
                + 0.15 * latency_score
                + 0.15 * cost_score
                + 0.15 * tier_score
                + preference_bonus
            )

        return sorted(candidates, key=score, reverse=True)
