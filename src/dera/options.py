"""Recovery option generation and feasibility assessment. Deterministic.

An option is only FEASIBLE when every date works out from scenario lead times and it does not
depend on unverified market eligibility, an unapproved label or an unavailable certificate.
"""

from __future__ import annotations

from datetime import date

from .bizdays import parse_date
from .models import BLOCKED, CONDITIONAL, FEASIBLE, UNSUPPORTED, EvidenceRef, Finding, Option
from .rules import (
    USDA_DAIRY_EXPORTS,
    Ctx,
    cert_chain_from_pack,
    estimate_label_approval,
    first_sailing,
    label_is_approved,
    latest_cert_dates,
    packaging_chain,
    packaging_value_at_risk,
)

PLANT_CODES = {"LABEL_PLANT_MISMATCH", "PLANT_NOT_ON_EXPORT_LIST", "CERT_PLANT_MISMATCH"}
PACKAGING_CODES = {"LABEL_NOT_APPROVED", "PACKAGING_LATE"}
SALES_APPROVAL = "Sales (customer informed by authorized staff)"
AGENCY_ASSUMPTION = (
    "Agency processing taken as the scenario lead time (USDA AMS asks for at least 5 business days; "
    "actual time may be longer)."
)


def _iso(d: date | None) -> str | None:
    return d.isoformat() if d else None


def _timeline(**dates: date | None) -> dict[str, str]:
    return {k: v.isoformat() for k, v in dates.items() if v}


def delay_cost(ctx: Ctx, new_etd: date, pack: date) -> tuple[float, dict[str, float]]:
    """Rebooking fee plus cold storage for days beyond the original departure."""
    orig = ctx.etd()
    if new_etd <= orig:
        return 0.0, {}
    ship, order = ctx.one("shipment_plan").data, ctx.one("order").data
    storage_days = max(0, (new_etd - max(pack, orig)).days)
    storage = storage_days * order["pallets"] * ship["cold_storage_usd_per_pallet_day"]
    breakdown = {"rebooking fee": float(ship["rebook_fee_usd"])}
    if storage:
        breakdown[f"cold storage ({storage_days} d x {order['pallets']} pallets)"] = float(storage)
    return float(sum(breakdown.values())), breakdown


def approvals_for(ctx: Ctx, cost: float | None, date_change: bool, *extra: str) -> tuple[str, ...]:
    roles = list(extra)
    if date_change:
        roles.append(SALES_APPROVAL)
    threshold = ctx.one("approval_policy").data["management_cost_threshold_usd"] if ctx.has("approval_policy") else 0
    if cost and cost > threshold:
        roles.append(f"Management (cost above ${threshold:,.0f} policy threshold)")
    return tuple(roles)


def _delay(ctx: Ctx, etd: date | None) -> int | None:
    return (etd - ctx.etd()).days if etd else None


# ---- plant change -------------------------------------------------------


def _approved_plant(ctx: Ctx) -> str | None:
    label_est = ctx.one("label_artwork").data["establishment_number"]
    for plant_id, info in ctx.one("plant_registry").data["plants"].items():
        if info["establishment_number"] == label_est:
            return plant_id
    return None


def _revert_option(ctx: Ctx, approved_plant: str) -> Option:
    candidates: dict[date, list[EvidenceRef]] = {}
    for ticket in ctx.many("maintenance_ticket"):
        if ticket.data["plant_id"] == approved_plant:
            candidates.setdefault(parse_date(ticket.data["end"]), []).append(ticket.ref("end"))
    for claim in ctx.claims_of("maintenance_end_date"):
        if claim.subject == approved_plant:
            candidates.setdefault(parse_date(claim.value), []).append(claim.source)
    evidence = [ctx.one("label_artwork").ref("establishment_number"), ctx.one("shipment_plan").ref("sailings")]
    if not candidates:
        return Option(
            "revert_to_approved_plant",
            f"Return production to {approved_plant}",
            "Confirm plant availability first.",
            "Production planning",
            ("LABEL_PLANT_MISMATCH",),
            CONDITIONAL,
            None,
            None,
            None,
            None,
            conditions=(f"Availability of {approved_plant} is not evidenced in the records.",),
            evidence=tuple(evidence),
        )
    runs = []
    earliest_pack = ctx.add_bd(ctx.now, 1)  # cannot re-plan packing into the past
    for end, refs in sorted(candidates.items()):
        pack = max(ctx.add_bd(end, 1), earliest_pack)
        chain = cert_chain_from_pack(ctx, pack)
        runs.append((end, pack, chain, first_sailing(ctx, pack, chain["cert_signed_est"])))
        evidence.extend(refs)
    sailings = {r[3] for r in runs}
    worst = max(runs, key=lambda r: r[3] or date.max)
    etd = worst[3]
    cost, breakdown = delay_cost(ctx, etd, worst[1]) if etd else (None, {})
    robust = len(sailings) == 1 and etd is not None
    no_sailing = sailings == {None}
    conflict_note = f"Evaluated under maintenance end dates {', '.join(str(r[0]) for r in runs)}; " + (
        "same sailing either way." if robust else "result depends on which date is right."
    )
    if no_sailing:
        feasibility, blockers, conditions = BLOCKED, ("No listed sailing fits after the maintenance window.",), ()
    elif robust:
        feasibility, blockers, conditions = FEASIBLE, (), ()
    else:
        feasibility, blockers, conditions = CONDITIONAL, (), ("Confirm the maintenance end date with planning.",)
    return Option(
        option_id="revert_to_approved_plant",
        title=f"Return production to {approved_plant} after maintenance (matches approved label)",
        action=f"Re-schedule packing at {approved_plant} for {worst[1]}; keep label and certificate on the listed plant.",
        owner="Production planning, with QA",
        addresses=("LABEL_PLANT_MISMATCH", "PLANT_NOT_ON_EXPORT_LIST"),
        feasibility=feasibility,
        latest_action_date=_iso(max(ctx.now, ctx.sub_bd(min(r[1] for r in runs), 1))),
        resulting_etd=_iso(etd),
        delay_days=_delay(ctx, etd),
        est_cost_usd=cost,
        cost_breakdown=breakdown,
        approvals_required=approvals_for(ctx, cost, bool(etd and etd > ctx.etd()), "QA (plant/label consistency)"),
        assumptions=(
            "Line restarts and packs the business day after the maintenance end date.",
            AGENCY_ASSUMPTION,
            conflict_note,
        ),
        blockers=blockers,
        conditions=conditions,
        evidence=tuple(evidence + [ctx.one("lead_times").ref("cert_agency_bd")]),
        timeline=_timeline(
            pack=worst[1], cert_submit=worst[2]["cert_submit"], cert_signed_est=worst[2]["cert_signed_est"], etd=etd
        ),
    )


def _new_plant_option(ctx: Ctx, findings: list[Finding]) -> Option:
    prod, reg, label, xl = (ctx.one(t) for t in ("production_plan", "plant_registry", "label_artwork", "export_list"))
    plant = prod.data["plant_id"]
    est = reg.data["plants"][plant]["establishment_number"]
    blockers = []
    if est not in xl.data["establishments"]:
        blockers.append(
            f"{est} is not on export list snapshot {xl.record_id} v{xl.version} ({xl.data['snapshot_date']}): "
            "market eligibility unverified."
        )
    if label.data["establishment_number"] != est or "establishment_number" in label.unverified():
        blockers.append(
            f"No approved label prints {est}; {label.record_id} v{label.version} prints "
            f"{label.data['establishment_number']}"
            + (" (typed by manual entry)" if "establishment_number" in label.unverified() else "")
            + ". A new label needs QA and Legal approval."
        )
    if est in xl.unverified().get("establishments", []):
        blockers.append(f"{est} is on the export list only through a manual entry: market eligibility unverified.")
    pack = parse_date(prod.data["pack_date"])
    chain = cert_chain_from_pack(ctx, pack)
    etd = first_sailing(ctx, pack, chain["cert_signed_est"])
    return Option(
        option_id="produce_at_new_plant",
        title=f"Keep production at {plant} ({est})",
        action=f"Only possible after {est} is listed and a label printing {est} is approved.",
        owner="Export compliance, QA, Legal",
        addresses=tuple(f.code for f in findings if f.code in PLANT_CODES),
        feasibility=BLOCKED if blockers else FEASIBLE,
        latest_action_date=None,
        resulting_etd=_iso(etd) if not blockers else None,
        delay_days=_delay(ctx, etd) if not blockers else None,
        est_cost_usd=None,
        approvals_required=("QA", "Legal (new label)", "Export compliance (listing)"),
        assumptions=("Cost of relabelling is not in the data.",),
        blockers=tuple(blockers),
        evidence=(prod.ref("plant_id"), xl.ref("establishments"), label.ref("establishment_number")),
        timeline=_timeline(pack=pack, cert_signed_est=chain["cert_signed_est"]),
    )


def _split_option(ctx: Ctx, approved_plant: str, revert: Option) -> Option | None:
    order, label = ctx.one("order").data, ctx.one("label_artwork").data
    lots = [
        fg
        for fg in ctx.many("finished_goods_inventory")
        if fg.data["plant_id"] == approved_plant
        and fg.data["label_version"] == label["artwork_version"]
        and not fg.data.get("allocated_to")
    ]
    qty = sum(fg.data["cases"] for fg in lots)
    if not lots or qty >= order["quantity_cases"]:
        return None
    orig = ctx.etd()
    first = cert_chain_from_pack(
        ctx, max(parse_date(fg.data["pack_date"]) for fg in lots), not_before=ctx.add_bd(ctx.now, 1)
    )
    part1_ok = first["cert_signed_est"] < orig
    latest = latest_cert_dates(ctx, orig)
    prep_by = ctx.sub_bd(latest["cert_submit_by"], ctx.lead("cert_prep_bd"))
    balance_etd = parse_date(revert.resulting_etd) if revert.resulting_etd else None
    extra = float(ctx.one("shipment_plan").data["extra_container_usd"])
    if not part1_ok or prep_by < ctx.now:
        feasibility, blockers = BLOCKED, ("Certificate for the on-hand lot cannot be signed before the original ETD.",)
    else:
        feasibility, blockers = (FEASIBLE if revert.feasibility == FEASIBLE else CONDITIONAL), ()
    balance_conditions = revert.conditions + (
        () if balance_etd else ("No listed sailing found for the balance; it needs a separate plan.",)
    )
    lot_names = ", ".join(fg.data["lot"] for fg in lots)
    return Option(
        option_id="split_shipment_from_inventory",
        title=f"Split: ship {qty:,} cases from lot {lot_names} on {orig}; balance {order['quantity_cases'] - qty:,} later",
        action=f"Allocate lot {lot_names} (packed at {approved_plant}, label {label['artwork_version']}); start its "
        f"certificate by {prep_by}; balance follows the return-to-{approved_plant} plan.",
        owner="Export coordinator with Sales and Logistics",
        addresses=("LABEL_PLANT_MISMATCH", "PLANT_NOT_ON_EXPORT_LIST"),
        feasibility=feasibility,
        latest_action_date=_iso(prep_by),
        resulting_etd=_iso(orig),
        delay_days=_delay(ctx, balance_etd),
        est_cost_usd=extra,
        cost_breakdown={"second container for balance": extra},
        approvals_required=approvals_for(ctx, extra, True, "QA (lot allocation)"),
        assumptions=(
            "Customer accepts a partial first shipment (not verified).",
            f"Delay shown is for the balance ({balance_etd}).",
            AGENCY_ASSUMPTION,
        ),
        blockers=blockers,
        conditions=balance_conditions,
        evidence=tuple(fg.ref("cases") for fg in lots) + (ctx.one("shipment_plan").ref("extra_container_usd"),),
        timeline=_timeline(
            cert_prep_start_by=prep_by,
            cert_signed_est=first["cert_signed_est"],
            etd=orig,
            balance_etd=balance_etd,
        ),
    )


def plant_options(ctx: Ctx, findings: list[Finding]) -> list[Option]:
    approved = _approved_plant(ctx)
    options = [_new_plant_option(ctx, findings)]
    if approved:
        revert = _revert_option(ctx, approved)
        options.insert(0, revert)
        split = _split_option(ctx, approved, revert)
        if split:
            options.insert(1, split)
    return options


# ---- certificate timing -------------------------------------------------


def certificate_options(ctx: Ctx) -> list[Option]:
    cert, prod, ship = ctx.one("certificate_request"), ctx.one("production_plan"), ctx.one("shipment_plan")
    etd = ctx.etd()
    latest = latest_cert_dates(ctx, etd)
    prep_by = ctx.sub_bd(latest["cert_submit_by"], ctx.lead("cert_prep_bd"))
    pack = parse_date(prod.data["pack_date"])
    blockers, conditions = [], []
    if prep_by < ctx.now:
        blockers.append(f"Latest preparation start {prep_by} has already passed.")
    if pack > prep_by and ctx.lead("cert_submit_after_pack"):
        blockers.append(f"Product is packed {pack}, after the latest preparation start {prep_by}.")
    lab = ctx.one("lab_release")
    if lab is None:
        conditions.append("Lot release / COA status is not evidenced.")
    elif lab.data["coa_status"] != "released" or parse_date(lab.data["coa_ready_date"]) > prep_by:
        blockers.append(f"COA for lot {lab.data['lot']} not released by {prep_by}.")
    elif "coa_status" in lab.unverified():
        conditions.append(f"COA release for lot {lab.data['lot']} was entered manually; confirm it in the lab system.")
    signed_est = ctx.add_bd(latest["cert_submit_by"], ctx.lead("cert_agency_bd"))
    feasibility = BLOCKED if blockers else (CONDITIONAL if conditions else FEASIBLE)
    submit_now = Option(
        option_id="submit_certificate_by_latest_date",
        title=f"Submit the certificate request by {latest['cert_submit_by']} and keep the {etd} departure",
        action=f"Start preparation by {prep_by}; authorized export documentation staff submit by "
        f"{latest['cert_submit_by']}. The agent does not submit.",
        owner="Export documentation (authorized staff)",
        addresses=("CERT_LEAD_TIME_INSUFFICIENT",),
        feasibility=feasibility,
        latest_action_date=_iso(prep_by),
        resulting_etd=_iso(etd),
        delay_days=0,
        est_cost_usd=0.0,
        approvals_required=("Export compliance (request content review)",),
        assumptions=(
            AGENCY_ASSUMPTION,
            f"Zero buffer: estimated signature {signed_est} is the last business day before departure.",
        ),
        blockers=tuple(blockers),
        conditions=tuple(conditions),
        evidence=(cert.ref("planned_submit_date"), ctx.one("lead_times").ref("cert_agency_bd"), ship.ref("etd"))
        + ((lab.ref("coa_status"),) if lab else ()),
        timeline=_timeline(
            cert_prep_start_by=prep_by, cert_submit=latest["cert_submit_by"], cert_signed_est=signed_est, etd=etd
        ),
    )
    planned = parse_date(cert.data.get("planned_submit_date") or latest["cert_submit_by"])
    signed_planned = ctx.add_bd(planned, ctx.lead("cert_agency_bd"))
    new_etd = first_sailing(ctx, pack, signed_planned)
    cost, breakdown = delay_cost(ctx, new_etd, pack) if new_etd else (None, {})
    roll = Option(
        option_id="roll_to_next_sailing",
        title=f"Keep the current certificate plan and move to the {new_etd} sailing" if new_etd else "Next sailing",
        action=f"Logistics asks the carrier to rebook to {new_etd} (authorized staff only; the agent books nothing).",
        owner="Logistics",
        addresses=("CERT_LEAD_TIME_INSUFFICIENT",),
        feasibility=FEASIBLE if new_etd else BLOCKED,
        latest_action_date=_iso(planned),
        resulting_etd=_iso(new_etd),
        delay_days=_delay(ctx, new_etd),
        est_cost_usd=cost,
        cost_breakdown=breakdown,
        approvals_required=approvals_for(ctx, cost, True),
        assumptions=(AGENCY_ASSUMPTION, "Rebooking space is available (not verified)."),
        blockers=() if new_etd else ("No listed sailing fits.",),
        evidence=(cert.ref("planned_submit_date"), ship.ref("sailings"), ship.ref("rebook_fee_usd")),
        timeline=_timeline(cert_submit=planned, cert_signed_est=signed_planned, etd=new_etd),
    )
    return [submit_now, roll]


# ---- packaging / artwork -------------------------------------------------


def packaging_options(ctx: Ctx, findings: list[Finding]) -> list[Option]:
    label, order, printer = ctx.one("label_artwork"), ctx.one("order"), ctx.one("printer_quote")
    dest = order.data["destination"]
    approved = label_is_approved(label, dest)
    approval, is_estimate, notes, refs = estimate_label_approval(ctx)
    at_risk, _units, stale = packaging_value_at_risk(ctx)
    gtin_open = [f for f in findings if f.code in {"GTIN_IMPACT_UNDETERMINED", "NEW_GTIN_REQUIRED"}]
    conditions = []
    if not approved:
        when = f"by {approval} ({'estimate' if is_estimate else 'record'})" if approval else "(date unknown)"
        conditions.append(f"QA and Legal approve {label.record_id} ({label.data['artwork_version']}) {when}.")
    conditions += [f"{f.title} - resolve with master data." for f in gtin_open]
    options: list[Option] = []
    for mode in ("rush", "standard"):
        if printer is None or approval is None:
            continue
        print_bd = printer.data[f"{mode}_bd"]
        chain = packaging_chain(ctx, approval, print_bd)
        etd = first_sailing(ctx, chain["pack"], chain["cert_signed_est"])
        cost, breakdown = delay_cost(ctx, etd, chain["pack"]) if etd else (None, {})
        if mode == "rush" and cost is not None:
            breakdown = {"printer rush surcharge": float(printer.data["rush_surcharge_usd"]), **breakdown}
            cost += printer.data["rush_surcharge_usd"]
        order_by = _latest_printer_order(ctx, etd, print_bd) if etd else None
        options.append(
            Option(
                option_id=f"print_new_artwork_{mode}",
                title=f"{mode.title()} print of {label.data['artwork_version']} film"
                + ("" if approved else " (once approved)")
                + f" -> depart {etd}",
                action=f"Purchasing places a {mode} order with {printer.data['supplier']} once artwork is approved "
                f"(order by {order_by}).",
                owner="Purchasing, with QA/Legal for final artwork",
                addresses=tuple(f.code for f in findings if f.code in PACKAGING_CODES),
                feasibility=CONDITIONAL if conditions else (FEASIBLE if etd else BLOCKED),
                latest_action_date=_iso(order_by),
                resulting_etd=_iso(etd),
                delay_days=_delay(ctx, etd),
                est_cost_usd=cost,
                cost_breakdown=breakdown,
                packaging_at_risk_usd=at_risk,
                approvals_required=approvals_for(
                    ctx, cost, bool(etd and etd > ctx.etd()), "Purchasing", *(() if approved else ("QA", "Legal"))
                ),
                assumptions=(*notes, AGENCY_ASSUMPTION, "Printer meets its quoted lead time."),
                conditions=tuple(conditions),
                evidence=(
                    printer.ref(f"{mode}_bd"),
                    label.ref("legal_status"),
                    ctx.one("lead_times").ref("film_to_pack_bd"),
                    *refs,
                ),
                timeline=_timeline(
                    printer_order=chain["printer_order"],
                    film_arrival=chain["film_arrival"],
                    pack=chain["pack"],
                    cert_submit=chain["cert_submit"],
                    cert_signed_est=chain["cert_signed_est"],
                    etd=etd,
                ),
            )
        )
    options += _old_packaging_options(ctx, stale, at_risk)
    return options


def _latest_printer_order(ctx: Ctx, etd: date, print_bd: int) -> date:
    latest = latest_cert_dates(ctx, etd)
    gate_bd = ctx.one("shipment_plan").data.get("pack_to_gate_bd", 1)
    pack_by = min(ctx.sub_bd(latest["cert_submit_by"], ctx.lead("cert_prep_bd")), ctx.sub_bd(etd, gate_bd))
    film_by = ctx.sub_bd(pack_by, ctx.lead("film_to_pack_bd"))
    return ctx.sub_bd(film_by, print_bd)


def _old_packaging_options(ctx: Ctx, stale: list, at_risk: float) -> list[Option]:
    if not stale:
        return []
    order, label = ctx.one("order").data, ctx.one("label_artwork")
    dest = order["destination"]
    inv = stale[0]
    units_needed = order["quantity_cases"] * inv.data["units_per_case"]
    used_value = round(min(units_needed, inv.data["units"]) * inv.data["unit_cost_usd"], 2)
    wrong_market = f"{inv.record_id}: film {inv.data['artwork_version']} is approved for {inv.data['approved_markets']}, not {dest}."
    common = {
        "owner": "QA, Legal, Purchasing",
        "addresses": ("PACKAGING_LATE", "PACKAGING_INVENTORY_AT_RISK"),
        "feasibility": BLOCKED,
        "latest_action_date": None,
        "resulting_etd": None,
        "delay_days": None,
        "est_cost_usd": None,
        "approvals_required": ("QA", "Legal", "Export compliance"),
        "evidence": (inv.ref("approved_markets"), label.ref("legal_status")),
    }
    return [
        Option(
            option_id="old_packaging_with_oversticker",
            title=f"Use old {inv.data['artwork_version']} film with an over-sticker",
            action="Not available: requires an over-sticker label that QA and Legal have approved for this market.",
            packaging_at_risk_usd=round(at_risk - used_value, 2),
            assumptions=(
                f"Would consume about {min(units_needed, inv.data['units']):,} units (${used_value:,.2f}) of old film.",
            ),
            blockers=("No approved over-sticker artwork exists in the records.", wrong_market),
            **common,
        ),
        Option(
            option_id="old_packaging_as_is",
            title=f"Use old {inv.data['artwork_version']} film unchanged",
            action="Not available.",
            packaging_at_risk_usd=round(at_risk - used_value, 2),
            blockers=(
                wrong_market,
                f"Customer-requested artwork change {label.data.get('change_request')} not applied.",
            ),
            **common,
        ),
    ]


# ---- proposals the agent cannot support ---------------------------------

UNSUPPORTED_PROPOSALS = {
    "expedite_certificate_processing": (
        "Ask the agency to expedite the certificate",
        "No scenario record or cited source documents an expedited certificate service. The cited USDA AMS guidance "
        "asks exporters to allow at least 5 business days. The agent does not assume an expedite exists; authorized "
        "staff may ask the agency directly.",
        ("CERT_LEAD_TIME_INSUFFICIENT",),
    ),
}
PROPOSAL_ALREADY_COVERED = {"use_old_packaging_with_sticker": "old_packaging_with_oversticker"}


def unsupported_options(ctx: Ctx, existing: set[str]) -> list[Option]:
    options = []
    for claim in ctx.claims_of("proposed_action"):
        if PROPOSAL_ALREADY_COVERED.get(claim.value) in existing or claim.value not in UNSUPPORTED_PROPOSALS:
            continue
        title, reason, addresses = UNSUPPORTED_PROPOSALS[claim.value]
        if claim.value in existing:
            continue
        existing.add(claim.value)
        options.append(
            Option(
                option_id=claim.value,
                title=title,
                action="Not proposed by the agent.",
                owner="n/a",
                addresses=addresses,
                feasibility=UNSUPPORTED,
                latest_action_date=None,
                resulting_etd=None,
                delay_days=None,
                est_cost_usd=None,
                assumptions=(f'Raised in {claim.source.record_id}: "{claim.quote}"',),
                blockers=(reason,),
                evidence=(claim.source,),
                timeline={"reference": USDA_DAIRY_EXPORTS},
            )
        )
    return options


REQUIRED_FOR_PLANT = (
    "production_plan",
    "plant_registry",
    "label_artwork",
    "export_list",
    "shipment_plan",
    "lead_times",
    "order",
)
REQUIRED_FOR_CERT = ("certificate_request", "production_plan", "shipment_plan", "lead_times", "order")
REQUIRED_FOR_PACKAGING = ("label_artwork", "order", "shipment_plan", "lead_times")


def generate_options(ctx: Ctx, findings: list[Finding]) -> list[Option]:
    codes = {f.code for f in findings}
    options: list[Option] = []
    if codes & PLANT_CODES and ctx.has(*REQUIRED_FOR_PLANT):
        options += plant_options(ctx, findings)
    if "CERT_LEAD_TIME_INSUFFICIENT" in codes and ctx.has(*REQUIRED_FOR_CERT):
        options += certificate_options(ctx)
    if codes & PACKAGING_CODES and ctx.has(*REQUIRED_FOR_PACKAGING):
        options += packaging_options(ctx, findings)
    if options:
        options += unsupported_options(ctx, {o.option_id for o in options})
    return options
