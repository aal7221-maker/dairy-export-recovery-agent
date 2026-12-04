"""Human review: the only path by which a recovery option is chosen.

The agent never calls this module. A decision records who decided, in what role, and which
approvals listed on the option are still outstanding (the prototype does not verify identities).
"""

from __future__ import annotations

from .models import BLOCKED, UNSUPPORTED
from .store import Store

ROLES = ("Export coordinator", "Export compliance", "QA", "Legal", "Sales", "Logistics", "Purchasing", "Management")
DECISIONS = ("select_option", "hold_shipment", "request_more_information", "reject_all_options")


class ReviewError(ValueError):
    pass


def record_decision(
    store: Store,
    run_id: str,
    *,
    decided_by: str,
    role: str,
    decision: str,
    option_id: str | None = None,
    comment: str = "",
) -> dict:
    run = store.get_run(run_id)
    if run is None:
        raise ReviewError(f"Unknown run {run_id}")
    if run["status"] != "AWAITING_HUMAN_REVIEW":
        raise ReviewError(f"Run is {run['status']}; only runs awaiting review accept decisions")
    if not decided_by.strip():
        raise ReviewError("Reviewer name is required")
    if role not in ROLES:
        raise ReviewError(f"Role must be one of: {', '.join(ROLES)}")
    if decision not in DECISIONS:
        raise ReviewError(f"Decision must be one of: {', '.join(DECISIONS)}")
    outstanding: list[str] = []
    if decision == "select_option":
        options = {o["option_id"]: o for o in run["result"].get("options", [])}
        option = options.get(option_id or "")
        if option is None:
            raise ReviewError("Choose one of the listed options")
        if option["feasibility"] in (BLOCKED, UNSUPPORTED):
            raise ReviewError(f"Option '{option_id}' is {option['feasibility']} and cannot be selected")
        # Selecting an option is not an approval, and the reviewer's role is self-declared, so every
        # approval the option needs stays outstanding until it is given in the owning system.
        outstanding = list(option["approvals_required"])
        # A conditional option can be chosen, but its unmet conditions stay on record as outstanding.
        outstanding += [f"Condition: {c}" for c in option.get("conditions", [])]
    store.add_decision(run_id, decided_by.strip(), role, decision, option_id, comment.strip(), outstanding)
    store.set_status(run_id, "DECISION_RECORDED")
    store.audit(
        run_id,
        f"human:{decided_by.strip()}",
        "decision_recorded",
        {"role": role, "decision": decision, "option_id": option_id, "outstanding_approvals": outstanding},
    )
    return {"decision": decision, "option_id": option_id, "outstanding_approvals": outstanding}
