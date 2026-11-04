from typing import Protocol

from agentic_llm_router.models import (
    Classification,
    ModelTier,
    RiskLevel,
    RoutingRequest,
    TaskType,
)


class TaskClassifier(Protocol):
    async def classify(self, request: RoutingRequest) -> Classification: ...


class RulesTaskClassifier:
    """Rules MVP; a JEV/SLM classifier can implement the same port."""

    _simple_tasks = {
        TaskType.CLASSIFICATION,
        TaskType.EXTRACTION,
        TaskType.SUMMARIZATION,
        TaskType.TOOL_SELECTION,
        TaskType.POLICY_CHECK,
    }

    async def classify(self, request: RoutingRequest) -> Classification:
        text = "\n".join(message.content or "" for message in request.messages).lower()
        task = request.task or self._infer_task(text)
        complex_request = (
            task
            in {
                TaskType.INCIDENT_ANALYSIS,
                TaskType.SAGA_RECOVERY,
                TaskType.CODE_GENERATION,
                TaskType.TOOL_ORCHESTRATION,
                TaskType.RAG_ANSWER,
            }
            or len(text) > 8_000
            or request.require_tools
            or request.risk in {RiskLevel.HIGH, RiskLevel.CRITICAL}
            or request.privacy_level.value in {"confidential", "restricted"}
        )
        tier = (
            ModelTier.LLM
            if complex_request or task not in self._simple_tasks
            else ModelTier.SLM
        )
        return Classification(
            task=task,
            tier=tier,
            confidence=0.9 if request.task else 0.65,
            source="explicit_task" if request.task else "rules",
        )

    @staticmethod
    def _infer_task(text: str) -> TaskType:
        if any(word in text for word in ("incident", "root cause", "outage")):
            return TaskType.INCIDENT_ANALYSIS
        if any(word in text for word in ("saga", "compensation", "compensate")):
            return TaskType.SAGA_RECOVERY
        if any(word in text for word in ("code", "debug", "implement", "function")):
            return TaskType.CODE_GENERATION
        if any(word in text for word in ("summarize", "summary", "tl;dr")):
            return TaskType.SUMMARIZATION
        if any(word in text for word in ("extract", "entities", "fields")):
            return TaskType.EXTRACTION
        if any(word in text for word in ("classify", "classification", "categorize")):
            return TaskType.CLASSIFICATION
        if any(word in text for word in ("tool", "execute", "call the api")):
            return TaskType.TOOL_ORCHESTRATION
        return TaskType.RAG_ANSWER
