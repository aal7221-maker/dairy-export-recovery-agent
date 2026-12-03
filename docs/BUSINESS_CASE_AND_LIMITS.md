# Business case and limits

> Portfolio prototype on synthetic data. Nothing here claims Lactalis has these problems or that this
> tool would save a specific amount. No ROI is claimed.

## Why it could help an export team

The public Export Intern posting describes work this prototype maps to directly:

- coordinating artwork, packaging and recipe changes with QA, Industrial and Purchasing
- getting QA and Legal approval on artwork
- monitoring export packaging inventories and obsolescence
- building "retro planning" with deadlines reviewed with Purchasing, Industrial and Logistics

([job posting](https://recruiting.paylocity.com/Recruiting/Jobs/Details/4645398)).

These tasks share a pattern. A change in one system quietly breaks a commitment held in another, and the
coordinator has to rebuild the chain of dates by hand. The agent automates the cross-check and the date math,
and hands the team a short list of options with deadlines and owners.

Where that matters most, based on documented requirements:

- **Identifier consistency.** For some markets (FDA documents this for Chile), the plant number on the label,
  the certificate and the export list must match, or rejection is likely. A plant switch is easy to approve
  locally and easy to miss for export.
- **Certificate timing.** USDA AMS asks for at least 5 business days and dates certificates when signed.
  Several markets require the certificate to be dated before export, so a late request can cost a sailing.
- **Packaging changes.** Artwork approval, printer lead time and old-version stock interact. GS1 rules decide
  whether a change needs a new GTIN.

## What existing product systems may already cover

Public vendor material reports that Lactalis uses a Pimcore-based PIM, covering recipes, factories and
packaging, with validation workflows and links to SAP, ERP, WMS and GDSN. It also reportedly selected Aptean
PLM (Lascom Edition) for specifications, change control, quality and regulatory compliance. Those systems
likely already hold:

- master data (plants, establishment numbers, GTINs, artwork versions) and approval workflows
- change-control records and their approval status
- possibly some validation rules on product data

This prototype is **not** a replacement for them. Its value would only be the cross-system, shipment-specific
layer: joining a single order's dates (production, certificate, printer, sailing) with the master data and
approvals, and re-checking when any of them change. If the PLM or an ERP workflow already does this for export
orders, the case for this tool is weak. That has to be checked first.

## What must be validated with the team before claiming value

1. **Is the problem real and frequent?** How often do first export shipments slip, and for which causes? The
   three scenarios are plausible, not observed.
2. **Data access.** Can the records be read through APIs or reliable exports? Some will live in email and
   spreadsheets, and some in AS400-era systems (the posting lists AS400). Record versioning may not exist.
3. **Rules and lead times.** Destination requirements must come from export compliance and current official
   sources, not from this repo. Real lead times vary by plant, printer and season.
4. **Approval roles and thresholds.** Who signs off on a ship-date change, extra cost, or label change.
5. **Overlap** with existing PLM/PIM/ERP alerts (see above).
6. **Data handling.** Whether supplier and customer emails may be sent to an external LLM provider at all.

## How a pilot would measure value (instead of assuming it)

Run for one product family and a few destinations over 2–3 months, with a baseline from the prior period:

| Measure | How |
|---|---|
| Avoided delays | Count exceptions the agent raised before the team knew, where acting before the agent's "act by" date kept the sailing. Compare slip rate and average delay days against the baseline. Count only cases the team confirms. |
| Reduced rework | Count relabelling, reprinting or certificate re-issues for first shipments, before and after. |
| Coordinator time saved | Time-log a sample of exception cases with and without the agent (time to a recovery plan everyone agrees on). |
| Packaging protected | Value of old-version packaging written off for launch-related changes, before and after. Use the agent's at-risk numbers only as a leading indicator. |
| Quality of alerts | Precision and recall of findings against the team's own judgement; false alerts per week; missed exceptions found later. |
| Cost to run | LLM tokens and cost per run (recorded per run), plus integration and maintenance effort. |

## Known limits of this prototype

- Synthetic data, three scenarios, one SKU, one order and one destination per run. The evaluation set is tiny
  and was written by the same person as the rules, so passing it shows consistency, not accuracy.
- The demo "LLM" is a regex and policy stand-in. The Anthropic adapter is unit-tested with a fake client and
  has not been run live here. Real emails would be far messier.
- Lead times are point estimates. There is no probability of delay, capacity, or carrier space modelling.
- Costs include only the items in the data (rebooking, cold storage, rush surcharge, extra container).
- Destination rules come from a synthetic file with a `verified` flag. Real rules change, and the official
  lists must be checked directly.
- There is no authentication. The approval role on a decision is self-declared.
