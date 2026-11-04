from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import (
    AliasChoices,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)


class TaskType(StrEnum):
    CLASSIFICATION = "classification"
    EXTRACTION = "extraction"
    SUMMARIZATION = "summarization"
    RAG_ANSWER = "rag_answer"
    RETRIEVAL = "retrieval"
    RERANKING = "reranking"
    TOOL_SELECTION = "tool_selection"
    TOOL_ORCHESTRATION = "tool_orchestration"
    CODE_GENERATION = "code_generation"
    INCIDENT_ANALYSIS = "incident_analysis"
    SAGA_RECOVERY = "saga_recovery"
    IMAGE_UNDERSTANDING = "image_understanding"
    SPEECH_TRANSCRIPTION = "speech_transcription"
    POLICY_CHECK = "policy_check"
    CUSTOM = "custom"


class ModelTier(StrEnum):
    SLM = "slm"
    LLM = "llm"


class PrivacyLevel(StrEnum):
    PUBLIC = "public"
    INTERNAL = "internal"
    CONFIDENTIAL = "confidential"
    RESTRICTED = "restricted"


class RiskLevel(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class Modality(StrEnum):
    TEXT = "text"
    IMAGE = "image"
    AUDIO = "audio"


class ChatMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: str = Field(min_length=1, max_length=32)
    content: str | None = None
    name: str | None = Field(default=None, max_length=128)
    tool_call_id: str | None = Field(default=None, max_length=128)
    tool_calls: list[dict[str, Any]] | None = None

    @model_validator(mode="after")
    def validate_message(self) -> ChatMessage:
        if self.role not in {"system", "developer", "user", "assistant", "tool"}:
            raise ValueError("unsupported chat message role")
        if self.role == "tool" and not self.tool_call_id:
            raise ValueError("tool messages require a tool_call_id")
        if self.content is None and not self.tool_calls:
            raise ValueError("chat messages require content or tool_calls")
        return self


class ModelDefinition(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model_id: str = Field(min_length=1, max_length=128)
    provider: str = Field(min_length=1, max_length=64)
    provider_model_id: str = Field(min_length=1, max_length=256)
    tier: ModelTier
    task_capabilities: set[TaskType] = Field(min_length=1)
    modalities: set[Modality] = Field(default_factory=lambda: {Modality.TEXT})
    context_window: int = Field(gt=0)
    max_output_tokens: int = Field(gt=0)
    quality_by_task: dict[TaskType, float] = Field(min_length=1)
    latency_p95_ms: int = Field(gt=0)
    input_cost_per_million: float = Field(ge=0)
    output_cost_per_million: float = Field(ge=0)
    reliability: float = Field(ge=0, le=1)
    supports_tools: bool = False
    regions: set[str] = Field(default_factory=set)
    privacy_levels: set[PrivacyLevel] = Field(
        default_factory=lambda: {PrivacyLevel.PUBLIC}
    )
    approved: bool = True
    enabled: bool = True


class RoutingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    messages: list[ChatMessage] = Field(min_length=1)
    task: TaskType | None = None
    preferred_model_id: str | None = Field(default=None, max_length=128)
    tenant_id: str = Field(default="default", min_length=1, max_length=128)
    privacy_level: PrivacyLevel = PrivacyLevel.PUBLIC
    risk: RiskLevel = RiskLevel.LOW
    allowed_regions: set[str] = Field(default_factory=set)
    modality: Modality = Modality.TEXT
    max_output_tokens: int = Field(
        default=512,
        gt=0,
        le=32768,
        validation_alias=AliasChoices(
            "max_output_tokens", "max_tokens", "max_completion_tokens"
        ),
    )
    max_latency_ms: int | None = Field(default=None, gt=0)
    max_cost_usd: float | None = Field(default=None, gt=0)
    min_quality: float = Field(default=0.0, ge=0, le=1)
    require_tools: bool = False
    temperature: float = Field(default=0.0, ge=0, le=2)
    top_p: float = Field(default=1.0, gt=0, le=1)
    frequency_penalty: float = Field(default=0.0, ge=-2, le=2)
    presence_penalty: float = Field(default=0.0, ge=-2, le=2)
    stop: str | list[str] | None = None
    seed: int | None = None
    tools: list[dict[str, Any]] | None = None
    tool_choice: str | dict[str, Any] | None = None
    response_format: dict[str, Any] | None = None

    @field_validator("tools")
    @classmethod
    def validate_tools(
        cls, value: list[dict[str, Any]] | None
    ) -> list[dict[str, Any]] | None:
        if value is not None and not value:
            raise ValueError("tools must be omitted or contain at least one tool")
        return value


class Classification(BaseModel):
    task: TaskType
    tier: ModelTier
    confidence: float = Field(ge=0, le=1)
    source: str


class RoutingEvent(BaseModel):
    request_id: str
    tenant_id: str
    task: TaskType
    risk: RiskLevel
    model_id: str | None
    attempts: list[str]
    outcome: str
    latency_ms: float
    estimated_cost_usd: float | None = None
    failure_reason: str | None = None


class RoutingResult(BaseModel):
    model_id: str
    provider: str
    response: dict[str, Any]
    attempts: list[str]
    estimated_cost_usd: float
    classification: Classification
    risk: RiskLevel
    requires_human_approval: bool = False
