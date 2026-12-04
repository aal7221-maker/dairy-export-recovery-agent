"""Presentation helpers for the web UI: plain-language status, suggested path, timeline, dashboard.

Pure functions over stored run results; no business rules live here.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from .bizdays import parse_date
from .models import CONDITIONAL, FEASIBLE
from .store import Store

# outcome -> (short label, plain-language sentence, tone, icon)
STATUS = {
    "HOLD_RECOMMENDED": ("Hold", "This shipment cannot go as planned. Choose a recovery path.", "crit", "⛔"),
    "HUMAN_DECISION_REQUIRED": (
        "Decision needed",
        "No option works yet on verified data. A person has to decide what to do.",
        "warn",
        "⚠",
    ),
    "RECOVERABLE_WITH_DELAY": ("Recoverable with delay", "A workable path exists, but departure moves.", "info", "↻"),
    "RECOVERABLE": ("Recoverable", "The original departure can be kept if the action happens in time.", "ok", "✓"),
    "RESOLVED": ("On track", "No open exceptions on current records. Monitoring continues.", "ok", "✓"),
}
FEASIBILITY = {
    "feasible": ("Workable", "ok", "✓"),
    "conditional": ("Conditional", "info", "◐"),
    "blocked": ("Blocked", "muted", "✕"),
    "unsupported": ("Not supported", "muted", "?"),
}
MILESTONES = {
    "printer_order": "Order packaging print",
    "film_arrival": "Packaging film arrives",
    "pack": "Product packed",
    "cert_prep_start_by": "Start certificate paperwork",
    "cert_submit": "Submit certificate request",
    "cert_signed_est": "Certificate signed (est.)",
    "etd": "Vessel departs",
    "balance_etd": "Balance departs",
}
SOON_DAYS = 5
NO_DELAY, NO_COST = 999, 1e12

# Route stages of an export shipment and the finding codes that put each one at risk.
STAGES = (
    ("production", "Production", "factory", {"LABEL_PLANT_MISMATCH", "CERT_PLANT_MISMATCH", "CONFLICTING_EVIDENCE"}),
    (
        "packaging",
        "Packaging & label",
        "package",
        {
            "LABEL_NOT_APPROVED",
            "PACKAGING_LATE",
            "PACKAGING_INVENTORY_AT_RISK",
            "GTIN_IMPACT_UNDETERMINED",
            "NEW_GTIN_REQUIRED",
        },
    ),
    ("certificate", "Export certificate", "file", {"CERT_LEAD_TIME_INSUFFICIENT", "CERT_PLANT_MISMATCH"}),
    ("departure", "Port & sailing", "anchor", set()),
    ("market", "Destination market", "flag", {"PLANT_NOT_ON_EXPORT_LIST"}),
)
NOTICES = {
    "ran": "Agent run complete.",
    "decided": "Decision recorded. Nothing was executed; owners act in their own systems.",
    "rechecked": "Re-checked against the updated records.",
    "edited": "Saved as a new version and the agent re-ran.",
    "emailed": "Email added and the agent re-ran.",
    "reset": "Shipment data restored to the original synthetic records.",
}


def status_for(outcome: str | None) -> dict[str, str]:
    label, sentence, tone, icon = STATUS.get(outcome or "", (outcome or "Running", "", "muted", "…"))
    return {"label": label, "sentence": sentence, "tone": tone, "icon": icon, "code": outcome or ""}


def feasibility_for(value: str) -> dict[str, str]:
    label, tone, icon = FEASIBILITY.get(value, (value, "muted", "?"))
    return {"label": label, "tone": tone, "icon": icon}


def days_until(target: str | None, today: str | date) -> int | None:
    if not target:
        return None
    return (parse_date(target) - parse_date(today)).days


def suggested_option(options: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Lowest delay, then lowest cost, then most time left to act. Workable options first, else conditional."""
    for wanted in (FEASIBLE, CONDITIONAL):
        pool = [o for o in options if o["feasibility"] == wanted and o.get("resulting_etd")]
        if pool:
            return min(
                pool,
                key=lambda o: (
                    NO_DELAY if o["delay_days"] is None else o["delay_days"],
                    NO_COST if o["est_cost_usd"] is None else o["est_cost_usd"],
                    -parse_date(o["latest_action_date"]).toordinal() if o["latest_action_date"] else 0,
                ),
            )
    return None


def timeline_steps(option: dict[str, Any] | None, today: str) -> list[dict[str, Any]]:
    """Ordered milestones of an option marked past / soon / upcoming, plus a 'today' marker."""
    if not option:
        return []
    steps = []
    for key, value in (option.get("timeline") or {}).items():
        if key not in MILESTONES:
            continue
        delta = days_until(value, today)
        state = "past" if delta < 0 else ("soon" if delta <= SOON_DAYS else "upcoming")
        steps.append({"key": key, "label": MILESTONES[key], "date": value, "in_days": delta, "state": state})
    steps.sort(key=lambda s: s["date"])
    insert_at = next((i for i, s in enumerate(steps) if s["in_days"] >= 0), len(steps))
    steps.insert(
        insert_at, {"key": "today", "label": "Today (simulated)", "date": today, "in_days": 0, "state": "today"}
    )
    return steps


def route_stages(findings: list[dict[str, Any]], shipment: dict[str, Any], suggested: dict | None) -> list[dict]:
    """Health of each stage of the export route, derived from the finding codes."""
    stages = []
    for key, label, icon, codes in STAGES:
        hits = [f for f in findings if f["code"] in codes]
        tone = "crit" if any(f["severity"] == "critical" for f in hits) else ("warn" if hits else "ok")
        if key == "departure" and findings:
            moves = suggested is None or (suggested.get("delay_days") or 0) > 0
            tone = "warn" if moves else "ok"
        detail = {
            "production": shipment.get("plant_id"),
            "departure": shipment.get("etd"),
            "market": shipment.get("destination"),
        }.get(key)
        note = (
            ", ".join(sorted({f["title"] for f in hits}))
            if hits
            else ("Departure moves on every workable path" if tone == "warn" else "No issues found")
        )
        stages.append({"key": key, "label": label, "icon": icon, "tone": tone, "detail": detail, "note": note})
    return stages


def deadline_meter(days_to_etd: int | None, act_by_in_days: int | None) -> int | None:
    """Where the act-by date falls between today (0%) and departure (100%)."""
    if not days_to_etd or days_to_etd <= 0 or act_by_in_days is None:
        return None
    return max(0, min(100, round(act_by_in_days / days_to_etd * 100)))


def run_view(run: dict[str, Any]) -> dict[str, Any]:
    result = run["result"]
    options = result.get("options", [])
    shipment = result.get("shipment") or {}
    suggested = suggested_option(options)
    findings = result.get("findings", [])
    days_to_etd = days_until(shipment.get("etd"), run["sim_now"])
    act_by_in_days = days_until(suggested["latest_action_date"], run["sim_now"]) if suggested else None
    return {
        "status": status_for(run.get("outcome")),
        "shipment": shipment,
        "days_to_etd": days_to_etd,
        "suggested": suggested,
        "act_by_in_days": act_by_in_days,
        "meter": deadline_meter(days_to_etd, act_by_in_days),
        "timeline": timeline_steps(suggested, run["sim_now"]),
        "stages": route_stages(findings, shipment, suggested),
        "critical": sum(1 for f in findings if f["severity"] == "critical"),
        "warnings": sum(1 for f in findings if f["severity"] != "critical"),
        "workable": sum(1 for o in options if o["feasibility"] == FEASIBLE),
        "feasibility": {o["option_id"]: feasibility_for(o["feasibility"]) for o in options},
    }


def dashboard(store: Store, scenarios: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """One card per scenario (its latest run) plus summary tiles, most urgent first."""
    cards = []
    for sid, scenario in scenarios.items():
        runs = store.list_runs(sid)
        run = store.get_run(runs[0]["run_id"]) if runs else None
        view = run_view(run) if run and run.get("outcome") else None
        cards.append({"sid": sid, "scenario": scenario, "run": run, "view": view})
    open_cards = [c for c in cards if c["view"] and c["view"]["status"]["code"] != "RESOLVED"]
    deadlines = sorted(
        (c["view"]["suggested"]["latest_action_date"], c["sid"])
        for c in open_cards
        if c["view"]["suggested"] and c["view"]["suggested"]["latest_action_date"]
    )
    urgency = {"crit": 0, "warn": 1, "info": 2, "ok": 3, "muted": 4}
    cards.sort(key=lambda c: (urgency[c["view"]["status"]["tone"]] if c["view"] else 5, c["sid"]))
    return {
        "cards": cards,
        "open_exceptions": sum(c["view"]["critical"] + c["view"]["warnings"] for c in open_cards),
        "awaiting_decision": sum(1 for c in cards if c["run"] and c["run"]["status"] == "AWAITING_HUMAN_REVIEW"),
        "nearest_deadline": {"date": deadlines[0][0], "sid": deadlines[0][1]} if deadlines else None,
        "not_run": sum(1 for c in cards if not c["run"]),
    }
