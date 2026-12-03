"""Presentation helpers (views.py) and the redesigned pages."""

from fastapi.testclient import TestClient

from dera.views import dashboard, run_view, status_for, suggested_option, timeline_steps
from dera.web import create_app


def opt(option_id, feasibility, delay, cost, act_by="2026-12-10", etd="2026-12-15", timeline=None):
    return {
        "option_id": option_id,
        "feasibility": feasibility,
        "delay_days": delay,
        "est_cost_usd": cost,
        "latest_action_date": act_by,
        "resulting_etd": etd,
        "timeline": timeline or {},
    }


def test_status_is_plain_language_with_icon_and_safe_fallback():
    hold = status_for("HOLD_RECOMMENDED")
    assert hold["label"] == "Hold" and hold["icon"] and hold["tone"] == "crit"
    assert status_for("SOMETHING_NEW")["label"] == "SOMETHING_NEW"


def test_suggested_option_prefers_workable_then_low_delay_cost_and_more_time():
    options = [
        opt("slow", "feasible", 7, 100),
        opt("fast_late_deadline", "feasible", 0, 0, act_by="2026-12-09"),
        opt("fast_early_deadline", "feasible", 0, 0, act_by="2026-12-05"),
        opt("blocked", "blocked", 0, 0),
    ]
    assert suggested_option(options)["option_id"] == "fast_late_deadline"
    assert suggested_option([opt("c", "conditional", 3, 10), opt("b", "blocked", 0, 0)])["option_id"] == "c"
    assert suggested_option([opt("b", "blocked", 0, 0)]) is None


def test_timeline_orders_milestones_and_marks_today():
    steps = timeline_steps(
        opt("x", "feasible", 0, 0, timeline={"etd": "2026-12-15", "pack": "2026-12-01", "cert_submit": "2026-12-07"}),
        "2026-12-03",
    )
    assert [s["key"] for s in steps] == ["pack", "today", "cert_submit", "etd"]
    assert [s["state"] for s in steps] == ["past", "today", "soon", "upcoming"]  # Dec 7 is within 5 days
    assert steps[3]["label"] == "Vessel departs"


def test_run_view_and_dashboard_summarise_runs(agent, store, scenarios):
    run = store.get_run(agent.run("B"))
    view = run_view(run)
    assert view["status"]["label"] == "Recoverable"
    assert view["days_to_etd"] == 12
    assert view["suggested"]["option_id"] == "submit_certificate_by_latest_date"
    assert view["act_by_in_days"] == 1
    agent.run("A")
    dash = dashboard(store, scenarios)
    assert [c["sid"] for c in dash["cards"]] == ["A", "B", "C"]  # hold first, then recoverable, then not run
    assert dash["awaiting_decision"] == 2 and dash["not_run"] == 1
    assert dash["nearest_deadline"] == {"date": "2026-12-04", "sid": "B"}


def test_redesigned_pages_render_key_elements(store, agent):
    client = TestClient(create_app(store, agent))
    home = client.get("/").text
    assert "Waiting for a decision" in home and "Not checked yet" in home
    page = client.post("/scenarios/B/run", follow_redirects=True).text
    for text in (
        "Suggested path",
        "days to booked departure",
        "Choose this option",
        "Recovery options for human review",
        "What-if input",
        "How the agent got here",
    ):
        assert text in page
    assert "Data" in client.get("/records/B/CR-2002/2").text
