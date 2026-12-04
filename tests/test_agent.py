"""Agent behaviour: tool use, evidence gaps, infeasible options, LLM guardrails, stopping for humans."""

import pytest
from conftest import codes, options_by_id

from dera.agent import RecoveryAgent
from dera.llm import DemoLLM
from dera.models import Claim, ToolRequest
from dera.review import ReviewError, record_decision


def test_plant_change_holds_and_flags_identifier_mismatch(agent, store):
    run = store.get_run(agent.run("A"))
    assert run["outcome"] == "HOLD_RECOMMENDED"
    assert {"LABEL_PLANT_MISMATCH", "PLANT_NOT_ON_EXPORT_LIST", "CONFLICTING_EVIDENCE"} == codes(run)


def test_options_depending_on_unverified_eligibility_or_unapproved_label_are_not_feasible(agent, store):
    opts = options_by_id(store.get_run(agent.run("A")))
    new_plant = opts["produce_at_new_plant"]
    assert new_plant["feasibility"] == "blocked"
    assert any("market eligibility unverified" in b for b in new_plant["blockers"])
    assert any("No approved label prints EST-205" in b for b in new_plant["blockers"])

    c_opts = options_by_id(store.get_run(agent.run("C")))
    assert c_opts["old_packaging_with_oversticker"]["feasibility"] == "blocked"
    assert c_opts["old_packaging_as_is"]["feasibility"] == "blocked"
    # New film depends on a label Legal has not approved yet: conditional, never feasible.
    assert c_opts["print_new_artwork_rush"]["feasibility"] == "conditional"
    assert not [o for o in c_opts.values() if o["feasibility"] == "feasible"]


def test_unsupported_proposal_from_email_is_not_offered_as_feasible(agent, store):
    opts = options_by_id(store.get_run(agent.run("B")))
    assert opts["expedite_certificate_processing"]["feasibility"] == "unsupported"
    assert opts["submit_certificate_by_latest_date"]["feasibility"] == "feasible"
    assert opts["submit_certificate_by_latest_date"]["latest_action_date"] == "2026-12-04"


def test_missing_evidence_is_reported_and_no_dependent_option_is_invented(scenarios, store):
    scenarios["A"]["records"] = [r for r in scenarios["A"]["records"] if r["type"] != "export_list"]
    store.load_scenario(scenarios["A"])
    agent = RecoveryAgent(store, DemoLLM(), scenarios)
    run = store.get_run(agent.run("A"))
    assert "MISSING_EVIDENCE" in codes(run)
    assert "export_list" in run["result"]["missing_evidence"]
    assert "PLANT_NOT_ON_EXPORT_LIST" not in codes(run)  # cannot assert listing without the list
    assert not [o for o in run["result"]["options"] if o["feasibility"] == "feasible"]
    assert run["status"] == "AWAITING_HUMAN_REVIEW"


def test_checklist_fills_evidence_the_llm_did_not_request(agent, store):
    calls = store.get_run(agent.run("A"))["result"]["tool_calls"]
    by_checklist = {c["tool"] for c in calls if c["chosen_by"] == "checklist"}
    assert {"get_market_requirements", "get_approval_policy"} <= by_checklist
    assert any(c["tool"] == "get_maintenance_tickets" and c["args"] == {"plant_id": "P-101"} for c in calls)


def test_agent_stops_for_human_approval_and_never_decides(agent, store):
    run_id = agent.run("B")
    run = store.get_run(run_id)
    assert run["status"] == "AWAITING_HUMAN_REVIEW"
    assert store.decisions(run_id) == []
    kinds = [a["kind"] for a in store.audit_log(run_id)]
    assert kinds[-1] == "stopped_for_human_review"
    assert "decision_recorded" not in kinds


def test_human_cannot_select_blocked_option_but_can_select_feasible_one(agent, store):
    run_id = agent.run("A")
    with pytest.raises(ReviewError):
        record_decision(
            store,
            run_id,
            decided_by="Pat",
            role="Export coordinator",
            decision="select_option",
            option_id="produce_at_new_plant",
        )
    result = record_decision(
        store, run_id, decided_by="Pat", role="QA", decision="select_option", option_id="revert_to_approved_plant"
    )
    assert store.get_run(run_id)["status"] == "DECISION_RECORDED"
    # Selecting an option is not an approval: QA's own sign-off stays outstanding even when QA selects.
    assert "QA (plant/label consistency)" in result["outstanding_approvals"]
    with pytest.raises(ReviewError):
        record_decision(store, run_id, decided_by="Pat", role="QA", decision="hold_shipment")


def test_recheck_tracks_resolved_and_open_exceptions(agent, store):
    first = agent.run("C")
    second = store.get_run(agent.recheck(first))
    diff = second["result"]["recheck_diff"]
    assert diff["resolved"] == ["GTIN_IMPACT_UNDETERMINED", "LABEL_NOT_APPROVED"]
    assert second["outcome"] == "RECOVERABLE"
    rush = options_by_id(second)["print_new_artwork_rush"]
    assert rush["feasibility"] == "feasible" and rush["resulting_etd"] == "2027-01-08"
    assert store.get_run(first)["status"] == "SUPERSEDED"


class HallucinatingLLM(DemoLLM):
    def interpret_message(self, message):
        return [Claim("maintenance_end_date", "P-101", "2027-01-02", "maintenance ends Jan 2", message.ref("body"))]

    def select_tools(self, event, catalogue, gathered, claims, round_no):
        extra = [ToolRequest("book_freight", {}, "should be rejected")] if round_no == 1 else []
        return extra + super().select_tools(event, catalogue, gathered, claims, round_no)


def test_unverifiable_llm_claims_and_unknown_tools_are_rejected(scenarios, store):
    agent = RecoveryAgent(store, HallucinatingLLM(), scenarios)
    run_id = agent.run("A")
    result = store.get_run(run_id)["result"]
    assert result["claims"] == []
    assert result["rejected_claims"][0]["rejected_because"].startswith("quote does not appear")
    audit = store.audit_log(run_id)
    assert any(a["kind"] == "tool_request_rejected" and a["payload"]["name"] == "book_freight" for a in audit)
    assert all(c["tool"] != "book_freight" for c in result["tool_calls"])
