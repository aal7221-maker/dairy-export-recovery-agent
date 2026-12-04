"""Small server-rendered web UI: run scenarios, inspect evidence and trace, enter what-if data,
record human decisions."""

from __future__ import annotations

import asyncio
from datetime import date
from pathlib import Path

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from .agent import RecoveryAgent
from .bizdays import parse_date
from .cli import build
from .config import load_settings
from .evaluation import evaluate
from .llm import DemoLLM
from .manual import EDITABLE, ManualInputError, add_manual_message, create_manual_version, editable_fields, form_value
from .review import DECISIONS, ROLES, ReviewError, record_decision
from .scenarios import next_update
from .store import Store
from .views import NOTICES, dashboard, run_view


def _notice(request: Request) -> dict[str, str | None]:
    """Expose a short confirmation toast to every page, keyed by ?notice=<code>."""
    return {"notice": NOTICES.get(request.query_params.get("notice", ""))}


TEMPLATES = Jinja2Templates(directory=str(Path(__file__).parent / "templates"), context_processors=[_notice])


def create_app(store: Store | None = None, agent: RecoveryAgent | None = None) -> FastAPI:
    if store is None or agent is None:
        _settings, _scenarios, store, agent = build()
    scenarios = agent.scenarios
    for sid, scenario in scenarios.items():
        if store.latest(sid, "order") is None:
            store.load_scenario(scenario)

    app = FastAPI(title="Dairy Export Recovery Agent (synthetic demo)")
    request_lock = asyncio.Lock()

    @app.middleware("http")
    async def one_request_at_a_time(request: Request, call_next):
        """The store shares one SQLite connection; serialise requests so concurrent clicks cannot collide."""
        async with request_lock:
            return await call_next(request)

    def _scenario_or_404(sid: str) -> dict:
        if sid not in scenarios:
            raise HTTPException(404, "Unknown scenario")
        return scenarios[sid]

    def _sim_date(sid: str) -> date:
        """Simulated 'today' for a scenario: that of its latest run, else the scenario start."""
        runs = store.list_runs(sid)
        return parse_date(runs[0]["sim_now"] if runs else scenarios[sid]["now"])

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request):
        return TEMPLATES.TemplateResponse(
            request,
            "index.html",
            {
                "dash": dashboard(store, scenarios),
                "runs": store.list_runs(),
                "llm": agent.llm.name,
                "active": "dashboard",
            },
        )

    @app.post("/scenarios/{sid}/run")
    def run_scenario(sid: str):
        """Run the agent on the scenario's current data (including any what-if edits)."""
        _scenario_or_404(sid)
        return RedirectResponse(f"/runs/{agent.run(sid)}?notice=ran", status_code=303)

    @app.post("/scenarios/{sid}/reset")
    def reset_scenario(sid: str):
        """Discard manual edits, simulated updates and runs for this scenario."""
        store.load_scenario(_scenario_or_404(sid))
        return RedirectResponse("/?notice=reset", status_code=303)

    @app.post("/scenarios/{sid}/messages", response_class=HTMLResponse)
    def paste_message(
        request: Request,
        sid: str,
        entered_by: str = Form(""),
        sender: str = Form(""),
        subject: str = Form(""),
        body: str = Form(""),
        from_run: str = Form(""),
    ):
        scenario = _scenario_or_404(sid)
        try:
            record = add_manual_message(
                store,
                sid,
                scenario["event"]["context"]["order_id"],
                sender=sender,
                subject=subject,
                body=body,
                entered_by=entered_by,
                sim_date=_sim_date(sid),
            )
        except ManualInputError as exc:
            if from_run:
                return _render_run(request, from_run, str(exc), status_code=400)
            raise HTTPException(400, str(exc)) from exc
        new_id = agent.run_after_manual_input(
            sid, record, f"email pasted ({record.record_id}: {record.data['subject']})"
        )
        return RedirectResponse(f"/runs/{new_id}?notice=emailed", status_code=303)

    @app.get("/runs/{run_id}", response_class=HTMLResponse)
    def show_run(request: Request, run_id: str):
        return _render_run(request, run_id, None)

    @app.post("/runs/{run_id}/decision", response_class=HTMLResponse)
    def decide(
        request: Request,
        run_id: str,
        decided_by: str = Form(""),
        role: str = Form(""),
        decision: str = Form(""),
        option_id: str = Form(""),
        comment: str = Form(""),
    ):
        try:
            record_decision(
                store,
                run_id,
                decided_by=decided_by,
                role=role,
                decision=decision,
                option_id=option_id or None,
                comment=comment,
            )
        except ReviewError as exc:
            return _render_run(request, run_id, str(exc), status_code=400)
        return RedirectResponse(f"/runs/{run_id}?notice=decided#decision", status_code=303)

    @app.post("/runs/{run_id}/recheck")
    def recheck(request: Request, run_id: str):
        try:
            new_id = agent.recheck(run_id)
        except ValueError as exc:
            return _render_run(request, run_id, str(exc), status_code=400)
        return RedirectResponse(f"/runs/{new_id}?notice=rechecked", status_code=303)

    @app.get("/records/{sid}/{record_id}/{version}", response_class=HTMLResponse)
    def show_record(request: Request, sid: str, record_id: str, version: int):
        return _render_record(request, sid, record_id, version, None)

    @app.post("/records/{sid}/{record_id}/{version}/edit", response_class=HTMLResponse)
    async def edit_record(request: Request, sid: str, record_id: str, version: int):
        _scenario_or_404(sid)
        form = {k: str(v) for k, v in (await request.form()).items()}
        try:
            record = create_manual_version(
                store,
                sid,
                record_id,
                version,
                form,
                entered_by=form.get("entered_by", ""),
                note=form.get("note", ""),
                sim_date=_sim_date(sid),
            )
        except ManualInputError as exc:
            return _render_record(request, sid, record_id, version, str(exc), form=form, status_code=400)
        changed = ", ".join(record.data["_manual"]["changed_fields"])
        new_id = agent.run_after_manual_input(sid, record, f"{record_id} v{record.version} ({changed})")
        return RedirectResponse(f"/runs/{new_id}?notice=edited", status_code=303)

    @app.get("/eval", response_class=HTMLResponse)
    def show_eval(request: Request):
        # Always the free deterministic provider: a page view must never trigger paid LLM calls.
        # `uv run dera eval` evaluates the configured provider instead.
        eval_agent = RecoveryAgent(Store(":memory:"), DemoLLM(), scenarios)
        report = evaluate(eval_agent.store, eval_agent, load_settings().data_dir / "eval" / "labels.json")
        return TEMPLATES.TemplateResponse(request, "eval.html", {"report": report, "active": "eval"})

    def _render_record(
        request: Request,
        sid: str,
        record_id: str,
        version: int,
        error: str | None,
        form: dict[str, str] | None = None,
        status_code: int = 200,
    ):
        _scenario_or_404(sid)
        record = store.get_record(sid, record_id, version)
        if record is None:
            raise HTTPException(404, "Record version not found")
        versions = store.record_versions(sid, record_id)
        fields = [
            {"spec": spec, "value": (form or {}).get(spec.name, form_value(spec, record.data.get(spec.name)))}
            for spec in editable_fields(record.type)
        ]
        return TEMPLATES.TemplateResponse(
            request,
            "record.html",
            {
                "sid": sid,
                "record": record,
                "versions": versions,
                "latest": versions[-1],
                "fields": fields,
                "form": form or {},
                "error": error,
                "synthetic_notice": scenarios[sid]["synthetic_notice"],
            },
            status_code=status_code,
        )

    def _render_run(request: Request, run_id: str, error: str | None, status_code: int = 200):
        run = store.get_run(run_id)
        if run is None:
            raise HTTPException(404, "Unknown run")
        sid = run["scenario_id"]
        pending = next_update(scenarios[sid], store.applied_update_ids(sid))
        children = [r for r in store.list_runs(sid) if r["parent_run_id"] == run_id]
        editable = []
        for record_type, summaries in run["result"].get("evidence", {}).items():
            if record_type not in EDITABLE:
                continue
            for record_id in sorted({s["record_id"] for s in summaries}):
                editable.append({"type": record_type, "record": store.record_versions(sid, record_id)[-1]})
        return TEMPLATES.TemplateResponse(
            request,
            "run.html",
            {
                "run": run,
                "r": run["result"],
                "v": run_view(run),
                "active": "dashboard",
                "audit": store.audit_log(run_id),
                "decisions": store.decisions(run_id),
                "pending_update": pending,
                "children": children,
                "roles": ROLES,
                "decision_types": DECISIONS,
                "editable": editable,
                "error": error,
            },
            status_code=status_code,
        )

    return app
