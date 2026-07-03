from __future__ import annotations

import hashlib
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
from threading import RLock
from typing import Any

from models import ContextScope


@dataclass(frozen=True, slots=True)
class ContextRecord:
    scope: ContextScope
    context_id: str
    version: int
    payload: dict[str, Any]
    delivered_at: datetime
    ack_id: str
    stored_at: datetime


@dataclass(frozen=True, slots=True)
class UpsertResult:
    accepted: bool
    record: ContextRecord | None
    current_version: int | None = None
    reason: str | None = None


class StateStore:
    """Process-local state with atomic context versioning and conversation writes."""

    def __init__(self) -> None:
        self._contexts: dict[tuple[ContextScope, str], ContextRecord] = {}
        self._conversations: dict[str, list[dict[str, Any]]] = {}
        self._suppression_keys: set[str] = set()
        self._inbound_signatures: dict[tuple[str, str], int] = {}
        self._lock = RLock()

    @staticmethod
    def _ack_id(scope: ContextScope, context_id: str, version: int) -> str:
        value = f"{scope}:{context_id}:{version}".encode("utf-8")
        return f"ack_{hashlib.sha256(value).hexdigest()[:20]}"

    def upsert_context(
        self,
        *,
        scope: ContextScope,
        context_id: str,
        version: int,
        payload: dict[str, Any],
        delivered_at: datetime,
    ) -> UpsertResult:
        key = (scope, context_id)
        with self._lock:
            current = self._contexts.get(key)
            if current and version < current.version:
                return UpsertResult(
                    accepted=False,
                    record=None,
                    current_version=current.version,
                    reason="stale_version",
                )
            if current and version == current.version:
                return UpsertResult(accepted=True, record=self._copy_record(current))

            record = ContextRecord(
                scope=scope,
                context_id=context_id,
                version=version,
                payload=deepcopy(payload),
                delivered_at=delivered_at,
                ack_id=self._ack_id(scope, context_id, version),
                stored_at=datetime.now(timezone.utc),
            )
            self._contexts[key] = record
            return UpsertResult(accepted=True, record=self._copy_record(record))

    def get_context(
        self, scope: ContextScope, context_id: str
    ) -> ContextRecord | None:
        with self._lock:
            record = self._contexts.get((scope, context_id))
            return self._copy_record(record) if record else None

    def context_counts(self) -> dict[str, int]:
        counts = {"category": 0, "merchant": 0, "customer": 0, "trigger": 0}
        with self._lock:
            for scope, _ in self._contexts:
                counts[scope] += 1
        return counts

    def append_turn(self, conversation_id: str, turn: dict[str, Any]) -> bool:
        with self._lock:
            turns = self._conversations.setdefault(conversation_id, [])
            for existing in turns:
                if (
                    existing.get("turn_number") == turn.get("turn_number")
                    and existing.get("from_role") == turn.get("from_role")
                ):
                    return False
            turns.append(deepcopy(turn))
            return True

    def get_conversation(self, conversation_id: str) -> list[dict[str, Any]]:
        with self._lock:
            return deepcopy(self._conversations.get(conversation_id, []))

    def claim_suppression(self, suppression_key: str) -> bool:
        """Atomically reserve a send; false means it was already sent."""
        with self._lock:
            if suppression_key in self._suppression_keys:
                return False
            self._suppression_keys.add(suppression_key)
            return True

    def is_suppressed(self, suppression_key: str) -> bool:
        with self._lock:
            return suppression_key in self._suppression_keys

    def record_inbound_signature(self, participant_id: str, signature: str) -> int:
        key = (participant_id, signature)
        with self._lock:
            count = self._inbound_signatures.get(key, 0) + 1
            self._inbound_signatures[key] = count
            return count

    def clear(self) -> tuple[int, int]:
        with self._lock:
            context_count = len(self._contexts)
            conversation_count = len(self._conversations)
            self._contexts.clear()
            self._conversations.clear()
            self._suppression_keys.clear()
            self._inbound_signatures.clear()
            return context_count, conversation_count

    @staticmethod
    def _copy_record(record: ContextRecord) -> ContextRecord:
        return ContextRecord(
            scope=record.scope,
            context_id=record.context_id,
            version=record.version,
            payload=deepcopy(record.payload),
            delivered_at=record.delivered_at,
            ack_id=record.ack_id,
            stored_at=record.stored_at,
        )
