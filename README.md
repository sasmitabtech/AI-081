# PS-079 — Postpaid CDR Rating and Billing Engine

Team AI-081's command-file-driven telecom billing engine, implemented in Python 3.10+ with no third-party runtime dependencies.

## Status

The CLI now supports multiple plans and subscribers, voice/data/SMS CDRs, cycle billing, plan changes, family pools, boosters, roaming, FUP transitions, bill-shock and credit limits, invoices, discounts, payments, late fees, and late-CDR replay adjustments. The core behavior is covered by synthetic tests.

Business interpretations that the assignment does not fully specify are recorded in [the decision log](docs/decision-log.md). The official sample data and expected invoices have not yet been provided, so exact evaluation-output validation is pending. The design PDF and demo-video link are also submission follow-ups, not generated artifacts.

## Implemented behavior

- Billing cycles beginning on day 1, 11, or 21, actual-day proration, immediate upgrades, and next-cycle downgrades.
- Local/STD/ISD/premium voice pulses and rates; allowance use; cycle-boundary voice splitting.
- 10 KB-rounded data sessions, free FUP throttling, same-cycle data boosters, daily roaming buckets, and configured SMS tariffs.
- Timestamp-ordered family voice/data pools, add-on data reserves, FUP plan-transition flags, OOB and ISD/premium caps, and credit-limit bars.
- Per-line itemized invoices with family/autopay discounts, aggregated GST, rupee rounding, previous dues, payments, late fees, outstanding balances, and late-CDR adjustment lines.
- `RERATE` notices and deterministic cycle/family replay when an out-of-order or post-invoice CDR is received.

The family reserve, same-timestamp ordering, credit-threshold, and certain tax interpretations follow the documented provisional decisions. Verify these against the official sample outputs when available.

## Team

| Member | Student ID | Proposed area |
|---|---:|---|
| Sasmita S | 2462144 | Rating and cycle rules |
| Shrijith K | 2462150 | Integration, tests, and validation |

These are proposed responsibilities, not a record of individual contributions. The detailed proposed module split is in [the design document](docs/design.md) and should be confirmed by both members.

## Run

From the repository root in PowerShell:

```powershell
$env:PYTHONPATH = "src"
python -m postpaid_billing tests\fixtures\milestone_1_synthetic.json
```

The fixture is synthetic and demonstrates the original local-voice path; it is not official assignment data.

Run the test suite:

```powershell
$env:PYTHONPATH = "src"
python -m unittest discover -s tests -v
```

## Command file

Input is UTF-8 JSON. All timestamps must be ISO-8601 with a UTC offset. Use decimal strings for money. The root supports `billing_date`, optional `billing_timezone_offset_minutes`, and arrays for `plans`, `subscribers`, `families`, `cdrs`, `plan_changes`, `boosters`, and `payments`.

Plan records accept `monthly_rental`, `voice_allowance_minutes`, `data_allowance_gb` or `data_allowance_bytes`, `sms_allowance_count`, `fup_speed_kbps`, optional `fup_higher_plan_id`, and rates (`local_rate_per_minute`, `std_rate_per_minute`, optional `isd_rates_per_minute`, `premium_rate_per_minute`, `roaming_rate_per_mb`, `sms_domestic_rate`, and `sms_international_rate`). If an out-of-bundle SMS has no configured rate, the command fails validation during rating rather than inventing a price.

Subscriber records include `subscriber_id`, `plan_id`, `cycle_start_day`, `activated_on`, and optional `deactivated_on`, `family_id`, `autopay`, and `credit_limit`. Family records include one `primary_subscriber_id` and up to four `addon_subscriber_ids`. All family lines must use the same cycle start day.

CDRs use `type` `VOICE`, `DATA`, or `SMS`. Voice requires `duration_seconds` and `destination_type` (`LOCAL`, `STD`, `ISD`, or `PREMIUM`); ISD also requires `country`. Data accepts `data_bytes` or `data_mb` and optional boolean `roaming`. SMS destination is `DOMESTIC` or `INTERNATIONAL`. Optional `received_at` supports explicit late-arrival detection. See the [synthetic command file](tests/fixtures/milestone_1_synthetic.json) for the basic format.

Plan changes use `effective_on` and `plan_id`; boosters use `purchased_at`; payments use `paid_at` and `amount`. A booster defaults to 10 GB for Rs 199 and expires at the earlier of its configured validity or the cycle end.

## Project documents

- [Architecture and processing order](docs/architecture.md)
- [Business-rule traceability and design contracts](docs/design.md)
- [Provisional decisions](docs/decision-log.md)

The repository includes Markdown design materials, tests, and a decision log. A PDF export, demo recording/link, official sample files, and final team ownership confirmation remain pending.
