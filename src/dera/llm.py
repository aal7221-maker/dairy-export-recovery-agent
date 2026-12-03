"""LLM layer: interpret unstructured messages, choose read-only tools, explain findings.

Two implementations share one interface:
- DemoLLM: deterministic stand-in (regex + fixed policy). No API key, no cost. Used for demos/tests/eval.
- AnthropicLLM: Claude via the Anthropic SDK with JSON-schema structured output.
The agent verifies every LLM output (quotes must be verbatim, tool names must exist), so either
implementation can only *propose*; deterministic code decides.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date
from typing import Any, Protocol

from .bizdays import parse_date
from .models import Claim, Record, ToolRequest

CLAIM_TYPES = (
    "maintenance_end_date",
    "inventory_available",
    "plant_change",
    "proposed_action",
    "artwork_proof_date",
    "legal_review_business_days",
)
PROPOSED_ACTIONS = ("expedite_certificate_processing", "use_old_packaging_with_sticker")

# USD per million tokens (input, output). Source: Anthropic pricing table as of 2026-11.
PRICES_PER_MTOK = {
    "claude-opus-5-5": (4.0, 20.0),
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-haiku-5-5": (0.10, 0.50),
}

SYSTEM_PROMPT = (
    "You assist an export coordinator with a first export shipment of a dairy product. You only read "
    "records through the listed read-only tools. You never state that a shipment is legally compliant, never "
    "approve products or labels, never submit filings, book freight or contact anyone. If evidence is missing "
    "or contradictory, say so instead of guessing. All data is synthetic."
)


class LLMError(RuntimeError):
    pass


@dataclass
class Usage:
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0

    def as_dict(self) -> dict[str, Any]:
        return {
            "calls": self.calls,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cost_usd": round(self.cost_usd, 6),
        }


class LLM(Protocol):
    name: str
    usage: Usage

    def select_tools(
        self,
        event: dict[str, Any],
        catalogue: list[dict[str, Any]],
        gathered: dict[str, list[str]],
        claims: list[Claim],
        round_no: int,
    ) -> list[ToolRequest]: ...

    def interpret_message(self, message: Record) -> list[Claim]: ...

    def explain(self, event: dict[str, Any], outcome: str, findings: list[dict], options: list[dict]) -> str: ...


# ---------------------------------------------------------------------------
# Deterministic demo implementation
# ---------------------------------------------------------------------------

MONTHS = {
    m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)
}


def _resolve_month_day(text: str, reference: date) -> date:
    """'Jan 12' -> the first such date on/after the message date."""
    month_name, day = text.split()
    candidate = date(reference.year, MONTHS[month_name[:3].lower()], int(day))
    return candidate if candidate >= reference else date(reference.year + 1, candidate.month, candidate.day)


class DemoLLM:
    """Rule-based stand-in for an LLM so the workflow runs without an API key."""

    name = "demo"

    def __init__(self) -> None:
        self.usage = Usage()

    def interpret_message(self, message: Record) -> list[Claim]:
        body = message.data["body"]
        sent = parse_date(message.effective_at)
        ref = message.ref("body")
        claims: list[Claim] = []

        def add(claim_type: str, subject: str, value: str, match: re.Match[str]) -> None:
            claims.append(Claim(claim_type, subject, value, match.group(0), ref))

        if m := re.search(r"Plant (\d+) is down for maintenance until (\w{3} \d{1,2})", body):
            add("maintenance_end_date", f"P-{m.group(1)}", _resolve_month_day(m.group(2), sent).isoformat(), m)
        if m := re.search(r"moved (SO-\d+) to Plant (\d+)", body):
            add("plant_change", m.group(1), f"P-{m.group(2)}", m)
        if m := re.search(r"([\d,]+) cases of ([\w-]+) in lot ([\w-]+)", body):
            add("inventory_available", m.group(3), m.group(1).replace(",", ""), m)
        if m := re.search(r"ask USDA to expedite", body, re.IGNORECASE):
            add("proposed_action", "certificate", "expedite_certificate_processing", m)
        if m := re.search(r"proofs [^.]*? expected (\w{3} \d{1,2})", body):
            add("artwork_proof_date", "artwork", _resolve_month_day(m.group(1), sent).isoformat(), m)
        if m := re.search(r"needs (\d+) business days after proofs", body):
            add("legal_review_business_days", "legal review", m.group(1), m)
        if m := re.search(r"old v\d film with a sticker", body):
            add("proposed_action", "packaging", "use_old_packaging_with_sticker", m)
        return claims

    def select_tools(
        self,
        event: dict[str, Any],
        catalogue: list[dict[str, Any]],
        gathered: dict[str, list[str]],
        claims: list[Claim],
        round_no: int,
    ) -> list[ToolRequest]:
        have = set(gathered)
        want: list[ToolRequest] = []

        def ask(name: str, reason: str, **args: Any) -> None:
            want.append(ToolRequest(name, args, reason))

        if round_no == 1:
            ask("get_order", "Start from the order the event affects.")
            ask("search_messages", "Look for unstructured context about the change.")
            first = {
                "production_plant_change": ("get_production_plan", "Event is a production plan change."),
                "certificate_plan_change": ("get_certificate_request", "Event is a certificate plan change."),
                "artwork_delay": ("get_label_artwork", "Event concerns label artwork."),
            }.get(event["type"])
            if first:
                ask(first[0], first[1])
            return want
        follow_ups = [
            (
                "production_plan",
                "plant_registry",
                "get_plant_registry",
                "Resolve the producing plant's establishment number.",
            ),
            ("production_plan", "label_artwork", "get_label_artwork", "Compare plant with the approved label."),
            (
                "production_plan",
                "export_list",
                "get_export_list",
                "Check the plant against the destination export list.",
            ),
            ("order", "shipment_plan", "get_shipment_plan", "Need departure date and alternative sailings."),
            ("order", "lead_times", "get_lead_times", "Need lead times to test date feasibility."),
            ("order", "certificate_request", "get_certificate_request", "Certificate timing affects any ship date."),
            ("order", "production_plan", "get_production_plan", "Need pack date."),
            ("certificate_request", "lab_release", "get_lab_release", "Certificate needs a released lot."),
        ]
        for needs, missing, tool, reason in follow_ups:
            if needs in have and missing not in have:
                ask(tool, reason)
        for claim in claims:
            if claim.claim_type == "maintenance_end_date" and "maintenance_ticket" not in have:
                ask(
                    "get_maintenance_tickets",
                    f"Email mentions maintenance at {claim.subject}; check the ticket.",
                    plant_id=claim.subject,
                )
            if claim.claim_type == "inventory_available" and "finished_goods_inventory" not in have:
                ask("get_finished_goods_inventory", "Email mentions unallocated inventory; verify in WMS.")
        if "label_artwork" in have and event["type"] == "artwork_delay":
            for record_type, tool in (
                ("printer_quote", "get_printer_quote"),
                ("packaging_inventory", "get_packaging_inventory"),
                ("change_request", "get_change_request"),
            ):
                if record_type not in have:
                    ask(tool, "Artwork delay: need print lead time, packaging stock and change scope.")
        # Deliberately does not ask for market requirements or approval policy: the agent's
        # required-evidence checklist must catch omissions like these.
        return want

    def explain(self, event: dict[str, Any], outcome: str, findings: list[dict], options: list[dict]) -> str:
        feasible = [o for o in options if o["feasibility"] == "feasible"]
        parts = [f"{event['summary']} Outcome: {outcome.replace('_', ' ').lower()}."]
        if outcome == "RESOLVED":
            parts.append("No open exceptions on current records; monitoring continues until departure.")
            return " ".join(parts)
        if findings:
            parts.append("Findings: " + "; ".join(f["title"] for f in findings) + ".")
        if feasible:
            best = min(feasible, key=lambda o: (o["delay_days"] or 0, o["est_cost_usd"] or 0))
            parts.append(
                f"Lowest-delay feasible option: {best['title']} (act by {best['latest_action_date']}, "
                f"departure {best['resulting_etd']})."
            )
        else:
            parts.append("No option is feasible on current evidence; a human decision is required.")
        parts.append("The agent has not approved, submitted, booked or contacted anything.")
        return " ".join(parts)


# ---------------------------------------------------------------------------
# Anthropic implementation
# ---------------------------------------------------------------------------

CLAIMS_SCHEMA = {
    "type": "object",
    "properties": {
        "claims": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "claim_type": {"type": "string", "enum": list(CLAIM_TYPES)},
                    "subject": {"type": "string"},
                    "value": {"type": "string"},
                    "quote": {"type": "string"},
                },
                "required": ["claim_type", "subject", "value", "quote"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["claims"],
    "additionalProperties": False,
}

TOOLS_SCHEMA = {
    "type": "object",
    "properties": {
        "requests": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "plant_id": {"type": "string"},
                    "reason": {"type": "string"},
                },
                "required": ["name", "plant_id", "reason"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["requests"],
    "additionalProperties": False,
}

SUMMARY_SCHEMA = {
    "type": "object",
    "properties": {"summary": {"type": "string"}},
    "required": ["summary"],
    "additionalProperties": False,
}


class AnthropicLLM:
    """Claude through the Anthropic SDK. Credentials come from the environment, never from code."""

    name = "anthropic"

    def __init__(self, model: str, effort: str = "medium", client: Any = None) -> None:
        if client is None:
            try:
                import anthropic
            except ImportError as exc:  # optional dependency
                raise LLMError("Install the optional extra: uv sync --extra llm") from exc
            client = anthropic.Anthropic()
        self.client = client
        self.model = model
        self.effort = effort
        self.usage = Usage()

    def _call_json(self, prompt: str, schema: dict[str, Any]) -> dict[str, Any]:
        response = self.client.beta.messages.create(
            model=self.model,
            max_tokens=16000,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            system=SYSTEM_PROMPT,
            messages=[{"role": "user", "content": prompt}],
            output_config={"effort": self.effort, "format": {"type": "json_schema", "schema": schema}},
        )
        self._track(response)
        if response.stop_reason in ("refusal", "max_tokens"):
            raise LLMError(f"Model stopped with {response.stop_reason}")
        text = "".join(block.text for block in response.content if block.type == "text")
        try:
            return json.loads(text)
        except json.JSONDecodeError as exc:
            raise LLMError("Model returned invalid JSON") from exc

    def _track(self, response: Any) -> None:
        usage = response.usage
        price_in, price_out = PRICES_PER_MTOK.get(self.model, (0.0, 0.0))
        self.usage.calls += 1
        self.usage.input_tokens += usage.input_tokens
        self.usage.output_tokens += usage.output_tokens
        self.usage.cost_usd += (usage.input_tokens * price_in + usage.output_tokens * price_out) / 1_000_000

    def interpret_message(self, message: Record) -> list[Claim]:
        prompt = (
            "Extract factual claims from this email. Use only these claim types: "
            f"{', '.join(CLAIM_TYPES)}. For proposed_action, value must be one of {', '.join(PROPOSED_ACTIONS)}. "
            "Dates as YYYY-MM-DD (the email was sent on "
            f"{message.effective_at}). Plant subjects as 'P-<number>'. 'quote' must be copied verbatim from the "
            "email. Return an empty list if nothing applies.\n\nEMAIL:\n" + message.data["body"]
        )
        data = self._call_json(prompt, CLAIMS_SCHEMA)
        ref = message.ref("body")
        return [Claim(c["claim_type"], c["subject"], c["value"], c["quote"], ref) for c in data["claims"]]

    def select_tools(
        self,
        event: dict[str, Any],
        catalogue: list[dict[str, Any]],
        gathered: dict[str, list[str]],
        claims: list[Claim],
        round_no: int,
    ) -> list[ToolRequest]:
        prompt = (
            f"Round {round_no}. Event: {json.dumps(event)}\n"
            f"Records gathered so far (type -> ids): {json.dumps(gathered)}\n"
            f"Claims from messages: {json.dumps([c.__dict__ | {'source': c.source.label()} for c in claims], default=str)}\n"
            f"Available read-only tools: {json.dumps(catalogue)}\n"
            "Choose the next tools needed to judge whether the shipment date still holds and what recovery options "
            "exist. Do not repeat tools already used. Use plant_id only for get_maintenance_tickets (else empty "
            "string). Return an empty list when you have enough."
        )
        data = self._call_json(prompt, TOOLS_SCHEMA)
        return [
            ToolRequest(r["name"], {"plant_id": r["plant_id"]} if r["plant_id"] else {}, r["reason"])
            for r in data["requests"]
        ]

    def explain(self, event: dict[str, Any], outcome: str, findings: list[dict], options: list[dict]) -> str:
        prompt = (
            "Write a 3-5 sentence plain-language briefing for the export team using ONLY the facts below. "
            "Do not add requirements, dates or options. Do not say anything is compliant or approved. "
            "End by stating that a human must decide.\n"
            f"Event: {event['summary']}\nOutcome: {outcome}\nFindings: {json.dumps(findings)}\n"
            f"Options: {json.dumps(options)}"
        )
        return self._call_json(prompt, SUMMARY_SCHEMA)["summary"]


def make_llm(provider: str, model: str, effort: str) -> LLM:
    if provider == "demo":
        return DemoLLM()
    if provider == "anthropic":
        return AnthropicLLM(model=model, effort=effort)
    raise ValueError(f"Unknown LLM provider '{provider}' (use demo or anthropic)")
