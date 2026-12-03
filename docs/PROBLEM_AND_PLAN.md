# Problem statement and implementation plan

> Independent portfolio project. Not a Lactalis system. All scenario data is
> synthetic and does not describe events at Lactalis or any other company.

## 1. Research: documented facts vs. assumptions

| # | Documented fact | Source |
|---|---|---|
| F1 | The Export Intern coordinates artwork, packaging and recipe changes with QA, Industrial and Purchasing; gets QA and Legal approval on artwork; monitors export packaging inventories and obsolescence; and sets up retro planning with deadlines reviewed with Purchasing, Industrial and Logistics. | [Paylocity job 4645398](https://recruiting.paylocity.com/Recruiting/Jobs/Details/4645398) |
| F2 | Chile, China, the EU, India and the UK impose establishment listing requirements as a precondition for market access, and require sanitary certificates for every dairy shipment. | [FDA Dairy Export Lists](https://www.fda.gov/food/food-export-lists/dairy-export-lists) |
| F3 | For Chile, company name, address and plant/approval number on labels must match the export certificate, which must match the export list; discrepancies make rejection likely. | FDA Dairy Export Lists, Chile section |
| F4 | AMS Dairy Grading Branch asks exporters to allow at least 5 business days to process export certificate requests. | [USDA AMS Dairy Exports](https://www.ams.usda.gov/services/imports-exports/dairy-exports) |
| F5 | AMS dates certificates on the date the request is reviewed and signed; the EU, Vietnam and many other countries require the certificate to be dated before export. | USDA AMS Dairy Exports |
| F6 | Certificates are only issued for product from plants on an eligible plant list, in good standing. | USDA AMS Dairy Exports |
| F7 | GS1 GTIN Management Standard: changes to declared net content, a >20% change in a dimension or gross weight, adding/removing a certification mark, or a primary-brand change require a new GTIN. | [GS1 GTIN Management](https://ref.gs1.org/standards/gtin-management/) |
| F8 | Lactalis reportedly deployed a Pimcore-based PIM (recipes, factories, packaging; workflow-based data validation; connected to SAP, ERP/WMS, GDSN) and selected Aptean PLM (Lascom Edition) for specifications, change control, quality and regulatory compliance. | [DATASOLUTION case study](https://www.datasolution.fr/en/achievements/lactalis/), [Lascom](https://lascom.com/en/resources/lactalis/) (vendor marketing; not independently verified) |

**Assumptions (not documented; labelled in code and UI):**

- A1. The export team already holds the underlying records (orders, production plan,
  label approvals, export-list snapshots, certificate requests, packaging stock) in
  existing systems. The agent reads exports of them. It is not a PIM/PLM.
- A2. All lead times (internal prep, courier, printer, packing) come from scenario
  data. The 5-business-day AMS figure is cited *minimum guidance*, never a guarantee.
- A3. The scenario destination is "Chile" only because FDA documents a concrete
  identifier-matching rule for it (F3). Any other market rule in a scenario carries a
  `verified` flag; unverified rules block options instead of being assumed.
- A4. Approval thresholds (e.g. management sign-off above $1,000 extra cost) are
  synthetic policy values.

## 2. Problem statement

A first export shipment depends on a chain of commitments held in different teams'
systems: the plant on the production plan, the plant number on the approved label,
the establishment on the destination's export list, the sanitary certificate (several
business days, dated before export), and packaging artwork that QA and Legal must
approve before printing. When one link changes (a plant switch, a late certificate
request, delayed artwork), the coordinator must work out by hand which other
commitments are now wrong, whether the ship date still holds, and what can be done by
when. That cross-checking is slow and error-prone, and failures surface late: a
rejected shipment, a missed sailing, obsolete packaging.

**Goal:** an event-driven agent that, on a change, gathers the relevant versioned
records, finds broken commitments with exact checks, computes date feasibility from
explicit lead times, proposes recovery options (owner, deadline, evidence, impact),
and stops for a human decision. It keeps the exception open and re-checks it when
records change.

**Hard limits:** the agent never declares legal compliance, approves a product or
label, submits filings, books freight or contacts external parties.

## 3. Implementation plan

Python 3.12 + uv, SQLite, FastAPI + Jinja2 server-rendered UI, ruff, pytest. One agent
with a bounded loop.

| Layer | Module | Responsibility |
|---|---|---|
| Source records | `store.py`, `data/scenarios/*.json` | Versioned records `(record_id, version)` in SQLite; synthetic scenarios + simulated updates |
| Rules | `rules.py`, `bizdays.py` | Deterministic identifier matching, export-list eligibility, business-day lead-time math, option feasibility, cost arithmetic |
| LLM | `llm.py` | Interpret unstructured emails into typed claims; choose next read-only tools; explain findings. `DemoLLM` (deterministic, no key) and `AnthropicLLM` (env-configured) |
| Tools | `tools.py` | Read-only tool registry over the record store; each result carries record id + version |
| Agent | `agent.py` | Bounded loop: event → choose tools → gather → interpret → required-evidence check → rules → options → explain → `AWAITING_HUMAN_REVIEW`; `recheck()` after updates |
| Run state + audit | `store.py` | Runs, tool calls, findings, options, append-only audit log |
| Human review | `review.py`, UI | Records the decision (name, role, option, comment). The agent cannot approve |
| Evaluation | `evaluation.py`, `data/eval/labels.json` | Detected/missed critical exceptions, false alerts, option constraint checks, change-to-alert time, tool calls, LLM cost |

Scenarios:

- **A – plant change (hold / human decision):** production moves to a plant that is not
  on the destination export list and whose number differs from the approved label. An
  email and a maintenance ticket disagree on the maintenance end date.
- **B – late certificate request (recoverable):** the planned submission date leaves
  too little time before departure; submitting by a computed latest date keeps the
  original ship date.
- **C – artwork delay with old packaging in stock (human decision):** the new label is
  not yet Legal-approved, the standard printer lead time misses the sailing, old film
  is in stock, and the change record leaves GTIN impact undetermined (missing
  evidence).
