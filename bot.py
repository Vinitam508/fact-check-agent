from __future__ import annotations

import os
import time
import hashlib
from datetime import datetime, timezone
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from composer import CompositionError, compose
from conversation_handlers import (
    build_conversation_state,
    normalize_message,
    respond,
)
from models import (
    ContextCounts,
    ContextPushRequest,
    ContextPushResponse,
    HealthResponse,
    MetadataResponse,
    ReplyRequest,
    ReplyResponse,
    TeardownResponse,
    TickRequest,
    TickResponse,
)
from state import StateStore


APP_VERSION = "0.1.0"
DEFAULT_SUBMITTED_AT = "2026-07-04T00:00:00Z"


def _utc_iso(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _customer_can_receive(customer: dict[str, Any]) -> bool:
    preferences = customer.get("preferences", {})
    if preferences.get("reminder_opt_in") is False:
        return False
    consent = customer.get("consent", {})
    if consent.get("opted_in_at") is None and "opted_in_at" in consent:
        return False
    return True


def _conversation_id(trigger_id: str, suppression_key: str) -> str:
    digest = hashlib.sha256(suppression_key.encode("utf-8")).hexdigest()[:10]
    return f"conv_{trigger_id}_{digest}"


def _stored_reply(
    turns: list[dict[str, Any]], turn_number: int
) -> ReplyResponse | None:
    for turn in turns:
        if turn.get("turn_number") != turn_number + 1:
            continue
        action = turn.get("action")
        if action == "send":
            return ReplyResponse(
                action="send",
                body=turn.get("message"),
                cta=turn.get("cta", "none"),
                rationale=turn.get("rationale", "Replayed stored response."),
            )
        if action == "wait":
            return ReplyResponse(
                action="wait",
                wait_seconds=turn.get("wait_seconds"),
                rationale=turn.get("rationale", "Replayed stored response."),
            )
        if action == "end":
            return ReplyResponse(
                action="end",
                rationale=turn.get("rationale", "Replayed stored response."),
            )
    return None


def create_app(store: StateStore | None = None) -> FastAPI:
    app = FastAPI(
        title="Vera Merchant AI Assistant",
        version=APP_VERSION,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.store = store or StateStore()
    app.state.started_at = time.monotonic()

    @app.exception_handler(RequestValidationError)
    async def invalid_request(
        _request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        errors = [
            {
                "field": ".".join(str(part) for part in error["loc"][1:]),
                "message": error["msg"],
            }
            for error in exc.errors()
        ]
        return JSONResponse(
            status_code=400,
            content={
                "accepted": False,
                "reason": "invalid_request",
                "details": errors,
            },
        )

    @app.get("/v1/healthz", response_model=HealthResponse)
    async def healthz() -> HealthResponse:
        return HealthResponse(
            status="ok",
            uptime_seconds=max(0, int(time.monotonic() - app.state.started_at)),
            contexts_loaded=ContextCounts(**app.state.store.context_counts()),
        )

    @app.get("/v1/metadata", response_model=MetadataResponse)
    async def metadata() -> MetadataResponse:
        members = [
            member.strip()
            for member in os.getenv("TEAM_MEMBERS", "Challenge Team").split(",")
            if member.strip()
        ]
        return MetadataResponse(
            team_name=os.getenv("TEAM_NAME", "Vera Context Engine"),
            team_members=members,
            model=os.getenv("MODEL_NAME", "deterministic-context-engine"),
            approach="grounded trigger routing with deterministic validation",
            contact_email=os.getenv("CONTACT_EMAIL", "team@example.com"),
            version=APP_VERSION,
            submitted_at=datetime.fromisoformat(
                os.getenv("SUBMITTED_AT", DEFAULT_SUBMITTED_AT).replace("Z", "+00:00")
            ),
        )

    @app.post(
        "/v1/context",
        response_model=ContextPushResponse,
        response_model_exclude_none=True,
    )
    async def push_context(body: ContextPushRequest) -> ContextPushResponse | JSONResponse:
        result = app.state.store.upsert_context(
            scope=body.scope,
            context_id=body.context_id,
            version=body.version,
            payload=body.payload,
            delivered_at=body.delivered_at,
        )
        if not result.accepted:
            response = ContextPushResponse(
                accepted=False,
                reason=result.reason,
                current_version=result.current_version,
            )
            return JSONResponse(
                status_code=409,
                content=response.model_dump(mode="json", exclude_none=True),
            )

        assert result.record is not None
        return ContextPushResponse(
            accepted=True,
            ack_id=result.record.ack_id,
            stored_at=result.record.stored_at,
        )

    @app.post("/v1/tick", response_model=TickResponse)
    async def tick(body: TickRequest) -> TickResponse:
        candidates: list[tuple[int, int, str, dict[str, Any]]] = []
        seen_trigger_ids: set[str] = set()
        for position, trigger_id in enumerate(body.available_triggers):
            if trigger_id in seen_trigger_ids:
                continue
            seen_trigger_ids.add(trigger_id)
            record = app.state.store.get_context("trigger", trigger_id)
            if not record:
                continue
            urgency = record.payload.get("urgency", 0)
            urgency = urgency if isinstance(urgency, int) else 0
            candidates.append((-urgency, position, trigger_id, record.payload))

        actions = []
        for _, _, trigger_id, trigger in sorted(candidates):
            merchant_id = trigger.get("merchant_id")
            if not merchant_id:
                merchant_id = trigger.get("payload", {}).get("merchant_id")
            if not isinstance(merchant_id, str) or not merchant_id:
                continue

            merchant_record = app.state.store.get_context("merchant", merchant_id)
            if not merchant_record:
                continue
            merchant = merchant_record.payload
            category_slug = merchant.get("category_slug")
            if not isinstance(category_slug, str):
                continue
            category_record = app.state.store.get_context("category", category_slug)
            if not category_record:
                continue

            customer = None
            customer_id = trigger.get("customer_id")
            if trigger.get("scope") == "customer":
                if not isinstance(customer_id, str) or not customer_id:
                    continue
                customer_record = app.state.store.get_context("customer", customer_id)
                if not customer_record:
                    continue
                customer = customer_record.payload
                if not _customer_can_receive(customer):
                    continue

            try:
                composed = compose(
                    category_record.payload,
                    merchant,
                    trigger,
                    customer,
                )
            except CompositionError:
                continue

            suppression_key = composed["suppression_key"]
            recipient_key = customer_id or merchant_id
            dedup_key = f"{recipient_key}:{suppression_key}"
            if not app.state.store.claim_suppression(dedup_key):
                continue

            conversation_id = _conversation_id(trigger_id, dedup_key)
            action = {
                "conversation_id": conversation_id,
                "merchant_id": merchant_id,
                "customer_id": customer_id if customer is not None else None,
                "send_as": composed["send_as"],
                "trigger_id": trigger_id,
                "template_name": composed["template_name"],
                "template_params": composed["template_params"],
                "body": composed["body"],
                "cta": composed["cta"],
                "suppression_key": suppression_key,
                "rationale": composed["rationale"],
            }
            app.state.store.append_turn(
                conversation_id,
                {
                    "from_role": composed["send_as"],
                    "message": composed["body"],
                    "sent_at": _utc_iso(body.now),
                    "turn_number": 1,
                    "merchant_id": merchant_id,
                    "customer_id": customer_id,
                    "trigger_id": trigger_id,
                },
            )
            actions.append(action)
            if len(actions) >= 20:
                break

        return TickResponse(actions=actions)

    @app.post(
        "/v1/reply",
        response_model=ReplyResponse,
        response_model_exclude_none=True,
    )
    async def reply(body: ReplyRequest) -> ReplyResponse:
        inserted = app.state.store.append_turn(
            body.conversation_id,
            {
                "from_role": body.from_role,
                "message": body.message,
                "received_at": _utc_iso(body.received_at),
                "turn_number": body.turn_number,
                "merchant_id": body.merchant_id,
                "customer_id": body.customer_id,
            },
        )
        if not inserted:
            prior = _stored_reply(
                app.state.store.get_conversation(body.conversation_id),
                body.turn_number,
            )
            if prior:
                return prior

        participant_id = body.customer_id or body.merchant_id
        assert participant_id is not None
        signature = normalize_message(body.message) or "<empty>"
        repeated_count = app.state.store.record_inbound_signature(
            participant_id,
            signature,
        )
        state = build_conversation_state(
            app.state.store,
            body,
            repeated_inbound_count=repeated_count,
        )
        decision = respond(state, body.message)
        response = ReplyResponse(**decision)

        stored_turn = {
            "from_role": (
                "merchant_on_behalf"
                if body.customer_id
                else "vera"
                if response.action == "send"
                else "system"
            ),
            "message": response.body or "",
            "received_at": _utc_iso(body.received_at),
            "turn_number": body.turn_number + 1,
            "merchant_id": body.merchant_id,
            "customer_id": body.customer_id,
            "action": response.action,
            "cta": response.cta,
            "wait_seconds": response.wait_seconds,
            "rationale": response.rationale,
        }
        if response.action != "send":
            stored_turn["from_role"] = "system"
        app.state.store.append_turn(body.conversation_id, stored_turn)
        return response

    @app.post("/v1/teardown", response_model=TeardownResponse)
    async def teardown() -> TeardownResponse:
        contexts, conversations = app.state.store.clear()
        return TeardownResponse(
            accepted=True,
            contexts_cleared=contexts,
            conversations_cleared=conversations,
        )

    return app


app = create_app()
