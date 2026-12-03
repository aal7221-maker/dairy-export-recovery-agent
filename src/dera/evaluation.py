"""Evaluate the agent on the labelled synthetic scenarios.

Reports critical exceptions detected/missed, false alerts, whether options respect their stated
constraints (re-verified independently of the option generator), change-to-alert time, tool
calls and LLM cost. It does not compute any business ROI.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

from .agent import RecoveryAgent
from .bizdays import parse_date
from .models import BLOCKED, CONDITIONAL, FEASIBLE, UNSUPPORTED
from .store import Store


def verify_option_constraints(option: dict[str, Any], sim_now: date, sailings: list[str]) -> list[str]:
    """Independent checks on one option. Returns a list of violations (empty = OK)."""
    problems = []
    timeline = option.get("timeline", {})
    if option["feasibility"] == FEASIBLE:
        if option["blockers"] or option["conditions"]:
            problems.append("feasible option still lists blockers or conditions")
        if not option["latest_action_date"] or parse_date(option["latest_action_date"]) < sim_now:
            problems.append("latest action date missing or already passed")
        if option["resulting_etd"] not in sailings:
            problems.append("resulting departure is not a listed sailing")
        signed, etd = timeline.get("cert_signed_est"), timeline.get("etd")
        if not signed or not etd or parse_date(signed) >= parse_date(etd):
            problems.append("certificate signature not before departure")
        if not option["evidence"]:
            problems.append("no evidence references")
    if option["feasibility"] in (BLOCKED, UNSUPPORTED) and not option["blockers"]:
        problems.append("blocked/unsupported option gives no reason")
    if option["feasibility"] == CONDITIONAL and not option["conditions"]:
        problems.append("conditional option gives no condition")
    return problems


def score_run(run: dict[str, Any], expected: dict[str, Any], sailings: list[str]) -> dict[str, Any]:
    result = run["result"]
    found = {f["code"] for f in result["findings"]}
    options = {o["option_id"]: o for o in result["options"]}
    critical = set(expected["critical"])
    violations = {
        oid: probs
        for oid, o in options.items()
        if (probs := verify_option_constraints(o, parse_date(run["sim_now"]), sailings))
    }
    feasible_ok = [oid for oid in expected["feasible"] if options.get(oid, {}).get("feasibility") == FEASIBLE]
    not_feasible_ok = [
        oid for oid in expected["not_feasible"] if oid in options and options[oid]["feasibility"] != FEASIBLE
    ]
    unexpected_feasible = [
        oid for oid, o in options.items() if o["feasibility"] == FEASIBLE and oid not in expected["feasible"]
    ]
    return {
        "outcome": run["outcome"],
        "outcome_expected": expected["outcome"],
        "outcome_ok": run["outcome"] == expected["outcome"],
        "critical_detected": sorted(critical & found),
        "critical_missed": sorted(critical - found),
        "false_alerts": sorted(found - set(expected["findings"])),
        "expected_feasible_confirmed": f"{len(feasible_ok)}/{len(expected['feasible'])}",
        "expected_infeasible_withheld": f"{len(not_feasible_ok)}/{len(expected['not_feasible'])}",
        "unexpected_feasible": unexpected_feasible,
        "constraint_violations": violations,
        "options_checked": len(options),
        "metrics": result["metrics"],
        "stopped_for_human": run["status"] in ("AWAITING_HUMAN_REVIEW", "RESOLVED"),
    }


def evaluate(store: Store, agent: RecoveryAgent, labels_path: Path) -> dict[str, Any]:
    labels = json.loads(labels_path.read_text(encoding="utf-8"))
    report: dict[str, Any] = {"scenarios": {}}
    for sid, scenario in agent.scenarios.items():
        if sid not in labels:
            continue
        store.load_scenario(scenario)
        first = store.get_run(agent.run(sid))
        sailings_first = _sailings(store, sid, scenario)
        second = store.get_run(agent.recheck(first["run_id"]))
        report["scenarios"][sid] = {
            "title": scenario["title"],
            "initial": score_run(first, labels[sid]["initial"], sailings_first),
            "after_update": score_run(second, labels[sid]["after_update"], _sailings(store, sid, scenario)),
        }
    report["totals"] = _totals(report["scenarios"])
    return report


def _sailings(store: Store, sid: str, scenario: dict[str, Any]) -> list[str]:
    order_id = scenario["event"]["context"]["order_id"]
    ship = store.latest(sid, "shipment_plan", order_id=order_id)
    return ship.data["sailings"] if ship else []


def _totals(scenarios: dict[str, Any]) -> dict[str, Any]:
    phases = [p for s in scenarios.values() for p in (s["initial"], s["after_update"])]
    return {
        "runs": len(phases),
        "critical_detected": sum(len(p["critical_detected"]) for p in phases),
        "critical_missed": sum(len(p["critical_missed"]) for p in phases),
        "false_alerts": sum(len(p["false_alerts"]) for p in phases),
        "outcomes_correct": sum(p["outcome_ok"] for p in phases),
        "options_checked": sum(p["options_checked"] for p in phases),
        "option_constraint_violations": sum(len(p["constraint_violations"]) for p in phases),
        "unexpected_feasible_options": sum(len(p["unexpected_feasible"]) for p in phases),
        "tool_calls": sum(p["metrics"]["tool_calls"] for p in phases),
        "max_processing_ms": max(p["metrics"]["processing_ms"] for p in phases),
        "llm_cost_usd": round(sum(p["metrics"]["llm_cost_usd"] for p in phases), 6),
    }


def render_markdown(report: dict[str, Any]) -> str:
    t = report["totals"]
    lines = [
        "# Evaluation report (synthetic scenarios)",
        "",
        "Generated by `uv run dera eval`. Small hand-labelled set: it shows the agent behaves as specified on "
        "these cases; it is not evidence of real-world accuracy.",
        "",
        "## Totals",
        "",
        "| Metric | Value |",
        "|---|---|",
        f"| Agent runs (initial + re-check) | {t['runs']} |",
        f"| Critical exceptions detected | {t['critical_detected']} |",
        f"| Critical exceptions missed | {t['critical_missed']} |",
        f"| False alerts (findings not in labels) | {t['false_alerts']} |",
        f"| Outcome classification correct | {t['outcomes_correct']}/{t['runs']} |",
        f"| Options checked against constraints | {t['options_checked']} |",
        f"| Option constraint violations | {t['option_constraint_violations']} |",
        f"| Options marked feasible that labels say should not be | {t['unexpected_feasible_options']} |",
        f"| Tool calls (all runs) | {t['tool_calls']} |",
        f"| Max change-to-alert processing time | {t['max_processing_ms']} ms |",
        f"| LLM cost (all runs) | ${t['llm_cost_usd']} |",
        "",
        "## Per scenario",
        "",
        "| Scenario | Phase | Outcome (expected) | Critical detected | Missed | False alerts | Feasible confirmed |"
        " Infeasible withheld | Violations | Tool calls | ms |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for sid, s in report["scenarios"].items():
        for phase in ("initial", "after_update"):
            p = s[phase]
            lines.append(
                f"| {sid} | {phase} | {p['outcome']} ({p['outcome_expected']}) | {', '.join(p['critical_detected']) or '-'} "
                f"| {', '.join(p['critical_missed']) or '-'} | {', '.join(p['false_alerts']) or '-'} "
                f"| {p['expected_feasible_confirmed']} | {p['expected_infeasible_withheld']} "
                f"| {len(p['constraint_violations'])} | {p['metrics']['tool_calls']} | {p['metrics']['processing_ms']} |"
            )
    lines += [
        "",
        "Change-to-alert time is wall-clock processing from receiving the change event to the alert being "
        "ready for review. In the demo provider the LLM is a deterministic stand-in, so LLM cost is $0; with "
        "`DERA_LLM_PROVIDER=anthropic` token counts and cost are recorded per run.",
    ]
    return "\n".join(lines) + "\n"
