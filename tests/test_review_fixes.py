"""Regression tests for issues found in the full code review, plus CLI coverage."""

import copy

import pytest
from conftest import codes, options_by_id
from fastapi.testclient import TestClient
from test_manual import edit

from dera import cli
from dera.agent import RecoveryAgent
from dera.llm import DemoLLM, LLMError
from dera.review import ReviewError, record_decision
from dera.store import Store
from dera.web import create_app

# ---- CLI ------------------------------------------------------------------


@pytest.fixture
def cli_db(tmp_path, monkeypatch):
    db = tmp_path / "cli.db"
    monkeypatch.setenv("DERA_DB", str(db))
    monkeypatch.setenv("DERA_LLM_PROVIDER", "demo")
    monkeypatch.setenv("DERA_REPORTS_DIR", str(tmp_path / "reports"))  # keep tests from rewriting tracked reports
    return db


def test_cli_demo_prints_trace_and_rejects_unknown_scenario(cli_db, capsys):
    cli.main(["demo", "B", "--recheck"])
    out = capsys.readouterr().out
    assert "Outcome: RECOVERABLE" in out and "Outcome: RESOLVED" in out
    with pytest.raises(SystemExit) as exc:
        cli.main(["demo", "X"])
    assert exc.value.code == 2
    assert "unknown scenario 'X'" in capsys.readouterr().err


def test_cli_eval_does_not_wipe_the_users_runs_or_edits(cli_db, capsys):
    cli.main(["demo", "A"])
    store = Store(cli_db)
    runs_before = store.list_runs()
    edit(store, "A", "LT", {"cert_agency_bd": "6"})
    cli.main(["eval"])
    assert "Critical exceptions missed | 0" in capsys.readouterr().out
    after = Store(cli_db)
    assert after.list_runs() == runs_before
    assert after.latest("A", "lead_times").version == 3  # manual edit survived


def test_cli_reset_reloads_all_scenarios(cli_db, capsys):
    cli.main(["reset"])
    assert "Reloaded 3 scenarios" in capsys.readouterr().out


# ---- options --------------------------------------------------------------


def test_revert_option_is_blocked_when_no_sailing_fits_any_maintenance_date(scenarios):
    scenario = copy.deepcopy(scenarios["A"])
    for rec in scenario["records"]:
        if rec["record_id"] == "MT-77":
            rec["data"]["end"] = "2027-01-28"
        if rec["record_id"] == "EM-A1":
            rec["data"]["body"] = rec["data"]["body"].replace("until Jan 12", "until Jan 28")
    store = Store(":memory:")
    store.load_scenario(scenario)
    agent = RecoveryAgent(store, DemoLLM(), {**scenarios, "A": scenario})
    opts = options_by_id(store.get_run(agent.run("A")))
    assert opts["revert_to_approved_plant"]["feasibility"] == "blocked"
    assert opts["revert_to_approved_plant"]["blockers"]
    split = opts["split_shipment_from_inventory"]
    assert split["feasibility"] == "conditional"
    assert any("balance" in c for c in split["conditions"])


# ---- manual-entry guardrails ----------------------------------------------


def test_typed_label_plant_number_does_not_clear_the_mismatch(agent, store):
    first = agent.run("A")
    agent.recheck(first)  # EST-205 is now on the (verified) export list
    record = edit(store, "A", "LBL-CHED-CL", {"establishment_number": "EST-205"})
    assert record.unverified() == {"establishment_number": "EST-205"}
    run = store.get_run(agent.run_after_manual_input("A", record, "label says EST-205"))
    assert "LABEL_PLANT_MISMATCH" in codes(run)
    new_plant = options_by_id(run)["produce_at_new_plant"]
    assert new_plant["feasibility"] == "blocked"
    assert any("typed by manual entry" in b for b in new_plant["blockers"])


def test_typed_certificate_issued_does_not_clear_lead_time_problem(agent, store):
    agent.run("B")
    record = edit(store, "B", "CR-2002", {"status": "issued", "submitted_date": "2026-12-09"})
    assert record.unverified() == {"status": "issued"}
    run = store.get_run(agent.run_after_manual_input("B", record, "says issued"))
    assert "CERT_LEAD_TIME_INSUFFICIENT" in codes(run)


# ---- review ---------------------------------------------------------------


def test_choosing_conditional_option_keeps_conditions_outstanding(agent, store):
    run_id = agent.run("C")
    result = record_decision(
        store, run_id, decided_by="Pat", role="Purchasing", decision="select_option", option_id="print_new_artwork_rush"
    )
    assert any(item.startswith("Condition: QA and Legal approve") for item in result["outstanding_approvals"])


def test_review_errors_are_readable(agent, store):
    run_id = agent.run("B")
    with pytest.raises(ReviewError, match=r"^Role must be one of: Export coordinator, "):
        record_decision(store, run_id, decided_by="Pat", role="CEO", decision="hold_shipment")


# ---- web ------------------------------------------------------------------


class PaidLLM(DemoLLM):
    """Stands in for a paid provider: any call fails the test."""

    name = "paid"

    def select_tools(self, *args, **kwargs):
        raise LLMError("eval page must not call the configured provider")


def test_eval_page_never_uses_the_configured_provider(store, scenarios):
    client = TestClient(create_app(store, RecoveryAgent(store, PaidLLM(), scenarios)))
    page = client.get("/eval")
    assert page.status_code == 200 and "demo provider" in page.text
