"""Manual "what-if" input from the UI: edit a record or paste an email.

A manual edit never overwrites anything. It is saved as a new version of the record, marked as manual
entry with the person's name. Values that would grant an approval or market eligibility (QA/Legal
"approved", an added export-list establishment, an added approved market, a released COA) are stored
as *unverified*: the rules treat them as self-declared and never let them make an option feasible.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from .bizdays import parse_date
from .models import Record
from .store import Store

MAX_TEXT = 60
MAX_BODY = 5000
SAFE_TEXT = re.compile(r"^[A-Za-z0-9 _.\-/]+$")
TRISTATE = {"yes": True, "no": False, "unknown": None}


class ManualInputError(ValueError):
    pass


@dataclass(frozen=True)
class FieldSpec:
    name: str
    kind: str  # date | int | float | text | choice | list | tristate
    choices: tuple[str, ...] = ()
    optional: bool = False
    help: str = ""


EDITABLE: dict[str, tuple[FieldSpec, ...]] = {
    "order": (FieldSpec("quantity_cases", "int"), FieldSpec("pallets", "int")),
    "shipment_plan": (
        FieldSpec("etd", "date", help="Must be one of the listed sailings."),
        FieldSpec("rebook_fee_usd", "float"),
        FieldSpec("cold_storage_usd_per_pallet_day", "float"),
    ),
    "production_plan": (FieldSpec("plant_id", "text"), FieldSpec("pack_date", "date")),
    "certificate_request": (
        FieldSpec("status", "choice", ("not_started", "submitted", "issued")),
        FieldSpec("planned_submit_date", "date", optional=True),
        FieldSpec("submitted_date", "date", optional=True, help="Required when status is submitted."),
    ),
    "label_artwork": (
        FieldSpec("establishment_number", "text"),
        FieldSpec("qa_status", "choice", ("pending", "approved", "rejected")),
        FieldSpec("legal_status", "choice", ("pending", "approved", "rejected")),
        FieldSpec("approved_markets", "list", optional=True, help="Comma-separated, e.g. CL, US"),
    ),
    "export_list": (FieldSpec("establishments", "list", help="Comma-separated establishment numbers"),),
    "maintenance_ticket": (FieldSpec("end", "date"),),
    "lead_times": (
        FieldSpec("cert_prep_bd", "int"),
        FieldSpec("cert_agency_bd", "int"),
        FieldSpec("film_to_pack_bd", "int"),
    ),
    "printer_quote": (
        FieldSpec("standard_bd", "int"),
        FieldSpec("rush_bd", "int"),
        FieldSpec("rush_surcharge_usd", "float"),
    ),
    "packaging_inventory": (FieldSpec("units", "int"), FieldSpec("unit_cost_usd", "float")),
    "finished_goods_inventory": (FieldSpec("cases", "int"),),
    "lab_release": (FieldSpec("coa_status", "choice", ("pending", "released")), FieldSpec("coa_ready_date", "date")),
    "change_request": (
        FieldSpec("net_content_changed", "tristate"),
        FieldSpec("certification_marks_changed", "tristate"),
        FieldSpec("primary_brand_changed", "tristate"),
        FieldSpec("dimension_change_pct", "float", optional=True),
    ),
}

# Values that grant approval or eligibility: stored, but marked unverified (self-declared).
GRANTING_VALUES = {
    "label_artwork": {"qa_status": "approved", "legal_status": "approved"},
    "lab_release": {"coa_status": "released"},
    "certificate_request": {"status": "issued"},  # issuance is an agency action
}
GRANTING_LISTS = {"label_artwork": "approved_markets", "export_list": "establishments"}
# Any manual change to these means approved artwork was altered and needs re-approval.
ARTWORK_FIELDS = {"label_artwork": ("establishment_number",)}


def editable_fields(record_type: str) -> tuple[FieldSpec, ...]:
    return EDITABLE.get(record_type, ())


def form_value(spec: FieldSpec, value: Any) -> str:
    """Render a stored value for an HTML input."""
    if spec.kind == "list":
        return ", ".join(value or [])
    if spec.kind == "tristate":
        return {True: "yes", False: "no", None: "unknown"}[value]
    return "" if value is None else str(value)


def _bad(spec: FieldSpec, message: str) -> None:
    raise ManualInputError(f"{spec.name}: {message}")


def _check_text(spec: FieldSpec, value: str) -> str:
    if len(value) > MAX_TEXT or not SAFE_TEXT.match(value):
        _bad(spec, f"use up to {MAX_TEXT} letters, digits, spaces or - _ . /")
    return value


def _parse_number(spec: FieldSpec, raw: str) -> int | float:
    try:
        value = int(raw) if spec.kind == "int" else float(raw)
    except ValueError:
        raise ManualInputError(f"{spec.name}: '{raw}' is not a valid {spec.kind}") from None
    if value < 0:
        _bad(spec, "must be zero or more")
    return value


def parse_value(spec: FieldSpec, raw: str) -> Any:
    raw = (raw or "").strip()
    if not raw and spec.kind not in ("tristate", "list"):
        if spec.optional:
            return None
        _bad(spec, "is required")
    if spec.kind == "date":
        try:
            return parse_date(raw).isoformat() if len(raw) == 10 else _bad(spec, "use YYYY-MM-DD")
        except ValueError:
            raise ManualInputError(f"{spec.name}: '{raw}' is not a valid date (YYYY-MM-DD)") from None
    if spec.kind in ("int", "float"):
        return _parse_number(spec, raw)
    if spec.kind == "choice":
        if raw not in spec.choices:
            _bad(spec, f"choose one of {', '.join(spec.choices)}")
        return raw
    if spec.kind == "tristate":
        if raw not in TRISTATE:
            _bad(spec, "choose yes, no or unknown")
        return TRISTATE[raw]
    if spec.kind == "list":
        items = [item.strip() for item in raw.split(",") if item.strip()]
        if not items and not spec.optional:
            _bad(spec, "enter at least one value")
        return [_check_text(spec, item) for item in items]
    return _check_text(spec, raw)


def _unverified_after_edit(record_type: str, base: Record, new_data: dict[str, Any]) -> dict[str, Any]:
    """Which granting values in the new version did not come from a verified source record."""
    previous = base.unverified()
    result: dict[str, Any] = {}
    for field, granting in GRANTING_VALUES.get(record_type, {}).items():
        newly_granted = base.data.get(field) != granting
        if new_data.get(field) == granting and (newly_granted or field in previous):
            result[field] = granting
    for field in ARTWORK_FIELDS.get(record_type, ()):
        if new_data.get(field) != base.data.get(field) or field in previous:
            result[field] = new_data.get(field)
    list_field = GRANTING_LISTS.get(record_type)
    if list_field:
        verified = set(base.data.get(list_field) or []) - set(previous.get(list_field, []))
        added = sorted(set(new_data.get(list_field) or []) - verified)
        if added:
            result[list_field] = added
    return result


def _cross_field_checks(record_type: str, data: dict[str, Any]) -> None:
    if record_type == "certificate_request":
        if data["status"] in ("submitted", "issued") and not data.get("submitted_date"):
            raise ManualInputError("submitted_date is required when status is submitted or issued")
        if data["status"] == "not_started" and not data.get("planned_submit_date"):
            raise ManualInputError("planned_submit_date is required when status is not_started")
    if record_type == "shipment_plan" and data["etd"] not in data.get("sailings", []):
        raise ManualInputError(f"etd must be one of the listed sailings: {', '.join(data.get('sailings', []))}")


def create_manual_version(
    store: Store,
    scenario_id: str,
    record_id: str,
    base_version: int,
    form: Mapping[str, str],
    *,
    entered_by: str,
    note: str = "",
    sim_date: date,
) -> Record:
    """Validate the form and save it as the next version of the record."""
    if not entered_by.strip():
        raise ManualInputError("Your name is required for the audit trail")
    versions = store.record_versions(scenario_id, record_id)
    if not versions:
        raise ManualInputError(f"Unknown record {record_id}")
    base = versions[-1]
    if base.version != base_version:
        raise ManualInputError(f"{record_id} changed since you opened it (now v{base.version}); reload and try again")
    specs = editable_fields(base.type)
    if not specs:
        raise ManualInputError(f"Records of type {base.type} cannot be edited manually")
    data = {k: v for k, v in base.data.items() if k != "_manual"}
    changed = []
    for spec in specs:
        value = parse_value(spec, form.get(spec.name, ""))
        if value != data.get(spec.name):
            changed.append(spec.name)
        data[spec.name] = value
    if not changed:
        raise ManualInputError("No field was changed")
    _cross_field_checks(base.type, data)
    name = entered_by.strip()[:MAX_TEXT]
    data["_manual"] = {
        "entered_by": name,
        "entered_at": datetime.now().isoformat(timespec="seconds"),
        "note": note.strip()[:200],
        "changed_fields": changed,
        "based_on_version": base.version,
        "unverified": _unverified_after_edit(base.type, base, data),
    }
    store.insert_record(
        scenario_id,
        {
            "record_id": record_id,
            "version": base.version + 1,
            "type": base.type,
            "source_system": f"Manual entry (UI) by {name}",
            "effective_at": max(parse_date(base.effective_at), sim_date).isoformat(),
            "keys": base.keys,
            "data": data,
        },
    )
    return store.get_record(scenario_id, record_id, base.version + 1)


def add_manual_message(
    store: Store,
    scenario_id: str,
    order_id: str,
    *,
    sender: str,
    subject: str,
    body: str,
    entered_by: str,
    sim_date: date,
) -> Record:
    """Store a pasted email as a message record for the agent to interpret."""
    if not entered_by.strip():
        raise ManualInputError("Your name is required for the audit trail")
    body = body.strip()
    if not body:
        raise ManualInputError("Paste the email text")
    if len(body) > MAX_BODY:
        raise ManualInputError(f"Email text is limited to {MAX_BODY} characters")
    existing = store.all_latest(scenario_id, "message", order_id=order_id)
    count = sum(1 for m in existing if m.record_id.startswith("MSG-MANUAL"))
    record_id = f"MSG-MANUAL-{count + 1}"
    name = entered_by.strip()[:MAX_TEXT]
    store.insert_record(
        scenario_id,
        {
            "record_id": record_id,
            "version": 1,
            "type": "message",
            "source_system": f"Pasted in UI by {name}",
            "effective_at": sim_date.isoformat(),
            "keys": {"order_id": order_id},
            "data": {
                "from": sender.strip()[:120] or "(not given)",
                "subject": subject.strip()[:200] or "(no subject)",
                "body": body,
                "_manual": {"entered_by": name, "unverified": {}},
            },
        },
    )
    return store.get_record(scenario_id, record_id, 1)
