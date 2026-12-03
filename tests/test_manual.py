"""Manual what-if input: validation, versioning, self-declared guardrails, re-run, UI flow."""

from datetime import date

import pytest
from conftest import codes, options_by_id
from fastapi.testclient import TestClient

from dera.manual import ManualInputError, add_manual_message, create_manual_version, editable_fields, form_value
from dera.web import create_app

SIM = date(2026, 12, 3)


def edit(store, sid, record_id, changes, name="Tester"):
    """Submit the record's current values with some fields changed, like the UI form does."""
    base = store.record_versions(sid, record_id)[-1]
    form = {s.name: form_value(s, base.data.get(s.name)) for s in editable_fields(base.type)}
    form.update(changes)
    return create_manual_version(store, sid, record_id, base.version, form, entered_by=name, sim_date=SIM)


def test_manual_edit_creates_new_marked_version_and_keeps_history(store):
    record = edit(store, "B", "CR-2002", {"planned_submit_date": "2026-12-04"})
    assert record.version == 3 and record.is_manual
    assert record.source_system == "Manual entry (UI) by Tester"
    assert record.data["_manual"]["changed_fields"] == ["planned_submit_date"]
    assert store.get_record("B", "CR-2002", 2).data["planned_submit_date"] == "2026-12-09"  # untouched


@pytest.mark.parametrize(
    ("record_id", "changes", "message"),
    [
        ("CR-2002", {"planned_submit_date": "12/04/2026"}, "YYYY-MM-DD"),
        ("CR-2002", {"planned_submit_date": "2026-02-30"}, "not a valid date"),
        ("CR-2002", {"status": "approved"}, "choose one of"),
        ("CR-2002", {"status": "submitted"}, "submitted_date is required"),
        ("LT", {"cert_agency_bd": "-1"}, "zero or more"),
        ("LT", {"cert_agency_bd": "five"}, "not a valid int"),
        ("SHP-2002", {"etd": "2026-12-16"}, "listed sailings"),
        ("PP-2002", {"plant_id": "<script>"}, "letters, digits"),
        ("CR-2002", {}, "No field was changed"),
    ],
)
def test_invalid_manual_input_is_rejected(store, record_id, changes, message):
    with pytest.raises(ManualInputError, match=message):
        edit(store, "B", record_id, changes)


def test_name_required_and_stale_version_rejected(store):
    with pytest.raises(ManualInputError, match="name is required"):
        edit(store, "B", "CR-2002", {"planned_submit_date": "2026-12-04"}, name=" ")
    with pytest.raises(ManualInputError, match="changed since you opened it"):
        create_manual_version(store, "B", "CR-2002", 1, {}, entered_by="Tester", sim_date=SIM)


def test_manual_edit_reruns_agent_and_reports_resolution(agent, store):
    agent.run("B")
    record = edit(store, "B", "CR-2002", {"planned_submit_date": "2026-12-04"})
    run = store.get_run(agent.run_after_manual_input("B", record, "submit earlier"))
    assert run["outcome"] == "RESOLVED"
    assert run["result"]["recheck_diff"]["resolved"] == ["CERT_LEAD_TIME_INSUFFICIENT"]
    assert run["result"]["manual_refs"] == ["CR-2002 v3"]
    assert run["trigger"]["manual"] is True


def test_typed_label_approval_is_self_declared_and_cannot_make_options_feasible(agent, store):
    record = edit(store, "C", "LBL-CHED-CL", {"legal_status": "approved", "approved_markets": "CL"})
    assert record.unverified() == {"legal_status": "approved", "approved_markets": ["CL"]}
    run = store.get_run(agent.run_after_manual_input("C", record, "legal approved?"))
    assert {"LABEL_NOT_APPROVED", "PACKAGING_LATE"} <= codes(run)  # typing "approved" must not shorten dates
    assert not [o for o in run["result"]["options"] if o["feasibility"] == "feasible"]
    rush = options_by_id(run)["print_new_artwork_rush"]
    assert rush["feasibility"] == "conditional" and rush["resulting_etd"] == "2027-01-15"  # same as without the edit


def test_typed_export_list_entry_does_not_establish_eligibility(agent, store):
    record = edit(store, "A", "XL-CL", {"establishments": "EST-101, EST-330, EST-205"})
    assert record.unverified() == {"establishments": ["EST-205"]}
    run = store.get_run(agent.run_after_manual_input("A", record, "added EST-205"))
    finding = next(f for f in run["result"]["findings"] if f["code"] == "PLANT_NOT_ON_EXPORT_LIST")
    assert "manual entry" in finding["detail"]
    assert options_by_id(run)["produce_at_new_plant"]["feasibility"] == "blocked"


def test_plan_data_edits_are_not_marked_self_declared(store):
    """Dates and quantities are what-if plan inputs, not approvals, so they feed the calculation directly."""
    assert edit(store, "C", "PQ-77", {"standard_bd": "5"}).unverified() == {}


def test_pasted_email_is_interpreted_with_verified_quotes(agent, store):
    agent.run("A")
    msg = add_manual_message(
        store,
        "A",
        "SO-1001",
        sender="ops@example.com",
        subject="Line 3",
        body="Update: Line 3 at Plant 101 is down for maintenance until Jan 20.",
        entered_by="Tester",
        sim_date=SIM,
    )
    run = store.get_run(agent.run_after_manual_input("A", msg, "email pasted"))
    values = {(c["claim_type"], c["value"]) for c in run["result"]["claims"]}
    assert ("maintenance_end_date", "2027-01-20") in values
    # With a Jan 20 end date no listed sailing works, so the revert option depends on which date is right.
    assert options_by_id(run)["revert_to_approved_plant"]["feasibility"] == "conditional"


def test_empty_or_anonymous_email_is_rejected(store):
    with pytest.raises(ManualInputError):
        add_manual_message(store, "A", "SO-1001", sender="", subject="", body="  ", entered_by="T", sim_date=SIM)
    with pytest.raises(ManualInputError):
        add_manual_message(store, "A", "SO-1001", sender="", subject="", body="hi", entered_by="", sim_date=SIM)


def test_web_edit_paste_and_reset(store, agent):
    client = TestClient(create_app(store, agent))
    first = client.post("/scenarios/B/run", follow_redirects=True)
    assert "What-if input" in first.text
    assert "Save as v3 and re-run agent" in client.get("/records/B/CR-2002/2").text
    form = {"entered_by": "Pat", "status": "not_started", "submitted_date": ""}
    bad = client.post("/records/B/CR-2002/2/edit", data={**form, "planned_submit_date": "bad"})
    assert bad.status_code == 400 and "not a valid date" in bad.text
    ok = client.post(
        "/records/B/CR-2002/2/edit", data={**form, "planned_submit_date": "2026-12-04"}, follow_redirects=True
    )
    assert "what-if data" in ok.text and "RESOLVED" in ok.text
    pasted = client.post(
        "/scenarios/B/messages",
        data={"entered_by": "Pat", "body": "Please ask USDA to expedite."},
        follow_redirects=True,
    )
    assert pasted.status_code == 200 and "MSG-MANUAL-1" in pasted.text
    client.post("/scenarios/B/reset")
    assert store.latest("B", "certificate_request", order_id="SO-2002").version == 2
    assert store.list_runs("B") == []
