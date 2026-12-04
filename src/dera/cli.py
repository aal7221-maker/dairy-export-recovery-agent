"""Command line: dera demo | eval | serve | reset."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from .agent import RecoveryAgent
from .config import PROJECT_ROOT, load_settings
from .evaluation import evaluate, render_markdown
from .llm import make_llm
from .scenarios import load_scenarios
from .store import Store


def build(db_path=None):
    settings = load_settings()
    scenarios = load_scenarios(settings.data_dir)
    store = Store(db_path or settings.db_path)
    agent = RecoveryAgent(store, make_llm(settings.llm_provider, settings.llm_model, settings.llm_effort), scenarios)
    return settings, scenarios, store, agent


def _print_run(store: Store, run_id: str) -> None:
    run = store.get_run(run_id)
    r = run["result"]
    print(f"\n=== {run['scenario_id']}: {r['scenario_title']}  [{run_id}]  sim date {run['sim_now']}")
    print(f"    {r['synthetic_notice']}")
    print(f"Outcome: {run['outcome']}   Status: {run['status']}")
    print("Tool calls:")
    for c in r["tool_calls"]:
        print(
            f"  {c['step']:>2}. {c['tool']}({', '.join(f'{k}={v}' for k, v in c['args'].items())})"
            f" by {c['chosen_by']} -> {', '.join(c['returned'])}"
        )
    if r["claims"]:
        print("Claims from messages (quotes verified):")
        for c in r["claims"]:
            print(f'  - {c["claim_type"]}={c["value"]}  "{c["quote"]}"')
    print("Findings:")
    for f in r["findings"] or [{"severity": "-", "code": "none", "title": "No open exceptions"}]:
        print(f"  [{f['severity']}] {f['code']}: {f['title']}")
    print("Options:")
    for o in r["options"]:
        print(
            f"  - {o['option_id']} [{o['feasibility']}] etd={o['resulting_etd']} delay={o['delay_days']}"
            f" cost={o['est_cost_usd']} act_by={o['latest_action_date']}"
        )
    if "recheck_diff" in r:
        print(f"Re-check diff: {r['recheck_diff']}")
    print(f"Explanation: {r['explanation']}")
    print(f"Metrics: {json.dumps(r['metrics'])}")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="dera", description="Dairy Export Recovery Agent (synthetic demo)")
    sub = parser.add_subparsers(dest="cmd", required=True)
    demo = sub.add_parser("demo", help="Reload scenario(s) from data/, run the agent and print the trace")
    demo.add_argument("scenario", nargs="?", default="all", help="A, B, C or all")
    demo.add_argument("--recheck", action="store_true", help="Also apply the simulated update and re-check")
    sub.add_parser("eval", help="Run the labelled evaluation and write reports/")
    serve = sub.add_parser("serve", help="Start the web UI")
    serve.add_argument("--port", type=int, default=8000)
    sub.add_parser("reset", help="Reload all scenario data (clears runs)")
    args = parser.parse_args(argv)

    if args.cmd == "serve":
        import uvicorn

        from .web import create_app

        uvicorn.run(create_app(), host="127.0.0.1", port=args.port)
        return

    settings, scenarios, store, agent = build()
    if args.cmd == "reset":
        for scenario in scenarios.values():
            store.load_scenario(scenario)
        print(f"Reloaded {len(scenarios)} scenarios into {settings.db_path}")
    elif args.cmd == "demo":
        ids = list(scenarios) if args.scenario.lower() == "all" else [args.scenario.upper()]
        unknown = [sid for sid in ids if sid not in scenarios]
        if unknown:
            parser.error(f"unknown scenario {unknown[0]!r}; choose from {', '.join(scenarios)} or all")
        for sid in ids:
            store.load_scenario(scenarios[sid])
            run_id = agent.run(sid)
            _print_run(store, run_id)
            if args.recheck:
                _print_run(store, agent.recheck(run_id))
    elif args.cmd == "eval":
        # Fresh in-memory store: evaluation reloads scenarios and must not wipe the user's runs or edits.
        eval_agent = RecoveryAgent(Store(":memory:"), agent.llm, scenarios)
        report = evaluate(eval_agent.store, eval_agent, settings.data_dir / "eval" / "labels.json")
        out = Path(os.environ.get("DERA_REPORTS_DIR", PROJECT_ROOT / "reports"))
        out.mkdir(parents=True, exist_ok=True)
        (out / "eval_report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        (out / "eval_report.md").write_text(render_markdown(report), encoding="utf-8")
        print(render_markdown(report))
        print(f"Wrote {out / 'eval_report.md'}")
