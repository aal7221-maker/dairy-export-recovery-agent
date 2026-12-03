"""Deterministic checks: exact field comparisons, business-day lead times, cost arithmetic.

No LLM is used here. Each finding cites the source record versions it relied on.
Checks return [] when a needed record is absent; the agent reports missing evidence separately.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Any

from .bizdays import add_business_days, parse_date, subtract_business_days
from .models import FEASIBLE, Claim, EvidenceRef, Finding, Option, Record

FDA_EXPORT_LISTS = "https://www.fda.gov/food/food-export-lists/dairy-export-lists"
USDA_DAIRY_EXPORTS = "https://www.ams.usda.gov/services/imports-exports/dairy-exports"
GS1_GTIN_RULES = "https://ref.gs1.org/standards/gtin-management/"
GS1_DIMENSION_THRESHOLD_PCT = 20


@dataclass
class Ctx:
    """Everything the rules may look at: gathered records, verified claims, simulated 'today'."""

    now: date
    holidays: frozenset[date]
    records: dict[str, list[Record]]
    claims: list[Claim] = field(default_factory=list)

    def one(self, record_type: str) -> Record | None:
        recs = self.records.get(record_type) or []
        return max(recs, key=lambda r: (r.effective_at, r.version)) if recs else None

    def many(self, record_type: str) -> list[Record]:
        return list(self.records.get(record_type) or [])

    def has(self, *record_types: str) -> bool:
        return all(self.records.get(t) for t in record_types)

    def claims_of(self, claim_type: str) -> list[Claim]:
        return [c for c in self.claims if c.claim_type == claim_type]

    def add_bd(self, start: date, n: int) -> date:
        return add_business_days(start, n, self.holidays)

    def sub_bd(self, start: date, n: int) -> date:
        return subtract_business_days(start, n, self.holidays)

    def lead(self, key: str) -> Any:
        return self.one("lead_times").data[key]

    def etd(self) -> date:
        return parse_date(self.one("shipment_plan").data["etd"])


# ---- shared date helpers -------------------------------------------------


def market_rule(ctx: Ctx, rule_id: str) -> tuple[dict[str, Any] | None, list[EvidenceRef]]:
    mr = ctx.one("market_requirements")
    if mr is None:
        return None, []
    for rule in mr.data.get("rules", []):
        if rule["rule_id"] == rule_id:
            return rule, [mr.ref(f"rules.{rule_id}")]
    return None, []


def rule_note(rule: dict[str, Any] | None) -> str:
    if rule is None:
        return "No destination rule on file; treated as an internal consistency check."
    if rule.get("verified"):
        return f"Destination rule on file (verified, source {rule['source']}): {rule['text']}"
    return f"Planning policy, NOT verified for this destination: {rule['text']}"


def cert_chain_from_pack(ctx: Ctx, pack: date, not_before: date | None = None) -> dict[str, date]:
    """Pack date -> certificate submission -> estimated signature (agency business days)."""
    submit = ctx.add_bd(pack, ctx.lead("cert_prep_bd")) if ctx.lead("cert_submit_after_pack") else pack
    if not_before and submit < not_before:
        submit = not_before
    return {"pack": pack, "cert_submit": submit, "cert_signed_est": ctx.add_bd(submit, ctx.lead("cert_agency_bd"))}


def latest_cert_dates(ctx: Ctx, etd: date) -> dict[str, date]:
    """Latest signature (last business day before ETD) and latest submission for that ETD."""
    signed_by = ctx.sub_bd(etd, 1)
    submit_by = ctx.sub_bd(signed_by, ctx.lead("cert_agency_bd"))
    return {"cert_signed_by": signed_by, "cert_submit_by": submit_by}


def first_sailing(ctx: Ctx, pack: date, signed: date) -> date | None:
    """Earliest listed sailing with certificate signed before departure and product at the gate."""
    ship = ctx.one("shipment_plan").data
    gate_ready = ctx.add_bd(pack, ship.get("pack_to_gate_bd", 1))
    for s in sorted(parse_date(x) for x in ship["sailings"]):
        if s >= ctx.now and signed < s and gate_ready <= s:
            return s
    return None


def estimate_label_approval(ctx: Ctx) -> tuple[date | None, bool, list[str], list[EvidenceRef]]:
    """Return (date, is_estimate, notes, evidence) for final label approval.

    A self-declared (manually typed) approval is not used as a date: the estimate falls back to the
    same sources as an unapproved label, so typing "approved" cannot move the timeline.
    """
    label = ctx.one("label_artwork")
    d = label.data
    self_declared = _self_declared_approvals(label)
    notes = (
        [
            f"{', '.join(self_declared)} entered manually in {label.record_id} v{label.version} "
            "(self-declared, not verified in the artwork workflow); dates below ignore it."
        ]
        if self_declared
        else []
    )
    if not self_declared and d.get("qa_status") == "approved" and d.get("legal_status") == "approved":
        approved = parse_date(d.get("legal_approved_date") or label.effective_at)
        return (
            approved,
            False,
            [f"Label approved by QA and Legal ({label.record_id} v{label.version})."],
            [label.ref("legal_status")],
        )
    if d.get("expected_final_approval"):
        return (
            parse_date(d["expected_final_approval"]),
            True,
            [*notes, "Expected approval date from label record."],
            [label.ref("expected_final_approval")],
        )
    proofs, review = ctx.claims_of("artwork_proof_date"), ctx.claims_of("legal_review_business_days")
    if proofs and review:
        proof_day, review_days = parse_date(proofs[-1].value), int(review[-1].value)
        estimate = ctx.add_bd(proof_day, review_days)
        note = (
            f'ESTIMATE from email: proofs {proof_day} ("{proofs[-1].quote}") + {review_days} business days '
            f'Legal review ("{review[-1].quote}") = {estimate}. Confirm with Legal.'
        )
        return estimate, True, [*notes, note], [proofs[-1].source, review[-1].source]
    return (
        None,
        True,
        [*notes, "No verified approval date or estimate found in records or messages."],
        [label.ref("expected_final_approval")],
    )


def packaging_chain(ctx: Ctx, approval: date, print_bd: int) -> dict[str, date]:
    order = max(approval, ctx.now)
    film = ctx.add_bd(order, print_bd)
    pack = ctx.add_bd(film, ctx.lead("film_to_pack_bd"))
    return {"printer_order": order, "film_arrival": film, **cert_chain_from_pack(ctx, pack)}


def needs_new_packaging(ctx: Ctx) -> bool:
    prod, order = ctx.one("production_plan"), ctx.one("order")
    required = prod.data.get("packaging_artwork_version") if prod else None
    if not required or order is None:
        return False
    dest = order.data["destination"]
    return not any(
        inv.data["artwork_version"] == required and dest in inv.data.get("approved_markets", [])
        for inv in ctx.many("packaging_inventory")
    )


def _self_declared_approvals(label: Record) -> list[str]:
    """Approval fields set to 'approved' (or markets added) only by manual entry."""
    unverified = label.unverified()
    return [f for f in ("qa_status", "legal_status", "approved_markets", "establishment_number") if f in unverified]


def label_is_approved(label: Record, destination: str) -> bool:
    """Approved by QA and Legal for this market, from a verified (non-manual) source."""
    d = label.data
    unverified = label.unverified()
    return (
        d.get("qa_status") == "approved"
        and d.get("legal_status") == "approved"
        and destination in d.get("approved_markets", [])
        and "qa_status" not in unverified
        and "legal_status" not in unverified
        and "establishment_number" not in unverified
        and destination not in unverified.get("approved_markets", [])
    )


# ---- checks --------------------------------------------------------------


def check_identifiers(ctx: Ctx) -> list[Finding]:
    if not ctx.has("production_plan", "plant_registry", "label_artwork", "export_list"):
        return []
    prod, reg = ctx.one("production_plan"), ctx.one("plant_registry")
    label, xl = ctx.one("label_artwork"), ctx.one("export_list")
    plant = prod.data["plant_id"]
    info = reg.data["plants"].get(plant)
    if info is None:
        return [
            Finding(
                "MISSING_EVIDENCE",
                "critical",
                f"Plant {plant} is not in the plant registry",
                "Cannot determine the establishment number of the producing plant. Human review required.",
                (prod.ref("plant_id"), reg.ref("plants")),
                needs_human=True,
                hold=True,
            )
        ]
    est = info["establishment_number"]
    findings: list[Finding] = []
    rule, rule_refs = market_rule(ctx, "IDENTIFIER_MATCH")
    label_est = label.data.get("establishment_number")
    label_est_typed = "establishment_number" in label.unverified()
    if label_est != est or label_est_typed:
        rule_text = rule_note(rule)
        if label_est_typed:
            rule_text = (
                f"The printed number {label_est} was changed by manual entry; changed artwork needs QA and Legal "
                f"approval before it counts. {rule_text}"
            )
        findings.append(
            Finding(
                "LABEL_PLANT_MISMATCH",
                "critical",
                "Producing plant does not match the plant number on the approved label",
                f"{prod.record_id} v{prod.version} assigns production to {plant} ({est}); label "
                f"{label.record_id} v{label.version} prints {label_est}. {rule_text}",
                (
                    prod.ref("plant_id"),
                    reg.ref(f"plants.{plant}.establishment_number"),
                    label.ref("establishment_number"),
                )
                + tuple(rule_refs),
                (FDA_EXPORT_LISTS,),
                needs_human=True,
                hold=True,
            )
        )
    manually_listed = est in xl.unverified().get("establishments", [])
    if est not in xl.data["establishments"] or manually_listed:
        rule2, refs2 = market_rule(ctx, "ESTABLISHMENT_LISTED")
        how = (
            f"{est} appears in {xl.record_id} v{xl.version} only through a manual entry; verify it against the "
            "current official list."
            if manually_listed
            else f"Snapshot {xl.record_id} v{xl.version} dated {xl.data['snapshot_date']} lists "
            f"{', '.join(xl.data['establishments'])}."
        )
        findings.append(
            Finding(
                "PLANT_NOT_ON_EXPORT_LIST",
                "critical",
                f"{est} is not on the {xl.data['destination']} export list snapshot"
                + (" (manual entry only)" if manually_listed else ""),
                f"{how} Market eligibility of {est} is unverified. {rule_note(rule2)}",
                (xl.ref("establishments"), reg.ref(f"plants.{plant}.establishment_number")) + tuple(refs2),
                (FDA_EXPORT_LISTS, USDA_DAIRY_EXPORTS),
                needs_human=True,
                hold=True,
            )
        )
    cert = ctx.one("certificate_request")
    cert_est = cert.data.get("establishment_number") if cert else None
    if cert_est and cert_est != est:
        findings.append(
            Finding(
                "CERT_PLANT_MISMATCH",
                "critical",
                "Certificate request names a different establishment than the producing plant",
                f"{cert.record_id} v{cert.version} names {cert_est}; production is at {est}. {rule_note(rule)}",
                (cert.ref("establishment_number"), prod.ref("plant_id")) + tuple(rule_refs),
                (FDA_EXPORT_LISTS,),
                needs_human=True,
                hold=True,
            )
        )
    return findings


def check_certificate_timing(ctx: Ctx) -> list[Finding]:
    if not ctx.has("certificate_request", "shipment_plan", "lead_times"):
        return []
    cert, ship, lt = ctx.one("certificate_request"), ctx.one("shipment_plan"), ctx.one("lead_times")
    etd = ctx.etd()
    status = cert.data["status"]
    if status == "issued" and "status" not in cert.unverified():
        return []
    if status in ("submitted", "issued"):  # a manually typed "issued" is only as good as its submission date
        submit, field_name = parse_date(cert.data["submitted_date"]), "submitted_date"
    elif cert.data.get("planned_submit_date"):
        submit, field_name = parse_date(cert.data["planned_submit_date"]), "planned_submit_date"
    else:
        return [
            Finding(
                "MISSING_EVIDENCE",
                "critical",
                "No planned certificate submission date",
                f"{cert.record_id} v{cert.version} has no planned or actual submission date; lead time cannot be checked.",
                (cert.ref("planned_submit_date"),),
                needs_human=True,
            )
        ]
    signed = ctx.add_bd(submit, ctx.lead("cert_agency_bd"))
    if signed < etd:
        return []
    latest = latest_cert_dates(ctx, etd)
    rule, rule_refs = market_rule(ctx, "CERT_DATED_BEFORE_EXPORT")
    return [
        Finding(
            "CERT_LEAD_TIME_INSUFFICIENT",
            "critical",
            "Certificate would not be signed before the booked departure",
            f"Submission {submit} + {ctx.lead('cert_agency_bd')} business days agency processing = signature "
            f"about {signed}, not before ETD {etd}. Latest submission for this ETD: {latest['cert_submit_by']}. "
            f"{rule_note(rule)}",
            (cert.ref(field_name), lt.ref("cert_agency_bd"), ship.ref("etd")) + tuple(rule_refs),
            (USDA_DAIRY_EXPORTS,),
            needs_human=True,
        )
    ]


def check_label_and_packaging(ctx: Ctx) -> list[Finding]:
    if not ctx.has("label_artwork", "order", "shipment_plan", "lead_times", "production_plan"):
        return []
    label, order = ctx.one("label_artwork"), ctx.one("order")
    dest = order.data["destination"]
    findings: list[Finding] = []
    if not label_is_approved(label, dest):
        findings.append(
            Finding(
                "LABEL_NOT_APPROVED",
                "critical",
                f"Label for {dest} is not approved",
                f"{label.record_id} v{label.version} ({label.data.get('artwork_version')}): QA {label.data.get('qa_status')}, "
                f"Legal {label.data.get('legal_status')}, approved markets {label.data.get('approved_markets')}. "
                "Packaging cannot be printed or used for this market until QA and Legal approve it."
                + (
                    f" Self-declared by manual entry (not verified): {', '.join(_self_declared_approvals(label))}."
                    if _self_declared_approvals(label)
                    else ""
                ),
                (label.ref("qa_status"), label.ref("legal_status"), label.ref("approved_markets")),
                needs_human=True,
            )
        )
    if not (needs_new_packaging(ctx) and ctx.has("printer_quote")):
        return findings
    approval, _is_estimate, notes, refs = estimate_label_approval(ctx)
    if approval is None:
        findings.append(
            Finding(
                "MISSING_EVIDENCE",
                "critical",
                "No label approval date or estimate",
                "Cannot compute when packaging will be available. " + " ".join(notes),
                tuple(refs),
                needs_human=True,
            )
        )
        return findings
    printer = ctx.one("printer_quote")
    chain = packaging_chain(ctx, approval, printer.data["standard_bd"])
    etd = ctx.etd()
    if chain["cert_signed_est"] >= etd or first_sailing(ctx, chain["pack"], chain["cert_signed_est"]) != etd:
        findings.append(
            Finding(
                "PACKAGING_LATE",
                "critical",
                "New packaging would arrive too late for the booked departure (standard print lead time)",
                f"Approval {approval}; printer standard {printer.data['standard_bd']} bd -> film {chain['film_arrival']}; "
                f"pack {chain['pack']}; certificate submit {chain['cert_submit']}, signature about "
                f"{chain['cert_signed_est']}; ETD {etd}. " + " ".join(notes),
                (
                    printer.ref("standard_bd"),
                    ctx.one("lead_times").ref("film_to_pack_bd"),
                    ctx.one("shipment_plan").ref("etd"),
                )
                + tuple(refs),
                (USDA_DAIRY_EXPORTS,),
                needs_human=True,
            )
        )
    return findings


def packaging_value_at_risk(ctx: Ctx) -> tuple[float, int, list[Record]]:
    """Value and units of packaging stock not approved for the order's destination."""
    order, label = ctx.one("order"), ctx.one("label_artwork")
    if order is None or label is None:
        return 0.0, 0, []
    dest = order.data["destination"]
    stale = [
        inv
        for inv in ctx.many("packaging_inventory")
        if dest not in inv.data.get("approved_markets", [])
        or inv.data["artwork_version"] != label.data["artwork_version"]
    ]
    units = sum(inv.data["units"] for inv in stale)
    value = round(sum(inv.data["units"] * inv.data["unit_cost_usd"] for inv in stale), 2)
    return value, units, stale


def check_packaging_inventory(ctx: Ctx) -> list[Finding]:
    value, units, stale = packaging_value_at_risk(ctx)
    if not stale:
        return []
    versions = ", ".join(f"{inv.data['artwork_version']} (markets {inv.data.get('approved_markets')})" for inv in stale)
    return [
        Finding(
            "PACKAGING_INVENTORY_AT_RISK",
            "warning",
            "Old-version packaging in stock is not approved for this order",
            f"{units:,} units of {versions} worth ${value:,.2f} at standard cost. Whether other markets will use it "
            "is not in the data; obsolescence risk should be reviewed by Purchasing.",
            tuple(inv.ref("units") for inv in stale),
        )
    ]


def check_gtin(ctx: Ctx) -> list[Finding]:
    chg = ctx.one("change_request")
    if chg is None:
        return []
    d = chg.data
    pct = d.get("dimension_change_pct")
    fields = {
        "net_content_changed": d.get("net_content_changed"),
        "certification_marks_changed": d.get("certification_marks_changed"),
        "primary_brand_changed": d.get("primary_brand_changed"),
    }
    triggered = [k for k, v in fields.items() if v is True]
    if pct is not None and pct > GS1_DIMENSION_THRESHOLD_PCT:
        triggered.append("dimension_change_pct>20")
    unknown = [k for k, v in fields.items() if v is None] + (["dimension_change_pct"] if pct is None else [])
    refs = tuple(chg.ref(k) for k in [*fields, "dimension_change_pct"])
    if triggered:
        return [
            Finding(
                "NEW_GTIN_REQUIRED",
                "warning",
                "Artwork change may require a new GTIN",
                f"{chg.record_id} v{chg.version} reports {', '.join(triggered)}. The GS1 GTIN Management Standard "
                "requires a new GTIN for these changes. Master data must confirm; the agent does not assign GTINs.",
                refs,
                (GS1_GTIN_RULES,),
                needs_human=True,
            )
        ]
    if unknown:
        return [
            Finding(
                "GTIN_IMPACT_UNDETERMINED",
                "warning",
                "Missing evidence: GTIN impact of the artwork change cannot be determined",
                f"{chg.record_id} v{chg.version} does not state {', '.join(unknown)}. Under the GS1 GTIN Management "
                "Standard, adding or removing a certification mark requires a new GTIN. Human review requested.",
                refs,
                (GS1_GTIN_RULES,),
                needs_human=True,
            )
        ]
    return []


def check_conflicts(ctx: Ctx) -> list[Finding]:
    findings: list[Finding] = []
    for claim in ctx.claims_of("maintenance_end_date"):
        for ticket in ctx.many("maintenance_ticket"):
            if ticket.data["plant_id"] == claim.subject and ticket.data["end"] != claim.value:
                findings.append(
                    Finding(
                        "CONFLICTING_EVIDENCE",
                        "warning",
                        f"Conflicting maintenance end date for {claim.subject}",
                        f"{ticket.record_id} v{ticket.version} says {ticket.data['end']}; email {claim.source.record_id} "
                        f'says "{claim.quote}" ({claim.value}). The agent does not pick one; options are evaluated '
                        "under both dates. Planning should confirm.",
                        (ticket.ref("end"), claim.source),
                        needs_human=True,
                    )
                )
    return findings


CHECKS = (
    check_identifiers,
    check_certificate_timing,
    check_label_and_packaging,
    check_packaging_inventory,
    check_gtin,
    check_conflicts,
)


def run_all_checks(ctx: Ctx) -> list[Finding]:
    return [f for check in CHECKS for f in check(ctx)]


def classify_outcome(findings: list[Finding], options: list[Option]) -> str:
    if not any(f.severity == "critical" or f.needs_human for f in findings):
        return "RESOLVED"
    feasible = [o for o in options if o.feasibility == FEASIBLE]
    if any(o.delay_days == 0 for o in feasible):
        return "RECOVERABLE"
    if any(f.hold for f in findings):
        return "HOLD_RECOMMENDED"
    if feasible:
        return "RECOVERABLE_WITH_DELAY"
    return "HUMAN_DECISION_REQUIRED"
