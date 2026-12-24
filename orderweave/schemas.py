from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


Role = Literal["reception", "tech", "returns", "escalation", "generalist"]
IntentName = Literal[
    "order_service",
    "product_consult",
    "policy_faq",
    "tech_support",
    "return_exchange",
    "human_service",
    "other",
]
Phase = Literal["active", "awaiting_confirmation", "waiting_human", "closed"]


class Intent(BaseModel):
    model_config = ConfigDict(extra="ignore")

    name: IntentName
    subtype: str | None = None
    confidence: float = Field(default=0.5, ge=0.0, le=1.0)
    evidence: str | None = None


class TriageResult(BaseModel):
    """Result of the triage node (LLM structured output or offline rules)."""

    model_config = ConfigDict(extra="ignore")

    intents: list[Intent] = Field(default_factory=list)
    slots: dict[str, str] = Field(default_factory=dict)
    sentiment: Literal["neutral", "positive", "frustrated", "angry"] = "neutral"
    human_request: bool = False
    risk_level: Literal["low", "medium", "high"] = "low"
    needs_clarification: bool = False
    clarify_question: str | None = None
    parse_error: str | None = None

    def primary(self) -> Intent | None:
        return self.intents[0] if self.intents else None


class TaskInfo(BaseModel):
    id: str
    intent: IntentName
    role: Role
    status: Literal[
        "awaiting_user", "awaiting_confirmation", "waiting_human", "done", "handed_off", "suspended"
    ] = "awaiting_user"
    created_at: str
    updated_at: str


class SessionState(BaseModel):
    session_id: str
    customer_id: str | None = None
    verified: bool = False
    phase: Phase = "active"
    mode: Literal["multi", "single"] = "multi"
    version: int = 1
    last_intent: IntentName | None = None
    last_role: Role | None = None
    pending_action_id: str | None = None
    ticket_id: str | None = None
    last_task_id: str | None = None
    tasks: list[TaskInfo] = Field(default_factory=list)
    turn_count: int = 0
    deferred_intents: list[Intent] = Field(default_factory=list)


class Usage(BaseModel):
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    model_calls: int = 0

    def add(self, other: "Usage") -> "Usage":
        return Usage(
            prompt_tokens=self.prompt_tokens + other.prompt_tokens,
            completion_tokens=self.completion_tokens + other.completion_tokens,
            total_tokens=self.total_tokens + other.total_tokens,
            model_calls=self.model_calls + other.model_calls,
        )


class TurnResult(BaseModel):
    session_id: str
    run_id: str
    messages: list[dict[str, Any]] = Field(default_factory=list)
    state: SessionState
    triage: TriageResult | None = None
    roles: list[str] = Field(default_factory=list)
    handoffs: list[dict[str, str]] = Field(default_factory=list)
    pending_action: dict[str, Any] | None = None
    ticket: dict[str, Any] | None = None
    usage: Usage = Field(default_factory=Usage)
    stop_reason: str | None = None


class PendingActionView(BaseModel):
    id: str
    action_type: str
    title: str
    lines: list[dict[str, str]] = Field(default_factory=list)
    summary: str = ""
    expires_at: str
    status: str = "pending"

