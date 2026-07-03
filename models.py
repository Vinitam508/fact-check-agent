from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


ContextScope = Literal["category", "merchant", "customer", "trigger"]


class APIModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ContextPushRequest(APIModel):
    scope: ContextScope
    context_id: str = Field(min_length=1, max_length=256)
    version: int = Field(ge=0)
    payload: dict[str, Any]
    delivered_at: datetime


class ContextPushResponse(APIModel):
    accepted: bool
    ack_id: str | None = None
    stored_at: datetime | None = None
    reason: str | None = None
    current_version: int | None = None


class TickRequest(APIModel):
    now: datetime
    available_triggers: list[str] = Field(default_factory=list)


class ProactiveAction(APIModel):
    conversation_id: str = Field(min_length=1)
    merchant_id: str = Field(min_length=1)
    customer_id: str | None = None
    send_as: Literal["vera", "merchant_on_behalf"]
    trigger_id: str = Field(min_length=1)
    template_name: str = Field(min_length=1)
    template_params: list[str]
    body: str = Field(min_length=1)
    cta: Literal["binary", "open_ended", "none"]
    suppression_key: str = Field(min_length=1)
    rationale: str = Field(min_length=1)


class TickResponse(APIModel):
    actions: list[ProactiveAction] = Field(default_factory=list, max_length=20)


class ReplyRequest(APIModel):
    conversation_id: str = Field(min_length=1, max_length=256)
    merchant_id: str | None = None
    customer_id: str | None = None
    from_role: Literal["merchant", "customer"]
    message: str = Field(min_length=1, max_length=10_000)
    received_at: datetime
    turn_number: int = Field(ge=1)

    @model_validator(mode="after")
    def identity_matches_role(self) -> ReplyRequest:
        if self.from_role == "merchant" and not self.merchant_id:
            raise ValueError("merchant_id is required for merchant replies")
        if self.from_role == "customer" and not self.customer_id:
            raise ValueError("customer_id is required for customer replies")
        return self


class ReplyResponse(APIModel):
    action: Literal["send", "wait", "end"]
    body: str | None = None
    cta: Literal["binary", "open_ended", "none"] | None = None
    wait_seconds: int | None = Field(default=None, ge=1)
    rationale: str = Field(min_length=1)

    @model_validator(mode="after")
    def action_fields_are_consistent(self) -> ReplyResponse:
        if self.action == "send" and not self.body:
            raise ValueError("body is required when action is send")
        if self.action == "wait" and self.wait_seconds is None:
            raise ValueError("wait_seconds is required when action is wait")
        return self


class ContextCounts(APIModel):
    category: int = Field(ge=0)
    merchant: int = Field(ge=0)
    customer: int = Field(ge=0)
    trigger: int = Field(ge=0)


class HealthResponse(APIModel):
    status: Literal["ok"]
    uptime_seconds: int = Field(ge=0)
    contexts_loaded: ContextCounts


class MetadataResponse(APIModel):
    team_name: str
    team_members: list[str]
    model: str
    approach: str
    contact_email: str
    version: str
    submitted_at: datetime


class TeardownResponse(APIModel):
    accepted: Literal[True]
    contexts_cleared: int = Field(ge=0)
    conversations_cleared: int = Field(ge=0)
