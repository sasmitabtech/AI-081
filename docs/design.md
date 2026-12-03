# PS-079 design and integration contracts

**Team:** AI-081  
**Milestone:** 0 — design and integration contracts  
**Language:** Python 3.10+  
**Status:** Python selected. Milestone 1 is implemented as a synthetic local-voice path; interpretations marked provisional are collected in [decision-log.md](decision-log.md).

## 1. Proposed package layout

The workspace was empty when this design was prepared. The first implementation follows this small package layout and keeps input/output separate from callable business logic:

```text
src/postpaid_billing/
    __init__.py
    models.py          # Shared dataclasses, enums, Decimal/unit conventions
    cycles.py          # Cycle boundaries, prorating, plan-change timing
    rating.py          # CDR rating, allowances, FUP, caps, credit checks
    families.py        # Family membership and pooled-allowance allocation
    ledger.py          # Ordered event history, replay and idempotency
    billing.py         # Invoices, discounts, GST, payments, late fees
    parsing.py         # Provisional command-file parsing and validation
    formatting.py      # Rating log and invoice text output
    cli.py             # Command-file entry point and orchestration
    __main__.py
tests/
    fixtures/
    test_milestone_1.py
docs/
    design.md
    decision-log.md
```

`rating.py`, `billing.py`, and `cycles.py` must be callable without `cli.py`. Parse external records into validated models before calling domain logic; format returned models only at the CLI boundary. Keep provisional file syntax in `parsing.py`, not in domain models.

The current command-file format is JSON and intentionally limited to exactly one plan, one subscriber, and voice CDRs with `LOCAL` or `STD` destinations. The synthetic example is `tests/fixtures/milestone_1_synthetic.json`. Run it from the workspace root with `$env:PYTHONPATH='src'; python -m postpaid_billing tests\fixtures\milestone_1_synthetic.json` in PowerShell. Run tests with `$env:PYTHONPATH='src'; python -m unittest discover -s tests -v`. This provisional format and the milestone-specific limits will expand in later milestones.

## 2. Event flow and state ownership

1. The CLI reads a command file. `parsing.py` validates syntax and identifiers and creates plan, subscriber, family, payment, plan-change, booster, and CDR inputs.
2. The coordinator builds the relevant billing-cycle context. `cycles.py` resolves cycle boundaries and effective plan/activation intervals.
3. `ledger.py` deduplicates by immutable event ID and establishes one deterministic order across events. Family-affecting events are ordered together, not independently per line.
4. `rating.py` asks `families.py` for a **proposed** allowance allocation, computes the event's usage charge, then applies the bill-shock and credit-limit gates. It returns a `RatedEvent` and a proposed state delta.
5. The coordinator commits the delta only for `ACCEPTED` or `CAPPED` events. A `REJECTED` event is retained in the decision log for explainability/idempotency but changes no usage, allowance, cap, or charge ledger.
6. `billing.py` totals committed cycle charges, applies eligible discounts after bill-shock adjustments, calculates GST and invoice rounding, and creates an invoice. Payments and late fees update the account ledger, not the historical invoice.
7. `formatting.py` renders the rating log and itemised invoice. A late event causes deterministic replay of the affected cycle (and the family members whose shared pool was affected); already-issued invoices remain immutable and signed differences flow to a later invoice as adjustments.

### Rating gate order

For each ordered event, calculate the possible allowance/family allocation and charge without committing it. Apply the relevant per-line bill-shock cap to the proposed charge (ISD/premium caps are separate from ordinary out-of-bundle caps), then evaluate the credit bar against the capped proposed amount. If the event is accepted, commit its usage, allowance allocation, and cap counters together. If the credit bar rejects it, commit none of those proposed changes. Events covered entirely by allowance may still be accepted while a credit bar is active. The exact handling of a threshold-crossing event and of mixed covered/chargeable events is provisional; see the decision log.

### Event state changes

| Result | Persist decision/result? | Charge ledger | Usage and allowance | Cap counters / bars |
|---|---|---|---|---|
| `ACCEPTED` | Yes | Commit computed charge (possibly zero) | Commit accepted usage and allocation | Commit applicable cap usage; update credit-bar state |
| `CAPPED` | Yes | Commit only the amount up to the cap | Commit the accepted event's usage/allocation | Commit cap usage and any resulting ISD bar |
| `REJECTED` | Yes, as a zero-charge decision | No charge | No usage or allowance consumption | No proposed cap/allocation mutation; existing bars remain |

These are atomic event outcomes: no half-committed allowance or cap mutation. A capped event is a successfully rated event with a limited charge; a rejected event is not a successful outgoing event. For event identity and replay, see BR-15 and the decision log.

## 3. Shared model/API contract

`models.py` is the integration boundary. Both owners agree on field names, units, money precision, and status values before implementing their modules. Use `@dataclass` models, `Enum` for fixed values, immutable input/configuration models where practical, `Decimal` for money, and integer base units for usage. Do not put parsing or display strings in domain models.

### Common conventions

- Money fields are `Decimal` values in rupees. Construct them from strings or integer paise, never from binary floats.
- Money is rounded to paise with `ROUND_HALF_UP` at the explicitly specified rating/proration boundaries. The invoice's final payable amount is rounded to the nearest rupee; its separate rounding line preserves the difference.
- Canonical usage units: voice seconds, data bytes, SMS count. The provisional conversions are decimal SI: 1 KB = 1,000 bytes; 1 MB = 1,000,000 bytes; 1 GB = 1,000,000,000 bytes. See the decision log.
- Event timestamps are timezone-aware datetimes normalized to one configured billing timezone before cycle assignment and ordering. The timezone and equal-time tie-break are provisional.
- Identifiers (`plan_id`, `subscriber_id`, `family_id`, `cdr_id`, `event_id`, `invoice_id`) are stable strings. A repeated `event_id` must be idempotent.

### Models

| Model | Required contract |
|---|---|
| `RateCard` | `local_per_minute: Decimal`, `std_per_minute: Decimal`, `isd_per_minute_by_country: Mapping[str, Decimal]`, `premium_per_minute: Decimal`, `roaming_data_per_mb: Decimal`, and configurable `sms_domestic`/`sms_international` rates; all rates in rupees. Default brief rates are local/STD 0.50, USA 6, UK 9, UAE 12, premium 5, roaming data 0.25. SMS prices are not supplied in the brief and must not be invented. |
| `Plan` | `plan_id`, `name`, `rental: Decimal`, `voice_allowance_seconds: int`, `data_allowance_bytes: int`, `sms_allowance_count: int`, `fup_speed_kbps: int`, `rate_card: RateCard`, and optional configured higher-plan/FUP target. GB and minutes in source files convert at the input boundary. |
| `Subscriber` | `subscriber_id`, `plan_id`, `cycle_start_day` (1, 11, or 21), `activated_on`, optional `deactivated_on`, optional `family_id`, `autopay: bool`, and optional `credit_limit: Decimal` (otherwise derive it from rental). Mutable balances and bars belong to ledger/account state, not the subscriber's static registration. |
| `Family` | `family_id`, `primary_subscriber_id`, `addon_subscriber_ids` (0–4). Membership validity intervals may be added when registration inputs establish their exact effective-date format. Pool sizes and remaining amounts are derived per cycle, not stored as a second source of truth. |
| `CDR` | `cdr_id`, `subscriber_id`, `started_at`, `kind` (`VOICE`, `DATA`, `SMS`), plus kind-specific input: voice `duration_seconds` and `destination_type`/destination, data `data_bytes` and `roaming`, SMS `destination_type` (domestic/international). Voice end is derived from start plus duration. Invalid or missing kind-specific fields fail parsing. |
| `BillingCycle` | `cycle_id`, `subscriber_id` (or family scope for a family replay), inclusive `start_date`, inclusive `end_date`, and cycle plan/activation intervals needed to prorate rent and allowances. |
| `AllowanceUse` | `voice_seconds: int`, `data_bytes: int`, `sms_count: int`, plus optional family-pool attribution (`own_reserve`, `shared_pool`) in the same canonical units. Values are nonnegative and describe consumed allowance, not raw usage. |
| `RatedEvent` | One result per CDR-cycle segment: `cdr_id`, `segment_index`, `subscriber_id`, `cycle_id`, `occurred_at`, `charge: Decimal`, `allowance_consumed: AllowanceUse`, `rule_id: str`, `status: RatingStatus`, `raw_usage` in canonical units, and optional short reason. A non-straddling CDR has one result; a cycle-straddling voice CDR has one result per cycle segment, linked by `cdr_id`. The CLI may aggregate segments for a per-CDR display. |
| `RatingStatus` | `ACCEPTED`, `CAPPED`, or `REJECTED`. Zero-charge allowance-covered events are `ACCEPTED`; a cap-truncated charge is `CAPPED`; a barred/unconnected event is `REJECTED`. |
| `InvoiceLine` | `line_id`, `description`, `amount: Decimal`, `taxable: bool`, optional `rule_id` and source-event references. Signed amounts are allowed for later adjustments. |
| `Invoice` | `invoice_id`, `subscriber_id`, `cycle_id`, `invoice_date`, `due_date`, `lines`, `taxable_subtotal: Decimal`, `gst: Decimal`, `rounding_adjustment: Decimal`, `previous_due: Decimal`, `late_fee: Decimal`, and final `amount_due: Decimal`. Keep issued invoice values immutable. |

### Callable interfaces

The signatures below describe the contract, not implementation details:

```python
def calculate_cycle(subscriber: Subscriber, on_date: date) -> BillingCycle: ...

def rate_cdr(
    cdr: CDR,
    cycle: BillingCycle,
    state: RatingState,
) -> tuple[list[RatedEvent], RatingStateDelta]: ...

def generate_invoice(
    subscriber: Subscriber,
    cycle: BillingCycle,
    rated_events: Sequence[RatedEvent],
    account: AccountSnapshot,
) -> Invoice: ...
```

`RatingStateDelta` is proposed until the coordinator accepts it; rejected results must not mutate shared state. Exact supporting state types can be introduced with implementation, while preserving these observable contracts. `rate_cdr` receives the state at the CDR's ordered position, including family usage, caps, payments/credit bar, and plan interval. It returns rule IDs stable enough for tests and output (for example `VOICE_LOCAL_ALLOWANCE`, `VOICE_LOCAL_OOB`, `ISD_CAP`, `CREDIT_LIMIT_BAR`).

## 4. Business rules and traceability

Each row names the proposed owning module and at least one planned test. Test names are identifiers for the implementation milestones; no tests are implemented in Milestone 0.

| ID | Business rule | Owning module(s) | Planned test(s) |
|---|---|---|---|
| BR-01 | Register plans, subscribers, and family membership with validated identifiers, supported cycle start days, plan allowances/rates, one primary and at most four add-on lines. | `parsing.py`, `models.py` | `test_rejects_invalid_cycle_day_and_family_size` |
| BR-02 | A cycle begins on the configured day (1, 11, or 21) and ends the day before the next monthly start; calculate actual cycle length. | `cycles.py` | `test_cycle_boundaries_for_all_start_days_and_february` |
| BR-03 | Rental is in advance; activation, deactivation, and plan intervals prorate by actual active days / actual cycle days, rounded to paise. | `cycles.py` | `test_proration_uses_actual_cycle_days_and_rounds_half_up` |
| BR-04 | Upgrade applies immediately with remaining-cycle higher-plan allowance and prorated rental; downgrade applies at next cycle start. | `cycles.py` | `test_upgrade_on_cycle_first_day_is_full_rental`; `test_downgrade_waits_for_next_cycle` |
| BR-05 | Rate voice by destination and pulse (local/STD 1 second; ISD 60 seconds, round up); deduct applicable allowance first; premium is never allowance-covered; local/STD OOB is Rs 0.50/min and ISD uses country rate card. | `rating.py` | `test_voice_pulses_allowance_and_premium_exclusion`; `test_cycle_straddling_voice_is_split_by_cycle` |
| BR-06 | Round each data session up to the next 10 KB; after plan allowance, throttle to 64 kbps at Rs 0 for the cycle unless a valid same-cycle 10 GB/Rs 199 booster is active. | `rating.py` | `test_data_session_rounds_up_and_throttles_after_allowance`; `test_booster_restores_data_and_is_cycle_scoped` |
| BR-07 | Home-plan data is covered by data allowance; roaming outside the home circle is free to 1 GB per day and then Rs 0.25/MB. | `rating.py` | `test_roaming_daily_free_bucket_and_excess_charge` |
| BR-08 | Track a subscriber tagged FUP for three consecutive cycles and flag its configured mandatory higher-plan transition at the next cycle start; print the state change/flag. | `rating.py`, `cycles.py` | `test_fup_three_cycles_flags_next_cycle_transition` |
| BR-09 | Family pool is primary allowance plus 10 GB per add-on; add-ons use their own reserved share before shared data; voice minutes are pooled without reservation; primary is never rejected for pool exhaustion. | `families.py`, `rating.py` | `test_addon_reserve_then_shared_pool_exhaustion`; `test_primary_not_rejected_when_pool_empty` |
| BR-10 | Ordinary out-of-bundle usage is capped per line at 2x plan rental; ISD/premium has a separate Rs 5,000 per-line-per-cycle cap; reaching the ISD cap bars later outgoing ISD. | `rating.py` | `test_isd_call_is_partially_capped_mid_call`; `test_isd_after_cap_is_rejected` |
| BR-11 | Credit limit is max(3x rental, Rs 3,000) unless configured otherwise; while barred, outgoing chargeable events are rejected but allowance-covered events continue; payments cause the bar to be reevaluated. | `rating.py`, `billing.py` | `test_booster_crossing_credit_limit_is_committed_then_bars`; `test_allowance_event_continues_during_credit_bar` |
| BR-12 | Apply 10% family rental discount only when at least three lines are active for the whole cycle; apply Rs 50 autopay discount; both follow shock-cap adjustments and precede GST. | `billing.py` | `test_family_discount_requires_three_full_cycle_lines`; `test_autopay_and_family_discount_precede_gst` |
| BR-13 | GST is 18% of the invoice taxable total (not separately rounded per line); round final invoice to nearest rupee and show the difference as a separate rounding line. | `billing.py` | `test_invoice_gst_is_aggregated_and_rounding_is_explicit` |
| BR-14 | Due date is 15 days after invoice date; payment at or before due date prevents late fee; after due date apply once per cycle max(2% of overdue, Rs 100); partial payment reduces overdue base. | `billing.py` | `test_payment_at_due_date_2359_has_no_late_fee`; `test_partial_payment_reduces_late_fee_base` |
| BR-15 | Rate events in deterministic timestamp order; a late event triggers RERATE from its position; replay is idempotent and accounts for all family lines affected by a shared-pool change. | `ledger.py`, `rating.py`, `families.py` | `test_late_cdr_rerates_family_cycle_without_duplicate_charges` |
| BR-16 | A late CDR for an issued cycle does not mutate its invoice; calculate signed differences and place the adjustment on the next invoice. | `ledger.py`, `billing.py` | `test_late_cdr_after_invoice_creates_next_cycle_adjustment` |
| BR-17 | Rate domestic and international SMS against the SMS allowance first, then the configured matching rate-card price; reject incomplete rate configuration rather than inventing a tariff. | `rating.py`, `parsing.py` | `test_sms_allowance_and_configured_oob_rate`; `test_missing_sms_rate_is_reported` |

### Required edge-case checklist

| Specified edge case | Rule(s) | Owning module(s) | Planned exact-result test |
|---|---|---|---|
| Voice starts at 23:59:50 on the last cycle day and ends in the next cycle. | BR-02, BR-05, BR-15 | `cycles.py`, `rating.py`, `ledger.py` | `test_cycle_straddling_voice_is_split_by_cycle` |
| ISD call reaches Rs 5,000 cap mid-call; charge only to cap and mark `CAPPED`. | BR-10 | `rating.py` | `test_isd_call_is_partially_capped_mid_call` |
| Add-on consumes exactly its 20% reserve, then exhausts the remaining pool in the same session. | BR-09 | `families.py`, `rating.py` | `test_addon_reserve_then_shared_pool_exhaustion` |
| Upgrade on first cycle day gives full-cycle prorated rental. | BR-03, BR-04 | `cycles.py` | `test_upgrade_on_cycle_first_day_is_full_rental` |
| Payment recorded on due date at 23:59 results in no late fee. | BR-14 | `billing.py` | `test_payment_at_due_date_2359_has_no_late_fee` |
| Late CDR after invoice creates RERATE and adjustment on next invoice. | BR-15, BR-16 | `ledger.py`, `billing.py` | `test_late_cdr_after_invoice_creates_next_cycle_adjustment` |
| Third family line activates on cycle day 2; family discount eligibility is decided for that cycle. | BR-12 | `billing.py` | `test_family_discount_requires_three_full_cycle_lines` |
| Data booster triggers credit-limit bar. | BR-06, BR-11 | `rating.py`, `billing.py` | `test_booster_crossing_credit_limit_is_committed_then_bars` |

## 5. Ownership and integration

### Starting split (two-person start)

| Owner | Owns | Initial files |
|---|---|---|
| Person A | Cycle calculation, plan changes, usage rating, family-pool allocation, FUP, bill-shock caps, and credit-limit decisions. | `models.py` (shared contract), `cycles.py`, `rating.py`, `families.py`, and rating/cycle/family unit tests. |
| Person B | Command-file CLI and formatting, invoice generation, discounts/GST, payments, balances, late fees, and invoice adjustments. | `models.py` (shared contract), `parsing.py`, `formatting.py`, `cli.py`, `__main__.py`, `billing.py`, and invoice/CLI unit tests. |
| Both | Agree on `models.py`, status/rule identifiers, timestamp ordering, and the callable interfaces before parallel implementation; integrate and review cross-module scenarios together. | `models.py`, `ledger.py`, integration tests and fixtures. Decide whether `ledger.py` starts with A or B during implementation planning. |
| Third member | **Ownership pending** until the team agrees. Do not assign files or assume availability in this initial split. | Pending team discussion. |

### Shared integration scenarios (both owners)

1. Cycle-straddling call: A supplies segment charges/allowances and cycle IDs; B verifies both segments land in the correct cycle invoice.
2. Booster/credit bar: A supplies the accepted booster and subsequent rating decisions; B verifies charge visibility, payment handling, and invoice balance.
3. Family late CDR: A replays pool allocations for every affected member; B checks immutable issued invoices and correct signed next-invoice adjustments.
4. Cycle-two invoice: A supplies final cycle rating state; B applies discounts, GST, due date, and rounding; both compare the exact expected amount.
5. Third line active on day 2: A supplies active intervals; B checks the full-cycle discount predicate.

## 6. Provisional items requiring team review

The contract depends on details not fixed by the brief: family reserve basis and ordering, SI versus binary data units, per-event rounding, cycle-straddling allocation, equal timestamps, credit-limit crossing semantics, late-invoice adjustment tax treatment, and family-discount active-day eligibility. Proposed choices and worked examples are in [decision-log.md](decision-log.md). Confirm or replace them when official samples or instructor clarifications arrive; keep them centralized rather than embedding them in scattered rating conditionals.
