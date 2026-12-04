"""Regression tests for the externally reported issues: record versioning, simulated clock, claim support."""

import pytest
from test_manual import edit

from dera.claims import verify_claim
from dera.models import Claim, Record

# ---- 1. what-if edits must not collide with simulated updates --------------------------------


def test_update_after_manual_edit_appends_next_version_and_cites_it(agent, store):
    first = agent.run("B")
    manual = edit(store, "B", "CR-2002", {"planned_submit_date": "2026-12-07"})
    assert manual.version == 3  # the update file also says v3

    second = store.get_run(agent.recheck(first))  # previously: sqlite3.IntegrityError

    latest = store.record_versions("B", "CR-2002")[-1]
    assert latest.version == 4 and not latest.is_manual and latest.data["status"] == "submitted"
    assert {"record_id": "CR-2002", "version": 4} in second["trigger"]["record_refs"]
    assert second["outcome"] == "RESOLVED"


# ---- 2. the simulated clock never moves backward ---------------------------------------------


def test_fresh_run_after_update_keeps_the_update_date(agent, store):
    rechecked = store.get_run(agent.recheck(agent.run("B")))
    fresh = store.get_run(agent.run("B"))
    assert rechecked["sim_now"] == fresh["sim_now"] == "2026-12-04"
    assert agent.sim_date("B").isoformat() == "2026-12-04"
    assert agent.sim_date("A").isoformat() == "2026-12-03"  # untouched scenario keeps its start date


# ---- 4. claims must be supported by their own quote -----------------------------------------

BODY = (
    "Hi team, Line 3 at Plant 101 is down for maintenance until Jan 12. We moved SO-1001 to Plant 205. "
    "Plant 101 still has 1,100 cases of DX-CHED-200 in lot L-2611. Legal needs 3 business days after proofs. "
    "Proofs due 2026-12-10. Can we ask USDA to expedite?"
)
MESSAGE = Record("EM-T", 1, "message", "test", "2026-12-03", {}, {"body": BODY})


def claim(claim_type, subject, value, quote):
    return Claim(claim_type, subject, value, quote, MESSAGE.ref("body"))


@pytest.mark.parametrize(
    "c",
    [
        claim("maintenance_end_date", "P-101", "2027-01-12", "Plant 101 is down for maintenance until Jan 12"),
        claim("plant_change", "SO-1001", "P-205", "moved SO-1001 to Plant 205"),
        claim("inventory_available", "L-2611", "1100", "1,100 cases of DX-CHED-200 in lot L-2611"),
        claim("legal_review_business_days", "legal review", "3", "needs 3 business days after proofs"),
        claim("artwork_proof_date", "artwork", "2026-12-10", "Proofs due 2026-12-10"),
        claim("proposed_action", "certificate", "expedite_certificate_processing", "ask USDA to expedite"),
    ],
)
def test_supported_claims_are_accepted(c):
    assert verify_claim(c, MESSAGE) is None


@pytest.mark.parametrize(
    ("c", "reason"),
    [
        (
            claim("maintenance_end_date", "P-101", "2027-03-30", "Plant 101 is down for maintenance until Jan 12"),
            "date",
        ),
        (
            claim("maintenance_end_date", "P-205", "2027-01-12", "Plant 101 is down for maintenance until Jan 12"),
            "plant",
        ),
        (claim("plant_change", "SO-1001", "P-999", "moved SO-1001 to Plant 205"), "plant"),
        (claim("inventory_available", "L-2611", "2200", "1,100 cases of DX-CHED-200 in lot L-2611"), "quantity"),
        (claim("inventory_available", "L-9999", "1100", "1,100 cases of DX-CHED-200 in lot L-2611"), "lot"),
        (
            claim("legal_review_business_days", "legal review", "5", "needs 3 business days after proofs"),
            "business days",
        ),
        (claim("proposed_action", "packaging", "use_old_packaging_with_sticker", "ask USDA to expedite"), "propose"),
        (claim("proposed_action", "x", "book_freight_now", "ask USDA to expedite"), "unknown proposed action"),
        (claim("unknown_type", "x", "y", "ask USDA to expedite"), "unknown claim type"),
        (claim("plant_change", "SO-1001", "P-205", "moved SO-1001 to Plant 206"), "verbatim"),
    ],
)
def test_unsupported_claims_are_rejected_with_a_reason(c, reason):
    problem = verify_claim(c, MESSAGE)
    assert problem is not None and reason in problem
