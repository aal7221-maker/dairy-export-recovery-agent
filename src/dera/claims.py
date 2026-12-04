"""Deterministic verification of claims extracted from emails (by the demo or a live LLM).

A claim is accepted only if its quote appears verbatim in the message AND the quote itself supports
the claim's value and subject through a recognised pattern. This is deliberately conservative: a
genuine quote paired with an unsupported date, number or interpretation is rejected, and rejected
claims are shown to the reviewer instead of entering the rules.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import date

from .bizdays import parse_date
from .models import Claim, Record

MONTHS = {
    m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)
}
MONTH_DAY = re.compile(r"\b([A-Za-z]{3,9})\.?\s+(\d{1,2})\b")
DAY_MONTH = re.compile(r"\b(\d{1,2})\s+([A-Za-z]{3,9})\b")
ISO_DATE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")
ACTION_KEYWORDS = {
    "expedite_certificate_processing": re.compile(r"expedit", re.IGNORECASE),
    "use_old_packaging_with_sticker": re.compile(r"sticker", re.IGNORECASE),
}


def _resolve(month: str, day: str, sent: date) -> date | None:
    number = MONTHS.get(month[:3].lower())
    if number is None:
        return None
    try:
        candidate = date(sent.year, number, int(day))
    except ValueError:
        return None
    return candidate if candidate >= sent else date(sent.year + 1, number, int(day))


def dates_in(quote: str, sent: date) -> set[date]:
    """Every calendar date written in the quote, resolved against the date the email was sent."""
    found = {parse_date(d) for d in ISO_DATE.findall(quote)}
    found |= {d for m, day in MONTH_DAY.findall(quote) if (d := _resolve(m, day, sent))}
    found |= {d for day, m in DAY_MONTH.findall(quote) if (d := _resolve(m, day, sent))}
    return found


def _plant_named(quote: str, plant_id: str) -> bool:
    number = plant_id.removeprefix("P-")
    return bool(number) and bool(re.search(rf"\b(?:Plant\s+|P-){re.escape(number)}\b", quote, re.IGNORECASE))


def _check_date(claim: Claim, sent: date) -> str | None:
    try:
        value = parse_date(claim.value)
    except ValueError:
        return "value is not an ISO date"
    if value not in dates_in(claim.quote, sent):
        return f"quote does not state the date {claim.value}"
    if claim.claim_type == "maintenance_end_date" and not _plant_named(claim.quote, claim.subject):
        return f"quote does not name plant {claim.subject}"
    return None


def _check_review_days(claim: Claim, _sent: date) -> str | None:
    if not claim.value.isdigit():
        return "value is not a whole number"
    if not re.search(rf"\b{claim.value}\s+business\s+days?\b", claim.quote, re.IGNORECASE):
        return f"quote does not state {claim.value} business days"
    return None


def _check_inventory(claim: Claim, _sent: date) -> str | None:
    if not claim.value.isdigit():
        return "value is not a whole number"
    numbers = {n.replace(",", "") for n in re.findall(r"\d[\d,]*", claim.quote)}
    if claim.value not in numbers:
        return f"quote does not state the quantity {claim.value}"
    if claim.subject not in claim.quote:
        return f"quote does not name lot {claim.subject}"
    return None


def _check_plant_change(claim: Claim, _sent: date) -> str | None:
    if claim.subject not in claim.quote:
        return f"quote does not name order {claim.subject}"
    if not _plant_named(claim.quote, claim.value):
        return f"quote does not name plant {claim.value}"
    return None


def _check_action(claim: Claim, _sent: date) -> str | None:
    pattern = ACTION_KEYWORDS.get(claim.value)
    if pattern is None:
        return f"unknown proposed action {claim.value!r}"
    if not pattern.search(claim.quote):
        return f"quote does not propose {claim.value}"
    return None


CHECKS: dict[str, Callable[[Claim, date], str | None]] = {
    "maintenance_end_date": _check_date,
    "artwork_proof_date": _check_date,
    "legal_review_business_days": _check_review_days,
    "inventory_available": _check_inventory,
    "plant_change": _check_plant_change,
    "proposed_action": _check_action,
}


def verify_claim(claim: Claim, message: Record) -> str | None:
    """Return None if the claim is supported by its quote, else the reason it was rejected."""
    if claim.quote not in message.data["body"]:
        return "quote does not appear verbatim in the source message"
    check = CHECKS.get(claim.claim_type)
    if check is None:
        return f"unknown claim type {claim.claim_type!r}"
    return check(claim, parse_date(message.effective_at))
