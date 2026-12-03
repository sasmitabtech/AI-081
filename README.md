# PS-079 — Postpaid CDR Rating and Billing Engine

Team AI-081's capstone project: a command-file-driven postpaid rating and billing engine written in Python 3.10+. The engine is designed to rate CDRs, track plan allowances, and produce itemised invoices without a user interface.

> **Current status:** Milestone 1 is implemented. The working path accepts one plan, one subscriber, and local/STD voice CDRs in a provisional JSON file, then prints a rating log and invoice. The included fixture is synthetic; it is not an official assignment sample.

## What works now

- Parse and validate a JSON command file.
- Calculate a monthly cycle for start day 1, 11, or 21.
- Rate local and STD voice CDRs in timestamp order against a cycle voice allowance.
- Calculate a prorated plan rental, aggregate GST, round the final invoice to rupees, and print the rounding line.
- Call the rating, cycle, and invoicing logic directly from Python tests without invoking the CLI.

Milestone 1 deliberately does **not** implement data, SMS, ISD/premium calls, plan changes, family pooling, FUP, boosters, bill-shock caps, credit limits, payments, late fees, or replay/adjustments. See [docs/architecture.md](docs/architecture.md) for the planned component boundaries and milestone sequence. Provisional domain interpretations are listed in [docs/decision-log.md](docs/decision-log.md).

## Team AI-081

| Member | Student ID | Proposed role |
|---|---:|---|
| Sasmita S | 2462144 | Rating and cycle lead |
| Shrijith K | 2462150 | Integration, test, and validation lead |

These are **proposed task owners** and should be confirmed by the team before parallel implementation. The repository does not yet record individual contributions to Milestones 0–1, so completed work is reported at project level rather than attributed to a specific member.

### Roles and task ownership

| Member / role | Main responsibilities | Concrete task list |
|---|---|---|
| **Sasmita S — Rating and cycle lead** | Usage rating and cycle/plan rules. | Own `cycles.py` and `rating.py`; implement cycle boundaries and actual-day prorating; add plan-change timing; rate voice, data, and SMS; implement allowances, FUP, boosters, bill-shock caps, and credit-limit decisions; add unit tests for rating/cycle rules. |
| **Shrijith K — Integration, test, and validation lead** | Cross-module correctness and final sample verification. | Coordinate the shared `models.py` contract and integration test suite; build synthetic fixtures clearly labelled as synthetic; test family-pool/cap/credit interactions, replay idempotency, and issued-invoice adjustments; compare outputs with official samples once provided; maintain a regression checklist and demo checklist. |
| **CLI and billing owner — pending** | Command-file workflow, output, and account billing. | Assign an owner for `parsing.py`, `cli.py`, `__main__.py`, `formatting.py`, and `billing.py`; implement invoice discounts, GST, rounding, payments, late fees, and adjustment lines; add CLI/invoice tests. |
| **Whole team — integration** | Shared contracts and end-to-end decisions. | Agree on model fields, units, statuses, rule IDs, event ordering, and provisional decisions before modules are integrated; review changes together; jointly validate the cycle-straddling CDR, third-line family discount, booster credit-bar, and late-family-CDR scenarios. |

### Project work completed so far

The current repository contains the Milestone 0 design and decision log, the Milestone 1 Python package, a synthetic command-file fixture, and four passing Milestone 1 tests. This work has not been attributed to individual teammates in the repository. The responsibilities above describe proposed and pending ownership for future work, not a claim that an individual has already completed those tasks.

## Requirements

- Python 3.10 or later
- No third-party packages

## Run the synthetic example

From the repository root in PowerShell:

```powershell
$env:PYTHONPATH = "src"
python -m postpaid_billing tests\fixtures\milestone_1_synthetic.json
```

The program prints one row per rated call followed by the itemised invoice. The sample is synthetic and is intended only to demonstrate the current path.

## Run tests

```powershell
$env:PYTHONPATH = "src"
python -m unittest discover -s tests -v
```

Tests assert exact allowance use, charges, GST, final rounding, and CLI output for the synthetic scenario.

## Milestone 1 command-file format

The input is UTF-8 JSON. For this milestone it must contain exactly one plan and one subscriber. Timestamps must be ISO-8601 and include a UTC offset. Amounts should be quoted decimal strings to avoid binary floating-point representation.

```json
{
  "billing_date": "2026-03-31",
  "billing_timezone_offset_minutes": 330,
  "plans": [
    {
      "plan_id": "SYNTH-399",
      "name": "Synthetic Local 399",
      "monthly_rental": "399.00",
      "voice_allowance_minutes": 100,
      "local_rate_per_minute": "0.50",
      "std_rate_per_minute": "0.50"
    }
  ],
  "subscribers": [
    {
      "subscriber_id": "SYNTH-001",
      "plan_id": "SYNTH-399",
      "cycle_start_day": 1,
      "activated_on": "2026-01-01"
    }
  ],
  "cdrs": [
    {
      "cdr_id": "CALL-001",
      "subscriber_id": "SYNTH-001",
      "timestamp": "2026-03-01T09:00:00+05:30",
      "type": "VOICE",
      "destination_type": "LOCAL",
      "duration_seconds": 120
    }
  ]
}
```

`destination_type` currently accepts `LOCAL` or `STD`. Each CDR needs a unique `cdr_id` and a matching `subscriber_id`. The full working example is [milestone_1_synthetic.json](tests/fixtures/milestone_1_synthetic.json).

## Architecture

The CLI is an orchestration layer only. Parsing validates external data, domain modules calculate results, and formatting renders them. Core modules must remain callable from tests without running the CLI.

### Component responsibilities

| Layer / module | Responsibility | Main input → output | Status |
|---|---|---|---|
| `__main__.py`, `cli.py` | Command entry point and workflow orchestration; report invalid input clearly. | Command-file path → exit code and rendered output | Implemented |
| `parsing.py` | Parse provisional JSON, validate references and fields, normalize timestamps and units. | JSON → typed domain inputs | Implemented for one plan, one subscriber, voice CDRs |
| `models.py` | Shared dataclasses and enums; define IDs, units, statuses, and result contracts. | Domain values → typed objects | Implemented for current path; extend as rules are added |
| `cycles.py` | Calculate cycle boundaries and rental proration; later plan-change effective intervals. | Subscriber and date → `BillingCycle` | Basic cycle calculation and rental proration implemented |
| `families.py` | Propose shared voice/data pool allocation and add-on reserves without mutating state. | Family and usage state → proposed allocation | Planned |
| `rating.py` | Rate CDRs; apply allowances, tariffs, FUP, bill-shock caps, and credit checks; return `RatedEvent` results. | CDR + cycle + state → rated result(s) and proposed state delta | Local/STD voice allowance rating implemented |
| `ledger.py` | Order/deduplicate events, replay affected cycles/families, and reconcile late-event adjustments. | Event history + snapshot → deterministic replay result | Planned |
| `billing.py` | Build itemised invoices; apply discounts, GST, rounding, payments, late fees, and adjustments. | Committed cycle results + account snapshot → immutable invoice | Basic rental, voice usage, GST, and rounding implemented |
| `formatting.py` | Render rating logs, RERATE notices, and invoices without changing business state. | Rated events and invoice → text | Basic rating log and invoice implemented |
| `tests/` | Unit and integration verification with exact amounts and explicitly labelled fixtures. | Models and fixtures → pass/fail | Four Milestone 1 tests implemented |

### Processing sequence

| Step | Component | Action | State effect |
|---:|---|---|---|
| 1 | `parsing.py` | Validate input, resolve IDs, normalize timestamps and units. | No billing state changes. |
| 2 | `cycles.py` | Determine cycle, effective plan and active intervals. | Produces calculation context only. |
| 3 | `ledger.py` | Deduplicate and order events; include every affected family line for shared pools. | Selects replay order; does not add charges. |
| 4 | `families.py` | Propose own-reserve/shared-pool allowance allocation. | Proposal only; no committed allowance consumption. |
| 5 | `rating.py` | Calculate uncovered usage charge; apply relevant bill-shock caps, then evaluate the credit bar. | Returns status and proposed state delta. |
| 6 | Coordinator | Commit result atomically for `ACCEPTED` or `CAPPED`; commit no proposed usage/charge/cap changes for `REJECTED`. | Updates usage, allowance, charge and cap ledgers only for successful results. |
| 7 | `billing.py` | Apply rental, usage, discounts, GST, invoice rounding, dues and late fees. | Creates an immutable invoice. |
| 8 | `formatting.py` | Print rating log and itemised invoice. | Presentation only. |

**Policy order:** family allowance allocation determines what portion is chargeable; bill-shock caps limit that proposed charge; the credit-limit check uses the post-cap proposed amount. A credit-barred allowance-covered event may continue. Mixed chargeable events while barred and threshold-crossing details are provisional; see the [decision log](docs/decision-log.md).

### Rating outcome and commit contract

| Status | Charge | Usage / allowance | Cap and account state |
|---|---|---|---|
| `ACCEPTED` | Commit computed amount, including zero-charge covered events. | Commit accepted usage and proposed allocation. | Commit applicable cap usage and credit-bar change. |
| `CAPPED` | Commit only the amount up to the remaining applicable cap. | Commit usage/allocation for the connected event. | Commit cap usage and any resulting outgoing-ISD bar. |
| `REJECTED` | No charge. | Do not consume allowance or usage. | Do not commit proposed cap/allocation changes; keep existing bars. |

### Milestone architecture and delivery plan

| Milestone | Main modules / scope | Acceptance evidence | Progress |
|---|---|---|---|
| 0 — design and contracts | Shared models, rule mapping, event flow, decision log, ownership split. | Design and decision documents reviewed by the team. | Complete |
| 1 — first working path | JSON CLI, one plan/subscriber, local/STD voice rating, monthly invoice. | Exact synthetic rating/invoice tests and runnable CLI. | Complete |
| 2 — cycles and core usage | Voice destinations, SMS, data, roaming, boosters, plan changes and FUP. | Focused rule tests and first-day upgrade / cycle-boundary cases. | Planned |
| 3 — family and bars | Family pools/reserves, discounts, bill-shock caps and credit limits. | Reserve exhaustion, mid-call cap, primary-line and booster-credit integration tests. | Planned |
| 4 — account history and replay | Payments, outstanding dues, late fees, RERATE, idempotency and next-invoice adjustments. | Due-date payment, partial payment, late family CDR and replay idempotency tests. | Planned |
| 5 — official-output validation | Supplied plans, subscribers, families, CDRs and expected invoices. | Exact comparison against visible official outputs; synthetic fixtures kept separate. | Pending sample files |
| 6 — submission | README, design PDF, full tests, decision log and demo checklist/video link. | Final submission contents reviewed and demo link added after recording. | Planned |

The architecture plan, detailed contracts, and business-rule traceability matrix are in [docs/architecture.md](docs/architecture.md) and [docs/design.md](docs/design.md).

## Design principles

- Use `Decimal` for money and integer units for usage; never use binary floats for monetary calculations.
- Keep cycle calculation, rating, and invoice generation callable without the CLI.
- Validate inputs at the boundary, return explicit errors, and keep provisional input syntax out of domain models.
- Keep issued invoices immutable; represent later corrections as adjustments.
- Make replay deterministic and idempotent, including family members affected by shared pools.
- Keep unresolved interpretations in the decision log and verify them against official samples when supplied.

## Project documents

- [Architecture plan](docs/architecture.md)
- [Design and business-rule traceability](docs/design.md)
- [Provisional decision log](docs/decision-log.md)
#   A I - 0 8 1  
 