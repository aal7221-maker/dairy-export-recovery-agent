# Dairy Export Recovery Agent

An independent portfolio prototype. When a product, plant, packaging or certificate plan changes, the agent
helps an export team work out whether a **first export shipment** is still on track and what can be done.

> **Not a Lactalis system.** All scenario data is synthetic, about a fictional company. The scenarios do not
> describe events at Lactalis or anywhere else. Public sources were used only to ground the rules (see
> [docs/PROBLEM_AND_PLAN.md](docs/PROBLEM_AND_PLAN.md)).

On a change event the agent:

1. **Gathers evidence.** It chooses read-only tools and reads versioned records: order, production plan,
   label, export list, certificate request, lead times, emails and so on.
2. **Interprets emails** into typed claims. Every quote must appear verbatim in the source *and* must itself
   state the claimed date, number, plant or action; anything else is rejected and shown to the reviewer.
3. **Detects broken commitments** with deterministic rules, such as a plant ≠ label ≠ export list mismatch,
   a certificate lead time that misses departure, or packaging that will arrive late.
4. **Computes feasibility** from explicit business-day lead times and lists recovery options. Each option has
   an owner, the latest date to act, the resulting departure, the delay, the cost or the packaging at risk,
   the approvals needed, assumptions and evidence links.
5. **Stops for a human decision**, then **re-checks** the exception after a simulated record update.

It never declares compliance, approves products or labels, submits filings, books freight or contacts anyone.

## Setup

Requires Python 3.12 and [uv](https://docs.astral.sh/uv/).

```powershell
uv sync
```

## Demo (no API key needed)

The default LLM provider is a deterministic stand-in (`demo`), so everything runs offline.

```powershell
uv run dera demo all --recheck
```

```powershell
uv run dera serve
```

Then open http://127.0.0.1:8000. Click **Run agent** on a scenario, inspect the findings, options, evidence
links and agent trace, record a decision, and click **Apply update and re-check**.

```powershell
uv run dera eval
```

This writes [reports/eval_report.md](reports/eval_report.md) and `reports/eval_report.json`.

| Scenario | What changes | Initial outcome | After simulated update |
|---|---|---|---|
| A | Production moves to plant P-205; label prints EST-101; EST-205 not on export list | `HOLD_RECOMMENDED` (two feasible options with a 7-day delay; keeping P-205 is blocked) | EST-205 listed → still on hold: label mismatch remains |
| B | Certificate submission re-planned from Dec 4 to Dec 9 for a Dec 15 departure | `RECOVERABLE` (submit by Dec 7, start by Dec 4; "ask USDA to expedite" marked unsupported) | Submitted Dec 4 → `RESOLVED` |
| C | Spanish artwork proofs slip; Legal not yet approved; old v4 film ($4,620) in stock; GTIN impact unknown | `HUMAN_DECISION_REQUIRED` (all options conditional or blocked) | Legal approves → `RECOVERABLE` via rush print |

**▶ Watch the videos in your browser:** https://aal7221-maker.github.io/dairy-export-recovery-agent/

[![Explainer preview: click to watch the narrated video](docs/demo/explainer_preview.gif)](https://aal7221-maker.github.io/dairy-export-recovery-agent/)

- Narrated explainer, about 2 minutes, plain language, for a non-technical viewer. File:
  [docs/demo/explainer.mp4](docs/demo/explainer.mp4)
- Screen tour, 51 seconds, captions only. File: [docs/demo/demo_walkthrough.mp4](docs/demo/demo_walkthrough.mp4)
- Walkthrough with screenshots: [docs/WALKTHROUGH.md](docs/WALKTHROUGH.md)

## Entering your own data (what-if input)

In the web UI, every run page has a **What-if input** panel:

- **Edit a record.** Open any record, such as the certificate request, label, export list, lead times or
  printer quote, then change fields in the form and save. The edit is validated: real dates, non-negative
  numbers, allowed choices, and departure dates that match a listed sailing. It is saved as a **new version**
  marked "manual entry" with your name; earlier versions are kept. The agent then re-runs and shows which
  findings were resolved, are still open, or are new.
- **Paste an email.** It is stored as a message record and interpreted into claims, with each quote checked
  against the text. The demo provider recognises only a few phrasings; set `DERA_LLM_PROVIDER=anthropic` to
  interpret free text.
- **Self-declared values.** Approvals (QA/Legal "approved", added approved markets), export-list entries and
  COA releases typed by hand are treated as **self-declared**. The agent shows them, but they never make an
  option feasible or shorten a timeline, because only the source system can grant them.
- **Reset** on the scenario list restores the original synthetic data.

This is a what-if and demo tool. In real use, corrections belong in the source systems (ERP, PLM, WMS),
which the agent only reads. Keep using fictional values here, and don't enter real company or customer data.

## Using a real LLM (optional)

```powershell
uv sync --extra llm
```

```powershell
$env:DERA_LLM_PROVIDER = "anthropic"; uv run dera demo B
```

Credentials come from the Anthropic SDK's own sources (`ANTHROPIC_API_KEY` or an `ant auth login` profile),
never from this repo. `DERA_LLM_MODEL` defaults to `claude-opus-5-5` and `DERA_LLM_EFFORT` to `medium`.
Requests use JSON-schema structured output. The agent still verifies every quote and tool name, and runs
record token counts and cost. The live-API path is covered by tests with a fake client only; it has not been
run against the real API in this repo.

## Tests and lint

```powershell
uv run pytest
```

```powershell
uv run ruff check .; uv run ruff format --check .
```

Coverage (currently 93%):

```powershell
uv run pytest --cov=dera --cov-report=term-missing
```

## Layout

| Path | Responsibility |
|---|---|
| `data/scenarios/*.json` | Synthetic versioned source records, change events, simulated updates |
| `src/dera/store.py` | SQLite: versioned records, runs, append-only audit log, decisions |
| `src/dera/tools.py` | Read-only tool registry |
| `src/dera/bizdays.py`, `rules.py`, `options.py` | Deterministic checks, date math, costs, option feasibility |
| `src/dera/llm.py` | LLM interface: `DemoLLM` and `AnthropicLLM` |
| `src/dera/agent.py` | Bounded agent loop, evidence checklist, re-check |
| `src/dera/review.py` | Human decisions (the only way an option gets chosen) |
| `src/dera/manual.py` | What-if input: validated manual record versions and pasted emails |
| `src/dera/evaluation.py`, `data/eval/labels.json` | Labelled evaluation |
| `src/dera/web.py`, `views.py`, `templates/` | FastAPI + Jinja2 UI; `views.py` turns run results into plain-language status, suggested path and dashboard cards |

## Documents

- [Problem statement and plan, with sourced facts vs. assumptions](docs/PROBLEM_AND_PLAN.md)
- [Architecture](docs/ARCHITECTURE.md)
- [Business case and limits](docs/BUSINESS_CASE_AND_LIMITS.md)
- [Demo walkthrough](docs/WALKTHROUGH.md)
- [UI design notes: patterns borrowed from leading logistics and trade software](docs/UI_DESIGN_NOTES.md)
