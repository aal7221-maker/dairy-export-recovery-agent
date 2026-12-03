"""Read-only tool registry. Tools only read versioned records; none of them writes,
submits, books or contacts anyone. The LLM may only request tools listed here."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .models import Record
from .store import Store


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    record_type: str
    params: tuple[str, ...] = ()
    many: bool = False


TOOLS: dict[str, Tool] = {
    t.name: t
    for t in [
        Tool("get_order", "Customer order: destination, quantity, pallets, target departure.", "order", ("order_id",)),
        Tool(
            "get_shipment_plan",
            "Booked departure, alternative sailings, rebooking and cold-storage costs.",
            "shipment_plan",
            ("order_id",),
        ),
        Tool("get_production_plan", "Producing plant and pack date for the order.", "production_plan", ("order_id",)),
        Tool("get_plant_registry", "Plant master data: establishment numbers, names, addresses.", "plant_registry"),
        Tool(
            "get_label_artwork",
            "Current label artwork for SKU and destination: printed establishment number, QA and Legal status.",
            "label_artwork",
            ("sku", "destination"),
        ),
        Tool(
            "get_export_list",
            "Snapshot of the destination's establishment export list.",
            "export_list",
            ("destination",),
        ),
        Tool(
            "get_certificate_request",
            "Sanitary export certificate request: status and planned submission date.",
            "certificate_request",
            ("order_id",),
        ),
        Tool("get_lead_times", "Planning lead times in business days, with references.", "lead_times"),
        Tool(
            "get_market_requirements",
            "Destination rules with source link and a verified flag.",
            "market_requirements",
            ("destination",),
        ),
        Tool("get_approval_policy", "Internal approval thresholds.", "approval_policy"),
        Tool("get_maintenance_tickets", "Maintenance windows for a plant.", "maintenance_ticket", ("plant_id",), True),
        Tool(
            "get_finished_goods_inventory",
            "Packed lots on hand for the SKU.",
            "finished_goods_inventory",
            ("sku",),
            True,
        ),
        Tool("get_packaging_inventory", "Packaging stock by artwork version.", "packaging_inventory", ("sku",), True),
        Tool("get_printer_quote", "Printer lead times and rush surcharge.", "printer_quote", ("sku",)),
        Tool(
            "get_change_request", "Artwork change-control record: which attributes changed.", "change_request", ("sku",)
        ),
        Tool("get_lab_release", "Lot release and certificate-of-analysis status.", "lab_release", ("order_id",)),
        Tool(
            "search_messages",
            "Unstructured emails about the order (need interpretation).",
            "message",
            ("order_id",),
            True,
        ),
    ]
}

TOOL_FOR_TYPE: dict[str, str] = {t.record_type: t.name for t in TOOLS.values()}


def catalogue() -> list[dict[str, Any]]:
    return [{"name": t.name, "description": t.description, "params": list(t.params)} for t in TOOLS.values()]


def resolve_args(tool: Tool, args: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
    """Fill tool parameters from the request, else from the event context. Unknown args are dropped."""
    resolved = {p: args.get(p) or context.get(p) for p in tool.params}
    missing = [p for p, v in resolved.items() if not v]
    if missing:
        raise ValueError(f"{tool.name}: missing parameter(s) {missing}")
    return resolved


def run_tool(store: Store, scenario_id: str, tool: Tool, args: dict[str, Any]) -> list[Record]:
    if tool.many:
        return store.all_latest(scenario_id, tool.record_type, **args)
    found = store.latest(scenario_id, tool.record_type, **args)
    return [found] if found else []
