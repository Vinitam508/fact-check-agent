from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Callable


class CompositionError(ValueError):
    """Raised when required context is missing or internally inconsistent."""


def _nested(data: dict[str, Any], *path: str, default: Any = None) -> Any:
    value: Any = data
    for key in path:
        if not isinstance(value, dict) or key not in value:
            return default
        value = value[key]
    return value


def _humanize(value: str) -> str:
    return value.replace("_", " ").replace(":", " ").strip()


def repair_mojibake(value: str) -> str:
    """Repair isolated UTF-8 sequences that were decoded as Windows-1252."""
    repaired: list[str] = []
    index = 0
    while index < len(value):
        if value[index] not in {"Ã", "â", "ð"}:
            repaired.append(value[index])
            index += 1
            continue
        for width in range(min(4, len(value) - index), 1, -1):
            candidate = value[index : index + width]
            try:
                decoded = candidate.encode("cp1252").decode("utf-8")
            except (UnicodeEncodeError, UnicodeDecodeError):
                continue
            repaired.append(decoded)
            index += width
            break
        else:
            repaired.append(value[index])
            index += 1
    return "".join(repaired)


def _number(value: Any) -> str:
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, int):
        return f"{value:,}"
    if isinstance(value, float):
        return f"{value:,.2f}".rstrip("0").rstrip(".")
    return str(value)


def _percent(value: Any) -> str | None:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    percentage = value * 100 if abs(value) <= 1 else value
    return f"{percentage:+.0f}%" if percentage != 0 else "0%"


def _date(value: Any, *, include_time: bool = False) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return value
    result = f"{parsed.day} {parsed.strftime('%b %Y')}"
    if include_time and (parsed.hour or parsed.minute):
        hour = parsed.hour % 12 or 12
        result += f", {hour}:{parsed.minute:02d} {parsed.strftime('%p')}"
    return result


def _digest_item(category: dict[str, Any], item_id: Any) -> dict[str, Any] | None:
    digest = category.get("digest", [])
    if item_id:
        for item in digest:
            if isinstance(item, dict) and item.get("id") == item_id:
                return item
    return next((item for item in digest if isinstance(item, dict)), None)


def _active_offer(merchant: dict[str, Any]) -> str | None:
    for offer in merchant.get("offers", []):
        if isinstance(offer, dict) and offer.get("status") == "active":
            title = offer.get("title")
            if isinstance(title, str) and title.strip():
                return title.strip()
    return None


def _owner_name(merchant: dict[str, Any], category_slug: str) -> str:
    owner = _nested(merchant, "identity", "owner_first_name")
    if not isinstance(owner, str) or not owner.strip():
        business = _nested(merchant, "identity", "name", default="there")
        return str(business).strip()
    owner = owner.strip()
    if category_slug == "dentists" and not owner.lower().startswith("dr"):
        return f"Dr. {owner}"
    return owner


def _customer_name(customer: dict[str, Any]) -> str:
    name = _nested(customer, "identity", "name", default="there")
    if not isinstance(name, str) or not name.strip() or name.startswith("("):
        return "there"
    return name.split(" (", 1)[0].strip()


def _business_name(merchant: dict[str, Any]) -> str:
    name = _nested(merchant, "identity", "name", default="the business")
    return str(name).strip()


def _merchant_team_label(merchant: dict[str, Any]) -> str:
    category = str(merchant.get("category_slug", ""))
    if category == "dentists":
        return "clinic"
    if category == "salons":
        return "salon"
    if category == "restaurants":
        return "restaurant"
    if category == "gyms":
        return "studio" if "yoga" in _business_name(merchant).lower() else "gym"
    if category == "pharmacies":
        return "pharmacy"
    return "team"


def _hi_en_customer(customer: dict[str, Any] | None) -> bool:
    preference = _nested(customer or {}, "identity", "language_pref", default="")
    return "hi" in str(preference).lower()


def _binary_cta(action: str, *, hi_en: bool = False) -> str:
    if hi_en:
        return f"{action} YES reply karein, ya STOP."
    return f"{action} Reply YES or STOP."


def _fact_summary(merchant: dict[str, Any]) -> str | None:
    performance = merchant.get("performance", {})
    views = performance.get("views")
    calls = performance.get("calls")
    if isinstance(views, (int, float)) and isinstance(calls, (int, float)):
        return f"Your 30-day profile shows {_number(views)} views and {_number(calls)} calls."
    locality = _nested(merchant, "identity", "locality")
    if locality:
        return f"This is for your {locality} listing."
    return None


def _research_message(
    category: dict[str, Any],
    merchant: dict[str, Any],
    trigger: dict[str, Any],
) -> tuple[str, str, str]:
    payload = trigger.get("payload", {})
    item = _digest_item(
        category,
        payload.get("top_item_id")
        or payload.get("digest_item_id")
        or payload.get("alert_id"),
    )
    name = _owner_name(merchant, category.get("slug", ""))
    if not item:
        fact = _fact_summary(merchant)
        body = f"{name}, a new category research update is ready."
        if fact:
            body += f" {fact}"
        body += " " + _binary_cta("Want a short, business-specific summary?")
        return body, "binary", "Research trigger grounded in merchant performance."

    source = item.get("source")
    title = item.get("title") or "A new category research item"
    trial_n = item.get("trial_n")
    evidence = f"{_number(trial_n)}-participant evidence: " if trial_n else ""
    body = f"{name}, worth a look: {evidence}{title}."
    if item.get("summary"):
        body += f" {item['summary']}"
    if source:
        body += f" Source: {source}."
    body += " " + _binary_cta("Want me to turn it into a customer-ready WhatsApp draft?")
    return body, "binary", f"Uses category digest item {item.get('id', 'provided')} and its source."


def _compliance_message(
    category: dict[str, Any],
    merchant: dict[str, Any],
    trigger: dict[str, Any],
) -> tuple[str, str, str]:
    payload = trigger.get("payload", {})
    item = _digest_item(
        category,
        payload.get("top_item_id")
        or payload.get("digest_item_id")
        or payload.get("alert_id"),
    )
    name = _owner_name(merchant, category.get("slug", ""))
    title = item.get("title") if item else "A compliance update needs review"
    source = item.get("source") if item else None
    deadline = _date(payload.get("deadline_iso"))
    body = f"{name}, compliance heads-up: {title}."
    if deadline:
        body += f" Deadline: {deadline}."
    if source:
        body += f" Source: {source}."
    if item and item.get("actionable"):
        body += f" Practical step: {item['actionable']}."
    body += " " + _binary_cta("Want me to draft a one-page checklist?")
    return body, "binary", "Compliance trigger uses only the matched digest and deadline."


def _supply_alert_message(
    category: dict[str, Any],
    merchant: dict[str, Any],
    trigger: dict[str, Any],
) -> tuple[str, str, str]:
    payload = trigger.get("payload", {})
    name = _owner_name(merchant, category.get("slug", ""))
    molecule = payload.get("molecule", "medicine")
    batches = [str(value) for value in payload.get("affected_batches", [])]
    manufacturer = payload.get("manufacturer")
    item = _digest_item(category, payload.get("alert_id"))
    body = f"{name}, urgent stock check: {molecule}"
    if batches:
        body += f" batches {', '.join(batches)}"
    if manufacturer:
        body += f" from {manufacturer}"
    body += " are under a recall alert."
    if item and item.get("source"):
        body += f" Source: {item['source']}."
    body += " " + _binary_cta(
        "Want a customer notice and replacement workflow drafted?"
    )
    return body, "binary", "Supply alert preserves provided molecule, batches, and source."


def _cde_message(
    category: dict[str, Any],
    merchant: dict[str, Any],
    trigger: dict[str, Any],
) -> tuple[str, str, str]:
    payload = trigger.get("payload", {})
    item = _digest_item(category, payload.get("digest_item_id"))
    name = _owner_name(merchant, category.get("slug", ""))
    title = item.get("title") if item else "A continuing-education opportunity"
    credits = payload.get("credits", item.get("credits") if item else None)
    fee = payload.get("fee")
    event_date = _date(item.get("date"), include_time=True) if item else None
    body = f"{name}, CDE option: {title}."
    if credits is not None:
        body += f" {_number(credits)} credits."
    if fee:
        body += f" Fee: {_humanize(str(fee))}."
    if event_date:
        body += f" Date: {event_date}."
    if item and item.get("source"):
        body += f" Source: {item['source']}."
    body += " " + _binary_cta("Want the registration details and key takeaways?")
    return body, "binary", "CDE message uses the matched event, credits, fee, and source."


def _performance_message(
    category: dict[str, Any],
    merchant: dict[str, Any],
    trigger: dict[str, Any],
) -> tuple[str, str, str]:
    payload = trigger.get("payload", {})
    kind = trigger.get("kind", "")
    name = _owner_name(merchant, category.get("slug", ""))
    metric = _humanize(str(payload.get("metric", "performance")))
    delta = _percent(payload.get("delta_pct"))
    window = payload.get("window")
    direction = "up" if kind == "perf_spike" else "down"
    if delta is None:
        movement = "increase" if kind == "perf_spike" else "dip"
        body = f"{name}, a performance {movement} follow-up is ready."
        fact = _fact_summary(merchant)
        if fact:
            body += f" {fact}"
        body += " " + _binary_cta(
            "Want me to compare the new data before recommending an action?"
        )
        return (
            body,
            "binary",
            "Missing delta fell back to current merchant performance facts.",
        )
    verb = "are" if metric in {"calls", "views", "directions", "leads"} else "is"
    body = f"{name}, your {metric} {verb} {direction}"
    if delta:
        body += f" {delta.lstrip('+-')}"
    if window:
        body += f" over {window}"
    body += "."
    baseline = payload.get("vs_baseline")
    if baseline is not None:
        body += f" Comparison baseline: {_number(baseline)} {metric}."
    if payload.get("likely_driver"):
        body += f" Likely driver: {_humanize(str(payload['likely_driver']))}."
    if payload.get("is_expected_seasonal"):
        body += " This is marked as an expected seasonal movement."
    if payload.get("season_note"):
        body += f" Context: {_humanize(str(payload['season_note']))}."
    body += " " + _binary_cta("Want the next action drafted from this change?")
    return body, "binary", f"Uses the provided {metric} delta and comparison window."


def _renewal_message(
    category: dict[str, Any],
    merchant: dict[str, Any],
    trigger: dict[str, Any],
) -> tuple[str, str, str]:
    payload = trigger.get("payload", {})
    subscription = merchant.get("subscription", {})
    name = _owner_name(merchant, category.get("slug", ""))
    days = payload.get("days_remaining", subscription.get("days_remaining"))
    plan = payload.get("plan", subscription.get("plan"))
    amount = payload.get("renewal_amount")
    body = f"{name}, your {plan or 'subscription'} renewal"
    if days is not None:
        body += f" is due in {_number(days)} days"
    else:
        body += " needs attention"
    body += "."
    if amount is not None:
        body += f" Renewal amount: ₹{_number(amount)}."
    body += " " + _binary_cta("Want me to prepare the renewal step?")
    return body, "binary", "Renewal copy uses subscription status and trigger terms."


def _festival_message(
    category: dict[str, Any],
    merchant: dict[str, Any],
    trigger: dict[str, Any],
) -> tuple[str, str, str]:
    payload = trigger.get("payload", {})
    name = _owner_name(merchant, category.get("slug", ""))
    festival = payload.get("festival", "seasonal campaign window")
    event_date = _date(payload.get("date"))
    offer = _active_offer(merchant)
    body = f"{name}, {festival}"
    if event_date:
        body += f" is on {event_date}"
    body += "."
    if payload.get("days_until") is not None:
        body += f" There are {_number(payload['days_until'])} days to plan."
    if offer:
        body += f" Your active offer is “{offer}”."
        action = "Want a category-fit campaign draft using only this offer?"
    else:
        action = "Want a category-fit campaign draft for this window?"
    body += " " + _binary_cta(action)
    return body, "binary", "Seasonal message uses the event and merchant's active offer."


def _curious_ask_message(
    category: dict[str, Any],
    merchant: dict[str, Any],
    _trigger: dict[str, Any],
) -> tuple[str, str, str]:
    name = _owner_name(merchant, category.get("slug", ""))
    category_slug = str(category.get("slug", "business")).rstrip("s")
    body = (
        f"{name}, quick operator check: what has customers asked for most this week "
        f"at {_business_name(merchant)}? I’ll turn your answer into one Google post "
        f"and a reusable {category_slug} pricing reply."
    )
    return body, "open_ended", "Curiosity trigger asks one low-effort merchant question."


def _active_planning_message(
    category: dict[str, Any],
    merchant: dict[str, Any],
    trigger: dict[str, Any],
) -> tuple[str, str, str]:
    payload = trigger.get("payload", {})
    name = _owner_name(merchant, category.get("slug", ""))
    topic = _humanize(str(payload.get("intent_topic", "the plan")))
    offer = _active_offer(merchant)
    body = f"{name}, moving straight to action on {topic}."
    if offer:
        body += f" I’ll anchor the draft on your active “{offer}” offer"
    else:
        body += " I’ll draft the structure with price and schedule fields for your approval"
    body += ", then format the customer-facing copy. " + _binary_cta(
        "Want the first complete draft now?"
    )
    return body, "binary", "Explicit planning intent routes directly to action."


def _review_message(
    category: dict[str, Any],
    merchant: dict[str, Any],
    trigger: dict[str, Any],
) -> tuple[str, str, str]:
    payload = trigger.get("payload", {})
    name = _owner_name(merchant, category.get("slug", ""))
    theme = _humanize(str(payload.get("theme", "a recurring feedback pattern")))
    occurrences = payload.get("occurrences_30d")
    body = f"{name}, {theme} appeared"
    if occurrences is not None:
        body += f" in {_number(occurrences)} reviews over 30 days"
    body += "."
    if payload.get("common_quote"):
        body += f" Common wording: “{payload['common_quote']}”."
    body += " " + _binary_cta("Want a response template and corrective checklist?")
    return body, "binary", "Review message uses the observed theme, count, and quote."


def _milestone_message(
    category: dict[str, Any],
    merchant: dict[str, Any],
    trigger: dict[str, Any],
) -> tuple[str, str, str]:
    payload = trigger.get("payload", {})
    name = _owner_name(merchant, category.get("slug", ""))
    metric = _humanize(str(payload.get("metric", "milestone")))
    current = payload.get("value_now")
    target = payload.get("milestone_value")
    if current is not None:
        body = f"{name}, your {metric} is at {_number(current)}"
    else:
        body = f"{name}, a milestone follow-up is ready"
        fact = _fact_summary(merchant)
        if fact:
            body += f". {fact.rstrip('.')}"
    if target is not None:
        body += f" with {_number(target)} as the next mark"
    body += ". " + _binary_cta("Want a ready-to-publish milestone post?")
    return body, "binary", "Milestone message preserves current and target values."


def _merchant_winback_message(
    category: dict[str, Any],
    merchant: dict[str, Any],
    trigger: dict[str, Any],
) -> tuple[str, str, str]:
    payload = trigger.get("payload", {})
    name = _owner_name(merchant, category.get("slug", ""))
    days = payload.get(
        "days_since_expiry",
        _nested(merchant, "subscription", "days_since_expiry"),
    )
    dip = _percent(payload.get("perf_dip_pct"))
    lapsed = payload.get("lapsed_customers_added_since_expiry")
    body = f"{name}, your plan has been inactive"
    if days is not None:
        body += f" for {_number(days)} days"
    body += "."
    if dip:
        body += f" Performance fell {dip.lstrip('+-')} after expiry."
    if lapsed is not None:
        body += f" {_number(lapsed)} customers were added to the lapsed group."
    body += " " + _binary_cta("Want a recovery plan before deciding on renewal?")
    return body, "binary", "Winback uses expiry, performance, and lapse facts only."


def _gbp_message(
    category: dict[str, Any],
    merchant: dict[str, Any],
    trigger: dict[str, Any],
) -> tuple[str, str, str]:
    payload = trigger.get("payload", {})
    name = _owner_name(merchant, category.get("slug", ""))
    uplift = _percent(payload.get("estimated_uplift_pct"))
    path = _humanize(str(payload.get("verification_path", "Google verification")))
    body = f"{name}, your Google Business Profile is still unverified."
    if uplift:
        body += (
            f" The provided estimate is {uplift.lstrip('+')} visibility uplift "
            "after verification."
        )
    body += f" Available route: {path}. "
    body += _binary_cta("Want the verification steps in order?")
    return body, "binary", "GBP message uses verification status, path, and supplied estimate."


def _competitor_message(
    category: dict[str, Any],
    merchant: dict[str, Any],
    trigger: dict[str, Any],
) -> tuple[str, str, str]:
    payload = trigger.get("payload", {})
    name = _owner_name(merchant, category.get("slug", ""))
    competitor = payload.get("competitor_name", "A new nearby competitor")
    distance = payload.get("distance_km")
    opened = _date(payload.get("opened_date"))
    body = f"{name}, {competitor}"
    if distance is not None:
        body += f" opened {_number(distance)} km away"
    else:
        body += " has appeared in your local market"
    if opened:
        body += f" on {opened}"
    body += "."
    if payload.get("their_offer"):
        body += f" Their listed offer is “{payload['their_offer']}”."
    elif _active_offer(merchant):
        body += f" Your current listed offer is “{_active_offer(merchant)}”."
    else:
        fact = _fact_summary(merchant)
        if fact:
            body += f" {fact}"
    body += " " + _binary_cta(
        "Want a fact-only comparison against your current listing?"
    )
    return body, "binary", "Competitor alert uses only supplied identity, distance, and offer."


def _ipl_message(
    category: dict[str, Any],
    merchant: dict[str, Any],
    trigger: dict[str, Any],
) -> tuple[str, str, str]:
    payload = trigger.get("payload", {})
    name = _owner_name(merchant, category.get("slug", ""))
    match = payload.get("match", "today's match")
    venue = payload.get("venue")
    match_time = _date(payload.get("match_time_iso"), include_time=True)
    offer = _active_offer(merchant)
    body = f"{name}, {match}"
    if venue:
        body += f" at {venue}"
    if match_time:
        body += f" is scheduled for {match_time}"
    body += "."
    digest = next(
        (
            item
            for item in category.get("digest", [])
            if isinstance(item, dict) and item.get("id") == "d_2026W17_ipl_window"
        ),
        None,
    )
    if digest and digest.get("summary"):
        body += f" Category signal: {digest['summary']}"
    if offer:
        body += f" Your active offer is “{offer}”."
    body += " " + _binary_cta("Want the match-day copy drafted?")
    return body, "binary", "Match message combines trigger facts with sourced category guidance."


def _seasonal_category_message(
    category: dict[str, Any],
    merchant: dict[str, Any],
    trigger: dict[str, Any],
) -> tuple[str, str, str]:
    payload = trigger.get("payload", {})
    name = _owner_name(merchant, category.get("slug", ""))
    season = _humanize(str(payload.get("season", "the current season")))
    trends = []
    for value in payload.get("trends", []):
        trend = _humanize(str(value))
        trend = re.sub(r"([+-]\d+(?:\.\d+)?)$", r"\1%", trend)
        trends.append(trend)
    body = f"{name}, {season} demand is shifting."
    if trends:
        body += f" Provided signals: {', '.join(trends)}."
    season_key = season.split(" ", 1)[0].lower()
    seasonal_item = next(
        (
            item
            for item in category.get("digest", [])
            if isinstance(item, dict)
            and item.get("kind") == "seasonal"
            and season_key in str(item.get("title", "")).lower()
        ),
        None,
    )
    if seasonal_item and seasonal_item.get("source"):
        body += f" Source: {seasonal_item['source']}."
    body += " " + _binary_cta("Want a shelf or campaign checklist from these signals?")
    return body, "binary", "Seasonal message preserves each supplied demand signal."


def _dormancy_message(
    category: dict[str, Any],
    merchant: dict[str, Any],
    trigger: dict[str, Any],
) -> tuple[str, str, str]:
    payload = trigger.get("payload", {})
    name = _owner_name(merchant, category.get("slug", ""))
    days = payload.get("days_since_last_merchant_message")
    body = f"{name}, it has been"
    body += f" {_number(days)} days" if days is not None else " a while"
    body += " since our last planning conversation."
    if payload.get("last_topic"):
        body += f" The last topic was {_humanize(str(payload['last_topic']))}."
    fact = _fact_summary(merchant)
    if fact:
        body += f" {fact}"
    body += " What is the one business task you want off your plate this week?"
    return body, "open_ended", "Dormancy trigger reopens with one merchant-led question."


def _customer_recall_message(
    merchant: dict[str, Any],
    trigger: dict[str, Any],
    customer: dict[str, Any],
) -> tuple[str, str, str]:
    payload = trigger.get("payload", {})
    name = _customer_name(customer)
    business = _business_name(merchant)
    due_date = _date(payload.get("due_date"))
    service = _humanize(str(payload.get("service_due", "follow-up")))
    body = f"Hi {name}, {business} here. Your {service} is due"
    if due_date:
        body += f" on {due_date}"
    body += "."
    slots = [
        str(slot.get("label"))
        for slot in payload.get("available_slots", [])
        if isinstance(slot, dict) and slot.get("label")
    ]
    if slots:
        body += f" Available options: {' or '.join(slots[:2])}."
    offer = _active_offer(merchant)
    if offer:
        body += f" Current listed offer: “{offer}”."
    body += " " + _binary_cta(
        f"Want the {_merchant_team_label(merchant)} to confirm a suitable slot?",
        hi_en=_hi_en_customer(customer),
    )
    return body, "binary", "Recall uses due service, offered slots, and listed merchant offer."


def _customer_refill_message(
    merchant: dict[str, Any],
    trigger: dict[str, Any],
    customer: dict[str, Any],
) -> tuple[str, str, str]:
    payload = trigger.get("payload", {})
    name = _customer_name(customer)
    business = _business_name(merchant)
    molecules = [str(value) for value in payload.get("molecule_list", [])]
    run_out = _date(payload.get("stock_runs_out_iso"))
    if merchant.get("category_slug") != "pharmacies" and not molecules:
        body = (
            f"Hi {name}, {business} here. A follow-up reminder is active, but no "
            "confirmed service or date was included."
        )
        body += " " + _binary_cta(
            f"Want the {_merchant_team_label(merchant)} to contact you with verified details?",
            hi_en=_hi_en_customer(customer),
        )
        return (
            body,
            "binary",
            "Incompatible refill placeholder fell back to a category-safe follow-up.",
        )

    body = f"Namaste {name}, {business} here. "
    body += "Your monthly medicines" if molecules else "Your refill follow-up"
    if molecules:
        body += f" ({', '.join(molecules)})"
    if run_out:
        body += f" are expected to run out on {run_out}"
    body += "."
    if payload.get("delivery_address_saved"):
        body += (
            " A delivery address is saved; stock, dose, brand, and price still "
            "need confirmation."
        )
    body += " " + _binary_cta(
        f"Want the {_merchant_team_label(merchant)} to confirm the refill?",
        hi_en=_hi_en_customer(customer),
    )
    return body, "binary", "Refill reminder avoids assuming stock, dosage, brand, or price."


def _customer_trial_message(
    merchant: dict[str, Any],
    trigger: dict[str, Any],
    customer: dict[str, Any],
) -> tuple[str, str, str]:
    payload = trigger.get("payload", {})
    name = _customer_name(customer)
    business = _business_name(merchant)
    trial_date = _date(payload.get("trial_date"))
    body = f"Hi {name}, {business} here, following up on your trial"
    if trial_date:
        body += f" from {trial_date}"
    body += "."
    options = [
        str(option.get("label"))
        for option in payload.get("next_session_options", [])
        if isinstance(option, dict) and option.get("label")
    ]
    if options:
        body += f" Next available option: {options[0]}."
    body += " " + _binary_cta(
        "Want us to hold it?",
        hi_en=_hi_en_customer(customer),
    )
    return body, "binary", "Trial follow-up uses only the trial date and supplied session."


def _customer_lapse_message(
    merchant: dict[str, Any],
    trigger: dict[str, Any],
    customer: dict[str, Any],
) -> tuple[str, str, str]:
    payload = trigger.get("payload", {})
    name = _customer_name(customer)
    business = _business_name(merchant)
    days = payload.get("days_since_last_visit")
    focus = payload.get("previous_focus")
    body = f"Hi {name}, {business} here. It has been"
    body += f" {_number(days)} days" if days is not None else " a while"
    body += " since your last visit—no pressure."
    if focus:
        body += f" Your earlier focus was {_humanize(str(focus))}."
    body += " " + _binary_cta(
        "Want a simple restart option?",
        hi_en=_hi_en_customer(customer),
    )
    return body, "binary", "Winback uses lapse timing and prior focus without inventing an offer."


def _customer_wedding_message(
    merchant: dict[str, Any],
    trigger: dict[str, Any],
    customer: dict[str, Any],
) -> tuple[str, str, str]:
    payload = trigger.get("payload", {})
    name = _customer_name(customer)
    business = _business_name(merchant)
    wedding = _date(payload.get("wedding_date"))
    trial = _date(payload.get("trial_completed"))
    body = f"Hi {name}, {business} here."
    if trial:
        body += f" Following up after your {trial} bridal trial."
    if wedding:
        body += f" Your wedding date is {wedding}."
    if payload.get("days_to_wedding") is not None:
        body += f" That is {_number(payload['days_to_wedding'])} days away."
    body += " " + _binary_cta(
        "Want a prep timeline with prices confirmed before booking?",
        hi_en=_hi_en_customer(customer),
    )
    return (
        body,
        "binary",
        "Bridal follow-up uses trial and wedding dates without inventing a package.",
    )


def _appointment_message(
    merchant: dict[str, Any],
    trigger: dict[str, Any],
    customer: dict[str, Any],
) -> tuple[str, str, str]:
    payload = trigger.get("payload", {})
    name = _customer_name(customer)
    business = _business_name(merchant)
    appointment = _date(
        payload.get("appointment_at") or payload.get("appointment_date"),
        include_time=True,
    )
    body = f"Hi {name}, {business} here. Your appointment is tomorrow"
    if appointment:
        body += f" ({appointment})"
    body += ". " + _binary_cta(
        "Please confirm the appointment.",
        hi_en=_hi_en_customer(customer),
    )
    return body, "binary", "Appointment reminder states only the supplied schedule."


def _generic_merchant_message(
    category: dict[str, Any],
    merchant: dict[str, Any],
    trigger: dict[str, Any],
) -> tuple[str, str, str]:
    kind = _humanize(str(trigger.get("kind", "business update")))
    name = _owner_name(merchant, category.get("slug", ""))
    body = f"{name}, a {kind} update is active for {_business_name(merchant)}."
    fact = _fact_summary(merchant)
    if fact:
        body += f" {fact}"
    body += " " + _binary_cta("Want a grounded next-step draft?")
    return body, "binary", f"Safe fallback for trigger kind {trigger.get('kind', 'unknown')}."


def _generic_customer_message(
    merchant: dict[str, Any],
    trigger: dict[str, Any],
    customer: dict[str, Any],
) -> tuple[str, str, str]:
    kind = _humanize(str(trigger.get("kind", "follow-up")))
    name = _customer_name(customer)
    body = (
        f"Hi {name}, {_business_name(merchant)} here with a {kind} follow-up. "
        + _binary_cta(
            "Want the team to contact you with the confirmed details?",
            hi_en=_hi_en_customer(customer),
        )
    )
    return (
        body,
        "binary",
        f"Safe customer fallback for trigger kind {trigger.get('kind', 'unknown')}.",
    )


MERCHANT_HANDLERS: dict[
    str,
    Callable[
        [dict[str, Any], dict[str, Any], dict[str, Any]],
        tuple[str, str, str],
    ],
] = {
    "research_digest": _research_message,
    "regulation_change": _compliance_message,
    "cde_opportunity": _cde_message,
    "supply_alert": _supply_alert_message,
    "perf_dip": _performance_message,
    "perf_spike": _performance_message,
    "seasonal_perf_dip": _performance_message,
    "renewal_due": _renewal_message,
    "festival_upcoming": _festival_message,
    "curious_ask_due": _curious_ask_message,
    "active_planning_intent": _active_planning_message,
    "review_theme_emerged": _review_message,
    "milestone_reached": _milestone_message,
    "winback_eligible": _merchant_winback_message,
    "gbp_unverified": _gbp_message,
    "competitor_opened": _competitor_message,
    "ipl_match_today": _ipl_message,
    "category_seasonal": _seasonal_category_message,
    "dormant_with_vera": _dormancy_message,
}


CUSTOMER_HANDLERS: dict[
    str,
    Callable[
        [dict[str, Any], dict[str, Any], dict[str, Any]],
        tuple[str, str, str],
    ],
] = {
    "recall_due": _customer_recall_message,
    "chronic_refill_due": _customer_refill_message,
    "trial_followup": _customer_trial_message,
    "customer_lapsed_soft": _customer_lapse_message,
    "customer_lapsed_hard": _customer_lapse_message,
    "wedding_package_followup": _customer_wedding_message,
    "appointment_tomorrow": _appointment_message,
}


def _validate_contexts(
    category: dict[str, Any],
    merchant: dict[str, Any],
    trigger: dict[str, Any],
    customer: dict[str, Any] | None,
) -> None:
    merchant_id = merchant.get("merchant_id")
    trigger_merchant = trigger.get("merchant_id") or _nested(
        trigger, "payload", "merchant_id"
    )
    if not merchant_id:
        raise CompositionError("merchant.merchant_id is required")
    if trigger_merchant and trigger_merchant != merchant_id:
        raise CompositionError("trigger merchant_id does not match merchant")

    slug = category.get("slug")
    if not slug or merchant.get("category_slug") != slug:
        raise CompositionError("category slug does not match merchant")

    scope = trigger.get("scope")
    if scope not in {"merchant", "customer"}:
        raise CompositionError("trigger.scope must be merchant or customer")
    if scope == "customer":
        if not customer:
            raise CompositionError("customer context is required for customer scope")
        if customer.get("merchant_id") != merchant_id:
            raise CompositionError("customer merchant_id does not match merchant")
        trigger_customer = trigger.get("customer_id")
        if trigger_customer and trigger_customer != customer.get("customer_id"):
            raise CompositionError("trigger customer_id does not match customer")


def _validate_body(body: str, category: dict[str, Any]) -> str:
    body = repair_mojibake(re.sub(r"\s+", " ", body).strip())
    if not body:
        raise CompositionError("composer produced an empty body")
    if re.search(r"https?://|www\.", body, flags=re.IGNORECASE):
        raise CompositionError("URLs are not allowed in composed messages")
    if "placeholder" in body.lower():
        raise CompositionError("internal placeholder leaked into message")
    taboos = _nested(category, "voice", "vocab_taboo", default=[])
    for taboo in taboos:
        if isinstance(taboo, str) and taboo.lower() in body.lower():
            raise CompositionError(f"category taboo leaked into message: {taboo}")
    return body


def compose(
    category: dict[str, Any],
    merchant: dict[str, Any],
    trigger: dict[str, Any],
    customer: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compose a deterministic, context-grounded first-touch action."""

    _validate_contexts(category, merchant, trigger, customer)
    scope = trigger["scope"]
    kind = str(trigger.get("kind", "business_update"))

    if scope == "customer":
        assert customer is not None
        handler = CUSTOMER_HANDLERS.get(kind, _generic_customer_message)
        body, cta, rationale = handler(merchant, trigger, customer)
        send_as = "merchant_on_behalf"
        recipient_name = _customer_name(customer)
    else:
        handler = MERCHANT_HANDLERS.get(kind, _generic_merchant_message)
        body, cta, rationale = handler(category, merchant, trigger)
        send_as = "vera"
        recipient_name = _owner_name(merchant, category["slug"])

    body = _validate_body(body, category)
    suppression_key = str(
        trigger.get("suppression_key") or f"trigger:{trigger.get('id', kind)}"
    )
    template_kind = re.sub(r"[^a-z0-9_]+", "_", kind.lower()).strip("_")
    return {
        "body": body,
        "cta": cta,
        "send_as": send_as,
        "suppression_key": suppression_key,
        "rationale": rationale,
        "template_name": f"vera_{template_kind or 'update'}_v1",
        "template_params": [recipient_name, body],
    }
