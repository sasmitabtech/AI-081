# PS-079 architecture plan

**Team:** AI-081  
**Language:** Python 3.10+  
**Delivery model:** Command-file CLI; no UI  
**Plan status:** Milestone 1 is implemented. Later components and behaviors below are planned, not complete.

This plan turns the interfaces and business rules in [design.md](design.md) into a buildable component layout and integration sequence. Where the brief leaves exact behavior open, the provisional decisions in [decision-log.md](decision-log.md) are the implementation baseline until official samples or instructor guidance arrive.

## 1. Architecture goals

1. Keep input parsing, business decisions, and output formatting separate.
2. Make rating, cycle calculation, and invoicing callable directly by tests.
3. Use explicit shared models, stable rule IDs, `Decimal` money, and integer usage units.
4. Make event ordering and state changes deterministic and auditable.
5. Replay corrections without duplicating usage, charges, or invoice adjustments.
6. Deliver one thin working path first, then add business-rule groups in independently testable stages.

## 2. Component map

```text
                        +-----------------------+
                        | command-file JSON     |
                        +-----------+-----------+
                                    |
                                    v
                        +-----------------------+
                        | parsing.py            |
                        | syntax + validation   |
                        +-----------+-----------+
                                    |
                                    v
                        +-----------------------+
                        | models.py             |
                        | shared data contracts |
                        +-----------+-----------+
                                    |
                                    v
               +--------------------+--------------------+
               |                    |                    |
               v                    v                    v
       +---------------+    +---------------+    +---------------+
       | cycles.py     |    | ledger.py     |    | families.py   |
       | boundaries,   |    | order, replay,|    | shared usage  |
       | prorating     |    | idempotency   |    | allocation    |
       +-------+-------+    +-------+-------+    +-------+-------+
               |                    |                    |
               +--------------------+--------------------+
                                    |
                                    v
                        +-----------------------+
                        | rating.py             |
                        | allowance, tariffs,   |
                        | FUP, caps, credit bar |
                        +-----------+-----------+
                                    |
                                    v
                        +-----------------------+
                        | billing.py            |
                        | invoice, discounts,   |
                        | GST, payments, fees   |
                        +-----------+-----------+
                                    |
                                    v
                        +-----------------------+
                        | formatting.py         |
                        | rating log + invoice  |
                        +-----------+-----------+
                                    |
                                    v
                              terminal output

cli.py coordinates the components; __main__.py exposes the command.
```

## 3. Responsibilities and boundaries

| Component | Responsibility | Must not own |
|---|---|---|
| `models.py` | Shared dataclasses/enums for plans, rate cards, subscribers, families, CDRs, cycles, usage allocation, rated events, account state, payments, and invoices. Define units, statuses, and stable IDs. | JSON field parsing, printing, mutable global balances. |
| `parsing.py` | Read command files; validate fields, identifiers, timestamps, and references; convert external values to canonical model units. | Rating decisions, invoice totals, output formatting. |
| `cycles.py` | Compute cycle boundaries, inclusive active days, rental/allowance proration, plan-change effective intervals, and cycle segmentation. | Reading command files or maintaining cross-cycle event history. |
| `families.py` | Compute family pool size and proposed per-event allocation, including add-on reserves and shared balances; identify affected lines for replay. | Applying charges or committing a rating decision. |
| `rating.py` | Rate one CDR/segment against plan/rate card and supplied state; calculate allowance coverage, usage charges, FUP, bill-shock caps, credit-bar decisions; return result and proposed state delta. | Direct CLI I/O, hidden mutations to shared state. |
| `ledger.py` | Store/retrieve accepted input events and decisions; order events; deduplicate IDs; replay affected line/family/cycle; reconcile pending adjustments against immutable invoices. | Parsing external syntax or reimplementing tariff rules. |
| `billing.py` | Build itemised invoice from committed cycle state; apply eligible discounts, aggregate GST, rounding, prior dues, payments, and late fees; create adjustment lines on later invoices. | Rating raw CDRs or mutating an already-issued invoice. |
| `formatting.py` | Render stable rating logs, RERATE notices, and invoices as text. | Calculating charges or editing account state. |
| `cli.py` / `__main__.py` | Coordinate parse → calculate → replay/rate → invoice → format; report input/domain failures with nonzero exit status. | Owning domain policy. |
| `tests/` | Unit-test individual components and integration-test observable rating/invoice outcomes with synthetic and official fixtures. | Duplicating business rules in test helper logic. |

### Dependency direction

- `models.py` is the lowest-level shared contract.
- `cycles.py`, `families.py`, `rating.py`, `ledger.py`, and `billing.py` depend on models and return typed results.
- `parsing.py` constructs domain inputs; it does not call rating.
- `formatting.py` consumes domain results; it does not change them.
- `cli.py` composes the components and handles process-level concerns.
- Core modules must not import `cli.py`.

## 4. Data contracts and accounting boundary

The full contract is maintained in [design.md](design.md). Key rules for implementation:

- Monetary amounts are `Decimal` rupees, constructed from decimal strings or integer paise. Never accept floats as internal money.
- Usage is integer canonical units (voice seconds, data bytes, SMS count); any conversion from minutes/MB/GB happens during parsing or a named conversion helper.
- A `CDR` is immutable input. A `RatedEvent` is an immutable decision result with `charge`, `allowance_consumed`, `rule_id`, `status`, event/cycle identity, and raw usage.
- Rating returns results plus a **proposed** state delta. The coordinator commits the delta atomically only for `ACCEPTED` or `CAPPED`; `REJECTED` records the decision but consumes no allowance and adds no charge.
- `Invoice` and its lines are immutable once issued. Later replay creates signed adjustment lines on a later invoice, rather than editing the old invoice.
- Stable IDs and rule IDs make logs testable and prevent repeated processing from applying the same event twice.

## 5. End-to-end event flow

### Normal cycle processing

1. **Parse:** Read plans, subscribers, families, CDRs, plan changes, boosters, and payments. Validate references and normalize timestamps/units.
2. **Resolve cycle:** `cycles.py` determines the cycle and the active plan/activation intervals for each event date.
3. **Order:** `ledger.py` establishes deterministic order. Events for a family are considered together when they share an allowance pool. Same-time priority is provisional and recorded in D-06.
4. **Propose allocation:** `families.py` proposes reserve/shared-pool consumption without mutating committed balances.
5. **Rate and gate:** `rating.py` calculates covered usage and possible charge, applies caps, then checks the credit bar against the capped proposed charge. See the ordering below.
6. **Commit or reject:** Commit charge, usage, allowance, and cap counters atomically for `ACCEPTED` and `CAPPED`; commit none of the proposed domain-state delta for `REJECTED`.
7. **Invoice:** `billing.py` creates itemised rental and usage lines, then eligible discounts, aggregated GST, final whole-rupee rounding, and balance fields.
8. **Present:** `formatting.py` renders the rating log and invoice. The CLI reports validation/domain errors to stderr with a nonzero exit status.

### Family pools, bill-shock caps, and credit-limit checks

The proposed evaluation order is deliberately explicit:

```text
Determine cycle and raw usage
        ↓
Propose own/family allowance allocation (no mutation yet)
        ↓
Calculate charge on uncovered portion
        ↓
Apply applicable bill-shock cap(s) to proposed charge
        ↓
Check credit bar / threshold using the post-cap proposed amount
        ↓
Atomically commit accepted/capped deltas, or reject without consuming state
```

Family allocation is considered before pricing because it determines the uncovered usage. Caps are applied before credit evaluation so the credit check uses the amount that could actually be billed. A credit-barred event that is fully allowance-covered may proceed; provisional policy rejects a mixed covered/chargeable event atomically while barred. These interpretations are documented in D-05, D-07, and D-08 and must be revisited against supplied expected outputs.

| Event outcome | Charge ledger | Usage and allowance | Cap counters / bar |
|---|---|---|---|
| `ACCEPTED` | Commit computed charge (possibly zero). | Commit accepted usage and proposed allocation. | Commit applicable cap usage; update credit-bar state. |
| `CAPPED` | Commit charge up to the remaining applicable cap. | Commit usage/allocation for the connected event. | Commit cap usage and any resulting outgoing-ISD bar. |
| `REJECTED` | No charge. | No usage or allowance consumption. | No proposed cap/allocation mutation; existing account bars persist. |

### Late and out-of-order CDR flow

When an incoming CDR timestamp precedes the last rated event for its line:

1. Mark the operation `RERATE` in the output.
2. Insert the CDR by the deterministic ordering rule and replay from a clean cycle snapshot.
3. If a family pool is involved, replay the whole affected family-cycle and all affected lines, not just the arriving subscriber.
4. Replace/reconcile derived rating state by stable event identity; never append duplicate charge or usage deltas.
5. For an issued cycle, retain the invoice as-is. Compare replayed results with the issued invoice and create deterministic signed adjustments for the next invoice.
6. Re-running the same replay must produce the same results and must not duplicate the adjustment.

## 6. Planned package tree

```text
src/postpaid_billing/
    __init__.py
    __main__.py
    models.py
    parsing.py
    cycles.py
    families.py       # planned
    rating.py
    ledger.py          # planned
    billing.py
    formatting.py
    cli.py
tests/
    fixtures/
        milestone_1_synthetic.json
        official/       # add when supplied; never label synthetic data as official
    test_milestone_1.py
    unit/              # expand as rule groups are implemented
    integration/       # expand as workflows are implemented
docs/
    architecture.md
    design.md
    decision-log.md
```

Current code is intentionally smaller than the target. `families.py` and `ledger.py` are planned additions; the integration and unit test directories are planned organization, not yet present.

## 7. Build sequence and acceptance checks

| Stage | Scope | Completion check |
|---|---|---|
| Milestone 0 — design | Agree language, models, BR mapping, edge cases, decision log, and owner split. | Shared contracts documented before parallel implementation. |
| Milestone 1 — first working path | One plan/subscriber, local/STD voice CDRs, allowance, rating log, rental/GST invoice, JSON command file. | Synthetic end-to-end CLI and exact unit/integration assertions pass. **Implemented.** |
| Milestone 2 — cycles and core usage | All voice destinations and ISD rate card; SMS; data session rounding, throttling, boosters, roaming; activation and plan changes; FUP flags. | Focused tests for each rule and cycle/plan effective date, including first-day upgrade. |
| Milestone 3 — shared pools and bars | Family data/voice pools, add-on reserves, family discounts, OOB/ISD/premium caps, credit-limit bar. | Exact integration tests for reserve exhaustion, mid-call cap, primary-line behavior, booster threshold, and discount eligibility. |
| Milestone 4 — account ledger and replay | Payments, previous dues, late fees, chronological replay, idempotency, RERATE, immutable invoices, next-cycle adjustments. | Tests for due-date 23:59 payment, partial payment, late family CDR replay, and duplicate replay/adjustment prevention. |
| Milestone 5 — official-output validation | Load supplied plan/subscriber/family/CDR sets and compare visible expected outputs; keep synthetic fixtures distinctly labelled. | Exact result comparisons for available cycles; investigate mismatches at rule/rounding boundary. |
| Milestone 6 — delivery | README, design PDF, decision log, complete tests, demo checklist and recorded video link. | Submission package complete; demo link only added after recording. |

Do not silently expand a milestone: first preserve and test its working path, then add the next rule group. Compare official samples as soon as received; treat provisional decisions as hypotheses rather than facts.

## 8. Ownership and collaboration

The starting split is specified in [design.md](design.md):

- **Person A:** cycle calculations, plan changes, usage rating, family pools, FUP, caps, and credit-limit decisions.
- **Person B:** command-file CLI/parsing/formatting, invoices, discounts/GST, payments, late fees, and adjustments.
- **Both:** shared `models.py` contract, `ledger.py` placement, and cross-module integration scenarios.
- **Third member:** ownership pending explicit team agreement.

Map the Person A/B roles to named teammates before parallel coding; do not infer ownership. Both owners should jointly run the cycle-straddling, family-replay, booster/credit-bar, and third-line discount scenarios because those cross component boundaries.

## 9. Architecture risks to resolve

Track provisional behavior in the decision log and tests rather than scattering assumptions:

- Family reserve basis, reservation release, and pool consumption priority.
- Cycle-straddling voice pulse allocation.
- Decimal/SI versus binary data conversions and roaming allowance interaction.
- Equal timestamp ordering for payments, boosters, plan changes, and CDRs.
- Credit-limit unbilled balance definition and threshold-crossing event treatment.
- ISD/premium cap grouping and which events are barred after cap exhaustion.
- Family discount invoice ownership and eligibility for mid-cycle activation.
- Taxability of previous dues, late fees, and replay adjustments.
- SMS tariffs, which are missing from the assignment brief and must come from plan inputs or clarification.
