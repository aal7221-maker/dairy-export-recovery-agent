"""The recovery agent: one bounded, observable loop.

event -> LLM chooses read-only tools (validated) -> gather records -> LLM interprets messages
(quotes verified) -> required-evidence checklist fills gaps -> deterministic rules -> options
-> explanation -> STOP for human review. `recheck` applies a simulated update and runs again.
Every step is written to the append-only audit log.
"""

from __future__ import annotations

import time
from dataclasses import asdict
from datetime import date
from typing import Any

from .bizdays import make_holidays, parse_date
from .llm import LLM, LLMError
from .models import Claim, Finding, Record
from .options import generate_options
from .rules import Ctx, classify_outcome, run_all_checks
from .scenarios import next_update
from .store import Store
from .tools import TOOL_FOR_TYPE, TOOLS, catalogue, resolve_args, run_tool

MAX_ROUNDS = 5
MAX_TOOL_CALLS = 30

BASE_REQUIRED = (
    "order",
    "shipment_plan",
    "production_plan",
    "certificate_request",
    "lead_times",
    "market_requirements",
    "approval_policy",
    "label_artwork",
    "plant_registry",
    "export_list",
    "message",
)
REQUIRED_BY_EVENT = {
    "production_plant_change": BASE_REQUIRED + ("maintenance_ticket", "finished_goods_inventory"),
    "certificate_plan_change": BASE_REQUIRED + ("lab_release",),
    "artwork_delay": BASE_REQUIRED + ("packaging_inventory", "printer_quote", "change_request"),
}
AGENT_LIMITS = (
    "The agent is read-only. It does not declare compliance, approve products or labels, submit filings, "
    "book freight or contact external parties. Those decisions belong to authorized staff."
)


def _to_jsonable(obj: Any) -> Any:
    return asdict(obj)


class RecoveryAgent:
    def __init__(self, store: Store, llm: LLM, scenarios: dict[str, dict[str, Any]]):
        self.store = store
        self.llm = llm
        self.scenarios = scenarios

    # ------------------------------------------------------------------
    def run(
        self,
        scenario_id: str,
        *,
        trigger: dict[str, Any] | None = None,
        now: date | None = None,
        parent_run_id: str | None = None,
    ) -> str:
        scenario = self.scenarios[scenario_id]
        trigger = trigger or scenario["event"]
        now = now or parse_date(scenario["now"])
        run_id = self.store.create_run(scenario_id, trigger, now.isoformat(), self.llm.name, parent_run_id)
        started = time.perf_counter()
        usage_before = self.llm.usage.as_dict()
        self.store.audit(run_id, "system", "event_received", trigger)

        state = _RunState(context=dict(trigger["context"]))
        self._gather_with_llm(run_id, scenario_id, trigger, state)
        missing = self._apply_checklist(run_id, scenario_id, trigger["type"], state)

        ctx = Ctx(
            now=now, holidays=make_holidays(scenario.get("holidays", [])), records=state.records, claims=state.claims
        )
        findings = _missing_evidence_findings(missing) + run_all_checks(ctx)
        for f in findings:
            self.store.audit(run_id, "rules", "finding", {"code": f.code, "severity": f.severity, "title": f.title})
        options = generate_options(ctx, findings) if findings else []
        for o in options:
            self.store.audit(
                run_id, "rules", "option_assessed", {"option_id": o.option_id, "feasibility": o.feasibility}
            )
        outcome = classify_outcome(findings, options)

        findings_json = [_to_jsonable(f) for f in findings]
        options_json = [_to_jsonable(o) for o in options]
        explanation = self._explain(run_id, trigger, outcome, findings_json, options_json)
        status = "AWAITING_HUMAN_REVIEW" if outcome != "RESOLVED" else "RESOLVED"
        elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
        usage_after = self.llm.usage.as_dict()
        result = {
            "synthetic_notice": scenario.get("synthetic_notice", ""),
            "scenario_title": scenario["title"],
            "shipment": _shipment_summary(ctx),
            "outcome": outcome,
            "explanation": explanation,
            "limits": AGENT_LIMITS,
            "tool_calls": state.tool_calls,
            "claims": [_to_jsonable(c) for c in state.claims],
            "rejected_claims": state.rejected_claims,
            "evidence": {t: [_record_summary(r) for r in recs] for t, recs in state.records.items()},
            "missing_evidence": missing,
            "manual_refs": sorted(
                f"{r.record_id} v{r.version}" for recs in state.records.values() for r in recs if r.is_manual
            ),
            "findings": findings_json,
            "options": options_json,
            "metrics": {
                "processing_ms": elapsed_ms,
                "tool_calls": len(state.tool_calls),
                "llm_provider": self.llm.name,
                "llm_calls": usage_after["calls"] - usage_before["calls"],
                "llm_input_tokens": usage_after["input_tokens"] - usage_before["input_tokens"],
                "llm_output_tokens": usage_after["output_tokens"] - usage_before["output_tokens"],
                "llm_cost_usd": round(usage_after["cost_usd"] - usage_before["cost_usd"], 6),
            },
        }
        self.store.finish_run(run_id, status, outcome, result)
        self.store.audit(
            run_id,
            "agent",
            "stopped_for_human_review" if status != "RESOLVED" else "resolved",
            {"outcome": outcome, "status": status},
        )
        return run_id

    # ------------------------------------------------------------------
    def recheck(self, run_id: str) -> str:
        """Apply the next simulated record update and re-run against the same exception."""
        run = self.store.get_run(run_id)
        if run is None:
            raise ValueError(f"Unknown run {run_id}")
        scenario_id = run["scenario_id"]
        update = next_update(self.scenarios[scenario_id], self.store.applied_update_ids(scenario_id))
        if update is None:
            raise ValueError("No further simulated updates for this scenario")
        self.store.apply_update(scenario_id, update)
        self.store.audit(
            run_id, "monitor", "update_applied", {"update_id": update["update_id"], "label": update["label"]}
        )
        refs = [{"record_id": r["record_id"], "version": r["version"]} for r in update["records"]]
        trigger = self._follow_up_trigger(
            scenario_id, update["update_id"], update["received_at"], f"Re-check after update: {update['label']}.", refs
        )
        return self._rerun(run, scenario_id, trigger, parse_date(update["received_at"]))

    def run_after_manual_input(self, scenario_id: str, record: Record, summary: str) -> str:
        """Re-run the scenario after a manual what-if edit, compared with the latest run (if any)."""
        runs = self.store.list_runs(scenario_id)
        parent = self.store.get_run(runs[0]["run_id"]) if runs else None
        now = parse_date(parent["sim_now"]) if parent else parse_date(self.scenarios[scenario_id]["now"])
        if parent:
            self.store.audit(
                parent["run_id"],
                "human",
                "manual_input",
                {"record": f"{record.record_id} v{record.version}", "summary": summary},
            )
        trigger = self._follow_up_trigger(
            scenario_id,
            f"MANUAL-{record.record_id}-v{record.version}",
            now.isoformat(),
            f"Manual what-if input: {summary}",
            [{"record_id": record.record_id, "version": record.version}],
        )
        trigger["manual"] = True
        return self._rerun(parent, scenario_id, trigger, now)

    def _follow_up_trigger(
        self, scenario_id: str, event_id: str, received_at: str, summary: str, refs: list[dict[str, Any]]
    ) -> dict[str, Any]:
        original = self.scenarios[scenario_id]["event"]
        return {
            "event_id": event_id,
            "type": original["type"],
            "received_at": received_at,
            "change_effective_at": received_at,
            "context": original["context"],
            "summary": summary,
            "record_refs": refs,
        }

    def _rerun(self, parent: dict[str, Any] | None, scenario_id: str, trigger: dict[str, Any], now: date) -> str:
        """Run again and, when there is a previous run, record which findings were resolved/new."""
        parent_id = parent["run_id"] if parent else None
        new_id = self.run(scenario_id, trigger=trigger, now=now, parent_run_id=parent_id)
        if parent is None:
            return new_id
        new_run = self.store.get_run(new_id)
        before = {f["code"] for f in parent["result"].get("findings", [])}
        after = {f["code"] for f in new_run["result"]["findings"]}
        diff = {"resolved": sorted(before - after), "still_open": sorted(before & after), "new": sorted(after - before)}
        new_run["result"]["recheck_diff"] = diff
        self.store.finish_run(new_id, new_run["status"], new_run["outcome"], new_run["result"])
        self.store.audit(new_id, "monitor", "recheck_diff", diff)
        if parent["status"] in ("AWAITING_HUMAN_REVIEW", "DECISION_RECORDED"):
            self.store.set_status(parent_id, "SUPERSEDED")
        return new_id

    # ------------------------------------------------------------------
    def _gather_with_llm(self, run_id: str, scenario_id: str, trigger: dict[str, Any], state: _RunState) -> None:
        for round_no in range(1, MAX_ROUNDS + 1):
            try:
                requests = self.llm.select_tools(trigger, catalogue(), state.gathered_ids(), state.claims, round_no)
            except LLMError as exc:
                self.store.audit(run_id, "llm", "tool_selection_failed", {"error": str(exc)})
                return
            executed = 0
            for req in requests:
                if len(state.tool_calls) >= MAX_TOOL_CALLS:
                    self.store.audit(run_id, "agent", "tool_budget_exhausted", {"limit": MAX_TOOL_CALLS})
                    return
                if req.name not in TOOLS:
                    self.store.audit(
                        run_id, "agent", "tool_request_rejected", {"name": req.name, "reason": "unknown tool"}
                    )
                    continue
                if self._call_tool(
                    run_id, scenario_id, req.name, req.args, state, chooser=self.llm.name, reason=req.reason
                ):
                    executed += 1
            self._interpret_messages(run_id, state)
            if executed == 0:
                return

    def _apply_checklist(self, run_id: str, scenario_id: str, event_type: str, state: _RunState) -> list[str]:
        required = REQUIRED_BY_EVENT.get(event_type, BASE_REQUIRED)
        for record_type in required:
            if record_type in state.records or record_type in state.searched_types:
                continue
            tool_name = TOOL_FOR_TYPE[record_type]
            args = {"plant_id": state.approved_plant_id()} if record_type == "maintenance_ticket" else {}
            self._call_tool(
                run_id,
                scenario_id,
                tool_name,
                args,
                state,
                chooser="checklist",
                reason=f"Required evidence for {event_type} not yet gathered.",
            )
        self._interpret_messages(run_id, state)
        missing = [t for t in required if not state.records.get(t)]
        if missing:
            self.store.audit(run_id, "agent", "missing_evidence", {"record_types": missing})
        return missing

    def _call_tool(
        self,
        run_id: str,
        scenario_id: str,
        name: str,
        args: dict[str, Any],
        state: _RunState,
        *,
        chooser: str,
        reason: str,
    ) -> bool:
        tool = TOOLS[name]
        try:
            resolved = resolve_args(tool, args, state.context)
        except ValueError as exc:
            self.store.audit(run_id, "agent", "tool_request_rejected", {"name": name, "reason": str(exc)})
            return False
        key = (name, tuple(sorted(resolved.items())))
        if key in state.called:
            return False
        state.called.add(key)
        records = run_tool(self.store, scenario_id, tool, resolved)
        state.searched_types.add(tool.record_type)
        if records:
            existing = {(r.record_id, r.version) for r in state.records.get(tool.record_type, [])}
            state.records.setdefault(tool.record_type, []).extend(
                r for r in records if (r.record_id, r.version) not in existing
            )
        state.update_context(records)
        entry = {
            "step": len(state.tool_calls) + 1,
            "tool": name,
            "args": resolved,
            "chosen_by": chooser,
            "reason": reason,
            "returned": [f"{r.record_id} v{r.version}" for r in records] or ["(no record found)"],
        }
        state.tool_calls.append(entry)
        self.store.audit(run_id, chooser, "tool_call", entry)
        return True

    def _interpret_messages(self, run_id: str, state: _RunState) -> None:
        for message in state.records.get("message", []):
            key = (message.record_id, message.version)
            if key in state.interpreted:
                continue
            state.interpreted.add(key)
            try:
                claims = self.llm.interpret_message(message)
            except LLMError as exc:
                self.store.audit(
                    run_id, "llm", "interpretation_failed", {"message": message.record_id, "error": str(exc)}
                )
                continue
            for claim in claims:
                problem = verify_claim(claim, message)
                if problem:
                    state.rejected_claims.append({**_to_jsonable(claim), "rejected_because": problem})
                    self.store.audit(run_id, "agent", "claim_rejected", {"quote": claim.quote, "reason": problem})
                else:
                    state.claims.append(claim)
                    self.store.audit(
                        run_id,
                        self.llm.name,
                        "claim_extracted",
                        {"type": claim.claim_type, "value": claim.value, "quote": claim.quote},
                    )

    def _explain(
        self, run_id: str, trigger: dict[str, Any], outcome: str, findings: list[dict], options: list[dict]
    ) -> str:
        try:
            text = self.llm.explain(trigger, outcome, findings, options)
        except LLMError as exc:
            self.store.audit(run_id, "llm", "explanation_failed", {"error": str(exc)})
            text = f"Outcome: {outcome}. (Automatic explanation unavailable; see findings and options.)"
        self.store.audit(run_id, self.llm.name, "explanation", {"text": text})
        return text


class _RunState:
    def __init__(self, context: dict[str, Any]):
        self.context = context
        self.records: dict[str, list[Record]] = {}
        self.claims: list[Claim] = []
        self.rejected_claims: list[dict[str, Any]] = []
        self.tool_calls: list[dict[str, Any]] = []
        self.called: set[tuple] = set()
        self.searched_types: set[str] = set()
        self.interpreted: set[tuple[str, int]] = set()

    def gathered_ids(self) -> dict[str, list[str]]:
        return {t: [f"{r.record_id} v{r.version}" for r in recs] for t, recs in self.records.items()}

    def update_context(self, records: list[Record]) -> None:
        for r in records:
            if r.type == "production_plan":
                self.context.setdefault("plant_id", r.data["plant_id"])

    def approved_plant_id(self) -> str | None:
        """Plant whose establishment number is printed on the approved label (if known)."""
        label = (self.records.get("label_artwork") or [None])[-1]
        registry = (self.records.get("plant_registry") or [None])[-1]
        if label and registry:
            for plant_id, info in registry.data["plants"].items():
                if info["establishment_number"] == label.data.get("establishment_number"):
                    return plant_id
        return self.context.get("plant_id")


def verify_claim(claim: Claim, message: Record) -> str | None:
    """Deterministic guard against hallucinated LLM output. Returns a reason if rejected."""
    if claim.quote not in message.data["body"]:
        return "quote does not appear verbatim in the source message"
    if claim.claim_type in ("maintenance_end_date", "artwork_proof_date"):
        try:
            parse_date(claim.value)
        except ValueError:
            return "value is not an ISO date"
    if claim.claim_type in ("legal_review_business_days", "inventory_available") and not claim.value.isdigit():
        return "value is not a whole number"
    return None


def _missing_evidence_findings(missing: list[str]) -> list[Finding]:
    if not missing:
        return []
    return [
        Finding(
            "MISSING_EVIDENCE",
            "critical",
            "Required evidence not found",
            f"No record found for: {', '.join(missing)}. Checks that depend on them were skipped and no option "
            "relying on them is offered. Human review required.",
            (),
            needs_human=True,
        )
    ]


def _shipment_summary(ctx: Ctx) -> dict[str, Any]:
    """Key facts for the page header (empty values when the records are missing)."""
    order, ship, prod = ctx.one("order"), ctx.one("shipment_plan"), ctx.one("production_plan")
    data = order.data if order else {}
    return {
        "plant_id": prod.data.get("plant_id") if prod else None,
        "port": ship.data.get("port") if ship else None,
        "order_id": order.keys.get("order_id") if order else None,
        "sku": data.get("sku"),
        "description": data.get("description"),
        "destination": data.get("destination"),
        "quantity_cases": data.get("quantity_cases"),
        "pallets": data.get("pallets"),
        "customer": data.get("customer"),
        "etd": ship.data.get("etd") if ship else None,
        "sim_now": ctx.now.isoformat(),
    }


def _record_summary(r: Record) -> dict[str, Any]:
    return {
        "record_id": r.record_id,
        "version": r.version,
        "source_system": r.source_system,
        "effective_at": r.effective_at,
    }
