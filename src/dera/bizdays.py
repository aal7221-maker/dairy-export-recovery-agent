"""Business-day arithmetic (Mon-Fri, minus scenario holidays). Deterministic, no LLM."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date, timedelta

ONE_DAY = timedelta(days=1)


def parse_date(value: str | date) -> date:
    if isinstance(value, date):
        return value
    return date.fromisoformat(value[:10])


def make_holidays(values: Iterable[str]) -> frozenset[date]:
    return frozenset(parse_date(v) for v in values)


def is_business_day(day: date, holidays: frozenset[date]) -> bool:
    return day.weekday() < 5 and day not in holidays


def add_business_days(start: date, n: int, holidays: frozenset[date]) -> date:
    """Date that is n business days after start (n >= 0). n == 0 returns start."""
    if n < 0:
        return subtract_business_days(start, -n, holidays)
    current = start
    remaining = n
    while remaining > 0:
        current += ONE_DAY
        if is_business_day(current, holidays):
            remaining -= 1
    return current


def subtract_business_days(start: date, n: int, holidays: frozenset[date]) -> date:
    """Date that is n business days before start (n >= 0)."""
    current = start
    remaining = n
    while remaining > 0:
        current -= ONE_DAY
        if is_business_day(current, holidays):
            remaining -= 1
    return current
