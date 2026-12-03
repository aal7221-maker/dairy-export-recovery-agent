"""Small server-rendered web UI: run scenarios, inspect evidence and trace, record human decisions."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from .agent import RecoveryAgent
from .cli import build
from .evaluation import evaluate
from .llm import make_llm
from .review import DECISIONS, ROLES, ReviewError, record_decision
from .scenarios import next_update
from .store import Store

TEMPLATES = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))


def create_app(store: Store | None = None, agent: RecoveryAgent | None = None) -> FastAPI:
    if store is None or agent is None:
        settings, _scenarios, store, agent = build()
    else:
        settings = None
    scenarios = agent.scenarios
    for sid, scenario in scenarios.items():
        if store.latest(sid, "order") is None:
            store.load_scenario(scenario)

    app = FastAPI(title="Dairy Export Recovery Agent (synthetic demo)")

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request):
        return TEMPLATES.TemplateResponse(
            request, "index.html", {"scenarios": scenarios, "runs": store.list_runs(), "llm": agent.llm.name}
        )

    @app.post("/scenarios/{sid}/run")
    def run_scenario(sid: str):
        if sid not in scenarios:
            raise HTTPException(404, "Unknown scenario")
        store.load_scenario(scenarios[sid])
        return RedirectResponse(f"/runs/{agent.run(sid)}", status_code=303)

    @app.get("/runs/{run_id}", response_class=HTMLResponse)
    def show_run(request: Request, run_id: str, error: str | None = None):
        return _render_run(request, run_id, error)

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
        return RedirectResponse(f"/runs/{run_id}", status_code=303)

    @app.post("/runs/{run_id}/recheck")
    def recheck(request: Request, run_id: str):
        try:
            new_id = agent.recheck(run_id)
        except ValueError as exc:
            return _render_run(request, run_id, str(exc), status_code=400)
        return RedirectResponse(f"/runs/{new_id}", status_code=303)

    @app.get("/records/{sid}/{record_id}/{version}", response_class=HTMLResponse)
    def show_record(request: Request, sid: str, record_id: str, version: int):
        record = store.get_record(sid, record_id, version)
        if record is None:
            raise HTTPException(404, "Record version not found")
        return TEMPLATES.TemplateResponse(
            request,
            "record.html",
            {
                "sid": sid,
                "record": record,
                "versions": store.record_versions(sid, record_id),
                "notice": scenarios[sid]["synthetic_notice"],
            },
        )

    @app.get("/eval", response_class=HTMLResponse)
    def show_eval(request: Request):
        provider = settings.llm_provider if settings else agent.llm.name
        eval_store = Store(":memory:")
        eval_agent = RecoveryAgent(
            eval_store,
            make_llm(provider, getattr(settings, "llm_model", ""), getattr(settings, "llm_effort", "medium")),
            scenarios,
        )
        labels = (settings.data_dir if settings else Path("data")) / "eval" / "labels.json"
        report = evaluate(eval_store, eval_agent, labels)
        return TEMPLATES.TemplateResponse(request, "eval.html", {"report": report})

    def _render_run(request: Request, run_id: str, error: str | None, status_code: int = 200):
        run = store.get_run(run_id)
        if run is None:
            raise HTTPException(404, "Unknown run")
        sid = run["scenario_id"]
        pending = next_update(scenarios[sid], store.applied_update_ids(sid))
        children = [r for r in store.list_runs(sid) if r["parent_run_id"] == run_id]
        return TEMPLATES.TemplateResponse(
            request,
            "run.html",
            {
                "run": run,
                "r": run["result"],
                "audit": store.audit_log(run_id),
                "decisions": store.decisions(run_id),
                "pending_update": pending,
                "children": children,
                "roles": ROLES,
                "decision_types": DECISIONS,
                "error": error,
            },
            status_code=status_code,
        )

    return app
