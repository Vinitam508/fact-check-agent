from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from composer import repair_mojibake
from models import ReplyRequest
from state import StateStore


class ReplyIntent(str, Enum):
    STOP = "stop"
    AUTO_REPLY = "auto_reply"
    DEFER = "defer"
    OFF_TOPIC = "off_topic"
    COMMITMENT = "commitment"
    THANKS = "thanks"
    QUESTION = "question"
    ENGAGED = "engaged"


@dataclass(slots=True)
class ConversationState:
    conversation_id: str
    merchant_id: str | None = None
    customer_id: str | None = None
    turns: list[dict[str, Any]] = field(default_factory=list)
    merchant: dict[str, Any] | None = None
    category: dict[str, Any] | None = None
    trigger: dict[str, Any] | None = None
    customer: dict[str, Any] | None = None
    repeated_inbound_count: int = 1


STOP_PATTERNS = (
    r"^\s*(?:no|nope|nahi)\s*[.!]*$",
    r"\bstop\b",
    r"\bunsubscribe\b",
    r"\bdo not (?:message|contact|text)\b",
    r"\bdon'?t (?:message|contact|text)\b",
    r"\bnot interested\b",
    r"\bno thanks?\b",
    r"\bremove me\b",
    r"\bband karo\b",
    r"\bnahi chahiye\b",
    r"\bmat bhejo\b",
)

HOSTILE_PATTERNS = (
    r"\bspam\b",
    r"\buseless\b",
    r"\bidiot\b",
    r"\bstupid\b",
    r"\bharass",
    r"\babuse\b",
)

AUTO_REPLY_PATTERNS = (
    r"thank you for contacting",
    r"thanks for contacting",
    r"we (?:have )?received your message",
    r"our team will (?:respond|reply|get back)",
    r"will respond shortly",
    r"automated (?:assistant|message|response|reply)",
    r"away message",
    r"currently (?:away|unavailable|closed)",
    r"business hours are",
    r"team tak pahunch",
    r"aapki jaankari ke liye.*shukriya",
)

DEFER_PATTERNS = (
    r"\bcall (?:me )?later\b",
    r"\bmessage (?:me )?later\b",
    r"\bnot now\b",
    r"\bi(?:'m| am) busy\b",
    r"\bbaad mein\b",
    r"\bkal (?:baat|call|message)\b",
    r"\btomorrow\b",
    r"\bnext week\b",
    r"\bin an? hour\b",
)

OFF_TOPIC_PATTERNS = (
    r"\bgst\b",
    r"\bincome tax\b",
    r"\btax filing\b",
    r"\bfile (?:my )?tax",
    r"\blegal notice\b",
    r"\bpersonal loan\b",
    r"\bpassport\b",
)

COMMITMENT_PATTERNS = (
    r"^\s*(?:yes|yes please|haan(?: ji)?|hanji|ha ji|ok|okay|sure|done)\s*[.!]*$",
    r"\bgo ahead\b",
    r"\blet'?s do it\b",
    r"\bstart (?:it|now)\b",
    r"\bproceed\b",
    r"\bdo it\b",
    r"\bmake it\b",
    r"\bdraft (?:it|this|one)\b",
    r"\bsend (?:it|me|the)\b",
    r"\bshow me\b",
    r"\bi want to (?:join|start|proceed|renew)\b",
    r"\bupdate my (?:google )?profile\b",
    r"\bwhat(?:'s| is) next\b",
    r"\bwhat would it look like\b",
    r"\bchalega\b",
    r"\bkaro\b",
)

THANKS_PATTERNS = (
    r"^\s*(?:thanks?|thank you|shukriya|dhanyavaad|got it|okay thanks)[.! ]*$",
)

QUESTION_WORDS = (
    "what",
    "why",
    "how",
    "when",
    "where",
    "which",
    "who",
    "can",
    "could",
    "is",
    "are",
    "kitna",
    "kaise",
    "kab",
    "kya",
)


def normalize_message(message: str) -> str:
    normalized = repair_mojibake(message)
    normalized = re.sub(r"https?://\S+|www\.\S+", "", normalized)
    normalized = re.sub(r"\s+", " ", normalized).strip().lower()
    return normalized


def classify_reply(message: str, repeated_inbound_count: int = 1) -> ReplyIntent:
    normalized = normalize_message(message)
    if any(re.search(pattern, normalized) for pattern in STOP_PATTERNS):
        return ReplyIntent.STOP
    if any(re.search(pattern, normalized) for pattern in HOSTILE_PATTERNS):
        return ReplyIntent.STOP
    if repeated_inbound_count >= 2 and len(normalized) >= 20:
        return ReplyIntent.AUTO_REPLY
    if any(re.search(pattern, normalized) for pattern in AUTO_REPLY_PATTERNS):
        return ReplyIntent.AUTO_REPLY
    if any(re.search(pattern, normalized) for pattern in DEFER_PATTERNS):
        return ReplyIntent.DEFER
    if any(re.search(pattern, normalized) for pattern in OFF_TOPIC_PATTERNS):
        return ReplyIntent.OFF_TOPIC
    if any(re.search(pattern, normalized) for pattern in COMMITMENT_PATTERNS):
        return ReplyIntent.COMMITMENT
    if any(re.search(pattern, normalized) for pattern in THANKS_PATTERNS):
        return ReplyIntent.THANKS
    if "?" in normalized or normalized.startswith(QUESTION_WORDS):
        return ReplyIntent.QUESTION
    return ReplyIntent.ENGAGED


def build_conversation_state(
    store: StateStore,
    request: ReplyRequest,
    *,
    repeated_inbound_count: int,
) -> ConversationState:
    turns = store.get_conversation(request.conversation_id)
    trigger_id = next(
        (
            turn.get("trigger_id")
            for turn in reversed(turns)
            if turn.get("trigger_id")
        ),
        None,
    )
    trigger_record = (
        store.get_context("trigger", trigger_id) if trigger_id else None
    )
    merchant_record = (
        store.get_context("merchant", request.merchant_id)
        if request.merchant_id
        else None
    )
    merchant = merchant_record.payload if merchant_record else None
    category_record = None
    if merchant and isinstance(merchant.get("category_slug"), str):
        category_record = store.get_context("category", merchant["category_slug"])
    customer_record = (
        store.get_context("customer", request.customer_id)
        if request.customer_id
        else None
    )
    return ConversationState(
        conversation_id=request.conversation_id,
        merchant_id=request.merchant_id,
        customer_id=request.customer_id,
        turns=turns,
        merchant=merchant,
        category=category_record.payload if category_record else None,
        trigger=trigger_record.payload if trigger_record else None,
        customer=customer_record.payload if customer_record else None,
        repeated_inbound_count=repeated_inbound_count,
    )


def _trigger_kind(state: ConversationState) -> str:
    if state.trigger:
        return str(state.trigger.get("kind", ""))
    return ""


def _active_offer(state: ConversationState) -> str | None:
    if not state.merchant:
        return None
    for offer in state.merchant.get("offers", []):
        if (
            isinstance(offer, dict)
            and offer.get("status") == "active"
            and offer.get("title")
        ):
            return repair_mojibake(str(offer["title"]))
    return None


def _business_name(state: ConversationState) -> str:
    if not state.merchant:
        return "the business"
    return repair_mojibake(
        str(state.merchant.get("identity", {}).get("name", "the business"))
    )


def _digest_item(state: ConversationState) -> dict[str, Any] | None:
    if not state.category:
        return None
    payload = state.trigger.get("payload", {}) if state.trigger else {}
    item_id = (
        payload.get("top_item_id")
        or payload.get("digest_item_id")
        or payload.get("alert_id")
    )
    for item in state.category.get("digest", []):
        if isinstance(item, dict) and item.get("id") == item_id:
            return item
    return None


def _is_hinglish(message: str) -> bool:
    normalized = normalize_message(message)
    return any(
        token in normalized.split()
        for token in ("haan", "hanji", "ji", "karo", "chahiye", "nahi", "acha")
    )


def _action_response(
    state: ConversationState, message: str
) -> tuple[str, str]:
    if state.customer_id:
        body = (
            f"Confirmed—{_business_name(state)} will verify the requested slot or "
            "details before finalizing. No unconfirmed availability or price has "
            "been assumed."
        )
        return body, "Customer accepted; moving to merchant confirmation."

    kind = _trigger_kind(state)
    payload = state.trigger.get("payload", {}) if state.trigger else {}
    offer = _active_offer(state)
    if kind in {"research_digest", "cde_opportunity"}:
        item = _digest_item(state)
        if item:
            source = repair_mojibake(str(item.get("source", "the cited source")))
            body = (
                f"Done—here is the source: {source}. I’m preparing the grounded "
                "summary and share-ready draft now for your confirmation."
            )
        else:
            body = (
                "Done—I’m preparing the summary from the research already attached "
                "to this update, followed by the share-ready draft."
            )
        return body, "Acceptance moves research request directly to artifact drafting."
    if kind in {"regulation_change", "supply_alert"}:
        body = (
            "Done—I’m preparing the fact-checked checklist and notification draft "
            "from the supplied deadline, batches, and source. Final confirmation "
            "comes before use."
        )
        return body, "Acceptance moves compliance work directly to drafting."
    if kind == "active_planning_intent":
        topic = str(payload.get("intent_topic", "the requested plan")).replace("_", " ")
        body = f"Here’s the next step for {topic}: "
        if offer:
            body += f"I’m anchoring the draft on your confirmed “{offer}” offer, "
        else:
            body += "I’m leaving price and schedule as approval fields, "
        body += "then formatting the customer copy for confirmation."
        return body, "Explicit commitment advances the existing plan without re-qualifying."
    if kind == "renewal_due":
        plan = payload.get("plan") or (
            state.merchant.get("subscription", {}).get("plan")
            if state.merchant
            else None
        )
        amount = payload.get("renewal_amount")
        body = f"Here’s the next step: review the {plan or 'subscription'} renewal"
        if amount is not None:
            body += f" at ₹{amount:,}" if isinstance(amount, int) else f" at ₹{amount}"
        body += ". No charge or renewal is assumed until final confirmation."
        return body, "Acceptance advances to renewal confirmation without claiming a charge."

    if _is_hinglish(message):
        body = (
            "Done—ab seedha action mode mein jaa rahe hain. Main confirmed account "
            "facts se draft bana kar next confirmation copy dungi."
        )
    else:
        body = (
            "Done—moving to action now. I’m preparing the requested draft from the "
            "confirmed account facts; the next step is the confirmation copy."
        )
    return body, "Explicit commitment switches immediately from qualification to action."


def _source_response(state: ConversationState) -> tuple[str, str]:
    item = _digest_item(state)
    if not item:
        return (
            "I don’t have a confirmed source attached to this conversation, so I "
            "won’t invent one.",
            "No source exists in the stored context.",
        )
    source = repair_mojibake(str(item.get("source", ""))).strip()
    title = repair_mojibake(str(item.get("title", "the referenced item"))).strip()
    if not source or re.search(r"https?://|www\.", source, re.IGNORECASE):
        return (
            f"The confirmed reference is “{title}”. Its source is not available as "
            "safe message text, so I won’t substitute one.",
            "Matched the referenced item but did not expose a URL.",
        )
    return (
        f"Source: {source}. The matched reference is “{title}”.",
        "Returned the exact source and title from category context.",
    )


def _price_response(state: ConversationState) -> tuple[str, str]:
    facts: list[str] = []
    offer = _active_offer(state)
    if offer:
        facts.append(f"Current active offer: “{offer}”")
    payload = state.trigger.get("payload", {}) if state.trigger else {}
    amount = payload.get("renewal_amount")
    if amount is not None:
        rendered = f"₹{amount:,}" if isinstance(amount, int) else f"₹{amount}"
        facts.append(f"renewal amount: {rendered}")
    if not facts:
        return (
            "I don’t have a confirmed price in this conversation, so I won’t guess. "
            "The merchant should confirm price before anything is published.",
            "No grounded price was available.",
        )
    return ". ".join(facts) + ".", "Returned only stored offer or renewal pricing."


def _question_response(
    state: ConversationState, message: str
) -> tuple[str, str]:
    normalized = normalize_message(message)
    if any(word in normalized for word in ("source", "citation", "paper", "study")):
        return _source_response(state)
    if any(word in normalized for word in ("price", "cost", "amount", "kitna")):
        return _price_response(state)
    return (
        "I don’t have that confirmed detail in the available account information, "
        "so I won’t guess. I can help with the Google profile, current offers, "
        "campaign drafts, and customer follow-ups.",
        "Stayed within available context instead of fabricating an answer.",
    )


def _defer_seconds(message: str) -> int:
    normalized = normalize_message(message)
    if "tomorrow" in normalized or "kal " in f"{normalized} ":
        return 86_400
    if "next week" in normalized:
        return 604_800
    if "hour" in normalized:
        return 3_600
    return 1_800


def _engaged_response(
    state: ConversationState, message: str
) -> tuple[str, str]:
    clean = repair_mojibake(re.sub(r"https?://\S+|www\.\S+", "", message))
    clean = re.sub(r"\s+", " ", clean).strip()[:120]
    if not clean:
        return (
            "Got it. I’ll use the confirmed account facts for the next draft.",
            "Acknowledged the merchant without adding unsupported detail.",
        )
    return (
        f"Got it—using “{clean}” as the anchor. Here’s the next step: I’ll draft "
        "one concise customer message around it and leave any unconfirmed price or "
        "schedule for approval.",
        "Converted the merchant's answer into an immediate drafting action.",
    )


def _avoid_repetition(
    state: ConversationState, body: str, rationale: str
) -> dict[str, Any]:
    prior_outbound = {
        str(turn.get("message", "")).strip()
        for turn in state.turns
        if turn.get("from_role") in {"vera", "merchant_on_behalf"}
    }
    if body.strip() in prior_outbound:
        return {
            "action": "end",
            "rationale": "The same response was already sent; ending to avoid repetition.",
        }
    return {
        "action": "send",
        "body": body,
        "cta": "none",
        "rationale": rationale,
    }


def respond(
    state: ConversationState, merchant_message: str
) -> dict[str, Any]:
    """Return the next synchronous move for a merchant or customer reply."""

    intent = classify_reply(merchant_message, state.repeated_inbound_count)
    if intent == ReplyIntent.STOP:
        return {
            "action": "end",
            "rationale": "Explicit rejection, unsubscribe, or hostility; stopped immediately.",
        }
    if intent == ReplyIntent.AUTO_REPLY:
        return {
            "action": "end",
            "rationale": "Canned or repeated automated reply detected; no further turns burned.",
        }
    if intent == ReplyIntent.DEFER:
        return {
            "action": "wait",
            "wait_seconds": _defer_seconds(merchant_message),
            "rationale": "The participant asked for time; respecting the requested pause.",
        }
    if intent == ReplyIntent.OFF_TOPIC:
        body = (
            "I can help with magicpin, Google Business Profile, offers, campaigns, "
            "and customer follow-ups, but not GST, tax, or legal filing. Please use "
            "a qualified professional for that."
        )
        return _avoid_repetition(
            state,
            body,
            "Politely stayed within product scope and gave a safe boundary.",
        )
    if intent == ReplyIntent.THANKS:
        return {
            "action": "end",
            "rationale": "Acknowledgement contained no pending request; closed cleanly.",
        }
    if intent == ReplyIntent.COMMITMENT:
        body, rationale = _action_response(state, merchant_message)
        return _avoid_repetition(state, body, rationale)
    if intent == ReplyIntent.QUESTION:
        body, rationale = _question_response(state, merchant_message)
        return _avoid_repetition(state, body, rationale)

    body, rationale = _engaged_response(state, merchant_message)
    return _avoid_repetition(state, body, rationale)
