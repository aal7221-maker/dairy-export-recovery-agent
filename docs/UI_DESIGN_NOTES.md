# UI design notes

The second version of the interface borrows *interaction patterns* (not branding or visuals) from leading
logistics and trade software. The sources below are public product pages and buyer guides, read in December
2026. They are vendor claims and were not independently verified.

## What the leading tools do

| Pattern | Seen in | Source |
|---|---|---|
| Plain-language status and key facts at the top; a countdown to the date that matters | Flexport shipment page | [Flexport: the new shipment page](https://www.flexport.com/videos/shipment-details/) |
| A single vertical **milestone timeline** as the centrepiece; estimates become actuals | Flexport shipment page | same |
| An always-visible side panel ("inbox") for tasks and messages, so you act without leaving the page | Flexport shipment page | same |
| Dashboard that leads with **exceptions needing attention** (Flexport says users spent 30–40% less time finding insights) | Flexport Platform 2.0 | [Flexport blog](https://www.flexport.com/blog/introducing-the-flexport-platform-experience-2-0-your-launchpad-for-greater/) |
| Exceptions become **tasks** you can assign and resolve in place | project44 Movement | [project44 blog](https://www.project44.com/blog/in-platform-collaboration-the-key-to-efficient-exception-management/) |
| One consistent interface across modules instead of tool-switching; fitting the workflow beats a long feature list | E2open, Thomson Reuters ONESOURCE, Descartes, AEB (buyer guides) | [Guideflow GTM roundup](https://www.guideflow.com/blog/global-trade-management-software) |

## What changed in this prototype

1. **Dashboard leads with what needs attention.** It has summary tiles (open exceptions, decisions waiting,
   nearest deadline) and one card per shipment with a plain-language status, departure countdown and next
   deadline.
2. **Run page header.** It shows a plain-language status ("Hold: shipment cannot go as planned"), the order
   facts, and days to departure.
3. **Suggested-path timeline.** This is a vertical timeline of the lowest-delay workable option (pack →
   certificate → departure), with past, today and upcoming steps marked. It is labelled as a starting point;
   a person decides.
4. **Option cards built for comparison.** Four big numbers (departure, delay, extra cost, act-by) sit on each
   card, with the details folded away. **Choose this option** fills in the decision form.
5. **Sticky action rail.** Decision, what-if input and monitoring stay on the right while you read, like an
   inbox.
6. **History folded away.** The agent trace and audit log are collapsed and include a quick text filter.
7. **Accessibility.** Status is shown by icon *and* text, not colour alone. The design has visible focus
   rings, labelled inputs, and enough colour contrast for body text.

## Version 3 polish

- **Route health strip.** Five stages (production, packaging and label, export certificate, port and sailing,
  destination market) are coloured by the findings that hit them, so it is clear *where* the shipment breaks.
  The dashboard shows the same five stages as bars.
- **KPI strip and deadline meter.** The shipment header shows departure, act-by date, findings and workable
  options. Dashboard cards show where the act-by date falls between today and departure.
- **Milestone stepper.** The suggested path runs horizontally on wide screens and vertically on phones.
- **Cards / Compare toggle** for recovery options, plus a search box and Needs action / On track filters on
  the dashboard.
- **SVG icon set** (inline, no external requests) instead of text glyphs.
- **Light and dark themes.** The theme follows the system setting, with a toggle that is remembered.
- **Confirmation toasts** after each action: run, decision, re-check, edit, email or reset.
- **Craft details.** Layered shadows, `text-wrap: balance` on headings, tabular numerals, explicit
  transitions (never `transition: all`), a subtle press scale on buttons, a one-shot staggered entrance that
  is disabled under `prefers-reduced-motion`, and 40px minimum hit areas.
