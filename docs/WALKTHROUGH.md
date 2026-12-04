# Demo walkthrough

**Narrated explainer (about 2 min, plain language):** [demo/explainer.mp4](demo/explainer.mp4). It covers the
problem, how the assistant helps in four steps, and the key screens, with no technical background needed.

**Screen tour (51 s, 1280×720):** [demo/demo_walkthrough.mp4](demo/demo_walkthrough.mp4). It opens on the key elements
(plain-language status, departure countdown, act-by date, order facts), then shows route health, the suggested
path, findings, options, the dashboard, what-if input and re-check.

[![Video poster](demo/demo_poster.png)](demo/demo_walkthrough.mp4)

All screens use synthetic data. Screenshots were captured from `uv run dera serve` in demo mode. The layout
follows the patterns described in [UI design notes](UI_DESIGN_NOTES.md): an exceptions-first dashboard, a
plain-language status with a departure countdown, a suggested-path timeline, option cards built for
comparison, and a sticky action rail.

## 1. Pick a scenario

![Scenario list](screenshots/01_scenarios.png)

## 2. Scenario A: a plant change that must be held

Production for SO-1001 moved from P-101 to P-205. The agent fetches the production plan, plant registry,
label and export list. It finds that the label prints EST-101 and that EST-205 is not on the export-list
snapshot, so it recommends a **hold**. It also notices that the planner's email ("until Jan 12") and the
maintenance ticket (Jan 8) disagree. It computes the revert option under both dates, and both give the
Jan 22 sailing. Keeping P-205 is **blocked**: it depends on unverified eligibility and an unapproved label.

![Scenario A run](screenshots/02_run_A_plant_change_hold.png)

Every evidence chip links to the exact record version:

![Evidence record](screenshots/07_evidence_record.png)

## 3. Scenario B: a late certificate request that can be recovered

The certificate request was re-planned to Dec 9 for a Dec 15 departure. With a 5-business-day processing
lead time, the signature would land on Dec 16. The agent works out the latest submission date (Dec 7) and the
latest preparation start (Dec 4), and checks that the lot's COA is released. It marks the sales suggestion to
"ask USDA to expedite" as **unsupported**, because no source documents an expedite service.

![Scenario B run](screenshots/03_run_B_certificate_recoverable.png)

## 4. Scenario C: an artwork delay, then a re-check

Before approval, every print option is **conditional**: Legal has not approved v5, and the GTIN impact is
undetermined because the change record leaves certification marks blank. The old v4 film ($4,620 in stock)
is **blocked** for this market.

![Scenario C initial](screenshots/04_run_C_artwork_initial.png)

After the simulated update (Legal approves on Dec 11, and the change record confirms no certification-mark
change), the re-check resolves two findings. A rush print now keeps the original Jan 8 departure if Purchasing
orders by Dec 14.

![Scenario C after re-check](screenshots/05_run_C_after_recheck.png)

## 5. Human decision

At the bottom of each run page, a reviewer records their name, role, decision and option. Blocked or
unsupported options are refused. The decision lists which approvals on the option are still outstanding. The
agent never records decisions itself.

## 6. What-if input: enter your own data

Open any record from a run's **What-if input** panel and change it. Saving creates a new, marked version and
re-runs the agent. Here the certificate request from scenario B is being edited:

![Edit a record](screenshots/08_whatif_edit_record.png)

Entering an earlier submission date (Dec 4) re-runs the agent, which reports `CERT_LEAD_TIME_INSUFFICIENT`
as resolved.

Typed-in approvals are different. Below, someone sets the scenario C label to "Legal approved, market CL" by
hand. The agent records it, but treats it as **self-declared**: the label is still not approved, packaging is
still late, and every print option stays conditional with the same dates as before. Only a record from the
artwork workflow, like the simulated update in step 4, can change that.

![Self-declared approval](screenshots/09_whatif_self_declared_approval.png)

You can also paste an email. It is stored as a message, interpreted into claims (quotes checked verbatim),
and the agent re-runs. **Reset** on the scenario list restores the original data.

## 7. Evaluation

![Evaluation](screenshots/06_evaluation.png)
