"""Anthropic adapter (fake client, no network), evaluation totals, and web UI smoke tests."""

import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from dera.config import PROJECT_ROOT
from dera.evaluation import evaluate
from dera.llm import AnthropicLLM, LLMError
from dera.models import Record
from dera.web import create_app


class FakeMessages:
    def __init__(self, payload, stop_reason="end_turn"):
        self.payload, self.stop_reason, self.calls = payload, stop_reason, []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return SimpleNamespace(
            stop_reason=self.stop_reason,
            content=[SimpleNamespace(type="text", text=json.dumps(self.payload))],
            usage=SimpleNamespace(input_tokens=1000, output_tokens=200),
        )


def fake_client(payload, stop_reason="end_turn"):
    messages = FakeMessages(payload, stop_reason)
    return SimpleNamespace(beta=SimpleNamespace(messages=messages)), messages


MESSAGE = Record("EM-1", 1, "message", "test", "2026-12-03", {}, {"body": "Plant 101 is down until Jan 12."})


def test_anthropic_adapter_uses_structured_output_and_tracks_cost():
    client, messages = fake_client(
        {
            "claims": [
                {
                    "claim_type": "maintenance_end_date",
                    "subject": "P-101",
                    "value": "2027-01-12",
                    "quote": "down until Jan 12",
                }
            ]
        }
    )
    llm = AnthropicLLM("claude-opus-5-5", client=client)
    [claim] = llm.interpret_message(MESSAGE)
    assert claim.value == "2027-01-12" and claim.source.record_id == "EM-1"
    sent = messages.calls[0]
    assert sent["model"] == "claude-opus-5-5"
    assert sent["output_config"]["format"]["type"] == "json_schema"
    assert llm.usage.calls == 1 and llm.usage.cost_usd == pytest.approx((1000 * 4 + 200 * 20) / 1_000_000)


def test_anthropic_refusal_raises():
    client, _ = fake_client({}, stop_reason="refusal")
    with pytest.raises(LLMError):
        AnthropicLLM("claude-opus-5-5", client=client).interpret_message(MESSAGE)


def test_evaluation_has_no_misses_false_alerts_or_constraint_violations(store, agent):
    report = evaluate(store, agent, PROJECT_ROOT / "data" / "eval" / "labels.json")
    t = report["totals"]
    assert t["runs"] == 6
    assert t["critical_missed"] == 0 and t["false_alerts"] == 0
    assert t["option_constraint_violations"] == 0 and t["unexpected_feasible_options"] == 0
    assert t["outcomes_correct"] == 6


def test_web_flow_run_review_and_recheck(store, agent):
    client = TestClient(create_app(store, agent))
    assert client.get("/").status_code == 200
    page = client.post("/scenarios/A/run", follow_redirects=True)
    assert page.status_code == 200 and "Recovery options for human review" in page.text
    run_id = page.url.path.rsplit("/", 1)[-1]  # ignore ?notice= toast parameter
    assert "Agent run complete" in page.text
    bad = client.post(
        f"/runs/{run_id}/decision",
        data={"decided_by": "Pat", "role": "QA", "decision": "select_option", "option_id": "produce_at_new_plant"},
    )
    assert bad.status_code == 400 and "blocked" in bad.text
    assert client.get("/records/A/PP-1001/2").status_code == 200
    rechecked = client.post(f"/runs/{run_id}/recheck", follow_redirects=True)
    assert "Re-check result" in rechecked.text
