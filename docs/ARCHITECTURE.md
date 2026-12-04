# Architecture

One agent, one bounded loop, five separated layers.

```mermaid
flowchart LR
    EV[Change event<br/>or simulated update] --> AG

    subgraph AG[Agent loop - agent.py, max 5 rounds / 30 tool calls]
        direction TB
        S1[LLM chooses next<br/>read-only tools] --> S2[Validate tool name<br/>and args]
        S2 --> S3[Run tool,<br/>record id + version]
        S3 --> S4[LLM interprets emails<br/>into claims]
        S4 --> S5[Verify quote is verbatim<br/>and supports the value]
        S5 --> S1
        S5 --> S6[Required-evidence checklist<br/>fills gaps / reports missing]
        S6 --> S7[Deterministic rules<br/>findings]
        S7 --> S8[Option generator<br/>feasibility, dates, cost]
        S8 --> S9[LLM explanation]
        S9 --> S10((STOP:<br/>awaiting human review))
    end

    DB[(SQLite<br/>versioned records)] -->|read only| S3
    S10 --> UI[Web UI / CLI]
    UI --> HR[review.py<br/>human decision]
    HR --> AU[(audit log + decisions)]
    AG --> AU
    UI -->|apply update + re-check| EV
```

| Layer | Files | Rule |
|---|---|---|
| Source records + versions | `store.py` (`records` table), `data/scenarios` | Never updated in place; a change is a new `(record_id, version)` |
| Rules + calculations | `bizdays.py`, `rules.py`, `options.py` | Pure deterministic code: field comparisons, business days, costs, feasibility |
| LLM interpretation + tool selection | `llm.py`, `claims.py` | Proposes only. Unknown tools are rejected, quotes must appear verbatim and support the claimed value (`claims.py`), and a checklist enforces required evidence |
| Agent run state + audit | `agent.py`, `store.py` (`runs`, `audit_log`) | Every tool call, claim, finding, option and stop is logged |
| Human review + decision | `review.py`, `store.py` (`decisions`) | Only a human selects an option; blocked/unsupported options cannot be selected |

## Key design choices

- **The LLM never decides facts that code can decide.** Dates, identifier matches, lead times, costs and
  feasibility are deterministic. The LLM reads unstructured email text, picks which records to fetch, and
  writes the briefing.
- **Guardrails don't trust the LLM.** A required-evidence checklist per event type re-fetches anything the LLM
  skipped. In demo mode it fills in `market_requirements` and `approval_policy`, which shows up in the trace as
  `chosen_by = checklist`. Claims whose quote is not in the source are rejected and shown in the UI.
- **Feasibility levels.** `feasible`: every date works and nothing depends on an unverified input.
  `conditional`: computable, but waiting on an approval or unverified input. `blocked`: depends on
  unverified eligibility, an unapproved label or an unavailable certificate. `unsupported`: someone proposed
  it, but nothing evidences that it exists.
- **Contradictions are not resolved silently.** When an email and a maintenance ticket disagree, the option is
  computed under both dates. It is only feasible if both give the same sailing.
- **Manual what-if input is a separate, marked path.** The UI can add record versions or pasted emails
  (`manual.py`). They are validated, attributed to a named person, never overwrite earlier versions, and
  trigger a re-run with a resolved/open/new diff. Values that would grant approval or eligibility are stored
  as `unverified`, and the rules ignore them for feasibility and dates. The agent itself still never writes.
- **One simulated clock per shipment.** The simulated date starts at the scenario date and only moves
  forward as updates are applied. Fresh runs, re-checks and what-if re-runs all use it, so dates and records
  are never mixed from different points in time. Updates are appended as the next free version, so they never
  collide with what-if edits.
- **Selecting is not approving.** Recording a decision keeps every approval the option needs outstanding,
  whatever role the reviewer typed.
- **Read-only by construction.** The tool registry has no write, submit, book or send tools.
- **Event source is simulated.** In a pilot, events would come from PLM/PIM change notifications, ERP/MES plan
  changes, or a mailbox watcher. The agent would read through APIs or exports of those systems rather than
  replace them.
