# PS-079 provisional decision log

**Status:** Proposal for team review. The assignment brief is authoritative; where it does not determine an exact result, these choices provide a consistent first implementation. Change a decision here when official sample files or instructor clarification establish a different result, then update the linked tests.

## D-01 — Billing calendar and timezone

- **Proposed interpretation:** Use the operator's configured billing timezone consistently for cycle boundaries and event sorting. The timezone is configuration, not assumed to be the developer machine's local timezone. A cycle starting on day `d` begins at local midnight on that date and ends immediately before the next month's day `d`.
- **Example:** With cycle day 21, the cycle from 21 January through 20 February is one cycle; a call at 00:01 local time on 21 February belongs to the next one.
- **Review:** Confirm the required timezone and whether input timestamps carry offsets or are local time.

## D-02 — Actual-day prorating and effective dates

- **Proposed interpretation:** Count active calendar dates inclusively from the activation/effective date through the day before deactivation or the next plan change. Divide by the actual number of calendar dates in the cycle. Round each rental segment to paise using `ROUND_HALF_UP`; an effective date on cycle day one has the full-cycle fraction.
- **Example:** A Rs 310 plan in a 31-day cycle with 10 billable dates costs `310 × 10 / 31 = Rs 100.00`. An upgrade effective on day one has 31/31 of the new rental.
- **Review:** Confirm whether deactivation day itself is billed and how multiple prorated plan segments are rounded (per segment versus once after summing).

## D-03 — Cycle-straddling CDR allocation

- **Proposed interpretation:** Split a voice CDR at the cycle boundary by elapsed seconds. Rate the seconds in each cycle against that cycle's plan, remaining allowance, rate card, and caps. Apply the applicable voice pulse rounding to each cycle segment independently; preserve the original `cdr_id` with ordered segment indexes. This avoids assigning a whole cross-cycle call to only one month's quota.
- **Example:** A 20-second local call starts at 23:59:50 on the final day. Ten seconds are rated in the old cycle and ten in the new cycle; each segment is separately rounded to the 1-second local pulse.
- **Review:** The brief requires the edge case but does not state whether the pulse is rounded once for the whole call or per split segment. Compare with official expected output.

## D-04 — Usage units and rounding

- **Proposed interpretation:** Use decimal SI conversions (1 KB = 1,000 bytes, 1 MB = 1,000,000 bytes, 1 GB = 1,000,000,000 bytes). Store data as integer bytes. Round a data session's bytes up to the next 10,000-byte unit before applying allowance or per-MB price. Use Decimal rates and round each event's monetary charge to paise with `ROUND_HALF_UP`. Voice pulses round up to a whole pulse; allowance use is measured in the same canonical units as rated usage.
- **Example:** A 10,001-byte session rates as 20,000 bytes. At Rs 0.25/MB, an excess of 1,000,001 bytes costs Rs 0.25 after per-event paise rounding.
- **Review:** Confirm whether supplied GB/MB values use SI or binary units and whether roaming charges use rounded session bytes or raw usage bytes.

## D-05 — Family data reservation and pool allocation

- **Proposed interpretation:** At cycle start, compute one data pool as the primary plan's data allowance plus 10 GB for each add-on line. Reserve 20% of that total pool for each add-on, using an immutable cycle-start amount. An add-on consumes its own reserve first, then the unreserved shared balance; it cannot consume another add-on's reserve. Primary and add-ons can consume the shared balance under the same chronological ordering. Voice allowance is one shared pool with no reservation. The primary is never rejected for exhaustion; any excess handling for the primary follows the applicable non-family data/charge rules.
- **Example:** A 10 GB total pool with one add-on gives that add-on a 2 GB reserve. A 2.5 GB session consumes 2 GB from its reserve and 0.5 GB from shared balance. If only 0.5 GB shared balance remained, a 3 GB session could use 2 GB from its reserve and 0.5 GB from shared balance; the remaining 0.5 GB is handled as out-of-bundle/throttled according to the plan.
- **Review:** The brief does not define whether “20 percent reserved share” is 20% of the total pool or a per-line allowance, nor whether unused reservations become shared. Confirm both points; keep the reserve formula isolated in `families.py`.

## D-06 — Equal timestamps and global ordering

- **Proposed interpretation:** Replay all events for a family/cycle in timestamp order, then by a documented kind priority, then immutable event ID in lexical order. Proposed same-time priority: plan changes/activation state, payments, booster purchases, then CDRs. A stable ID breaks ties among events of the same kind. This order applies across family lines because shared allowances make independent per-line replay incorrect.
- **Example:** At 10:00, a payment, booster, and CDR occur. Apply the payment first, then booster, then rate the CDR; for two 10:00 CDRs, lower stable ID sorts first.
- **Review:** The brief only requires timestamp ordering and does not specify same-time ordering or whether payment is effective before an event at the same timestamp.

## D-07 — Credit threshold crossing and bar

- **Proposed interpretation:** Derive the default limit as `max(3 × monthly plan rental, Rs 3,000)`. Compare accrued, unbilled pre-tax rental/service/usage/booster charges for the account before and after the proposed event; exclude GST and already-invoiced previous dues. The event that makes the total strictly greater than the limit is accepted and committed; subsequent outgoing chargeable events are rejected until a payment is recorded and the balance is reevaluated. Equality does not trigger the bar. A fully allowance-covered event remains accepted while barred. If a barred event mixes allowance-covered and chargeable usage, reject the whole event atomically and consume no allowance.
- **Example:** With a Rs 3,000 limit and Rs 2,950 unbilled charges, an accepted Rs 100 booster leaves Rs 3,050 and sets the bar; the next Rs 1 chargeable outgoing event is rejected. An event leaving the balance exactly Rs 3,000 does not set the bar.
- **Review:** The brief does not define whether rental is included in “total unbilled charges,” whether the crossing event itself is accepted, or whether any partial payment clears the bar if the balance remains above limit. Proposed behavior includes unbilled rental, accepts the crossing event, and reevaluates after any payment.

## D-08 — Bill-shock caps, partial events, and rejection

- **Proposed interpretation:** Compute allowance coverage first, then chargeable remainder. Apply ordinary OOB cap (2 × plan rental per line/cycle) to ordinary OOB charges; apply the Rs 5,000 per-line/cycle cap to ISD and premium charges as the separate international/premium bucket. `CAPPED` means the event's charge is clipped to remaining cap and usage/allowance are recorded for the successfully connected event. Reaching the ISD/premium cap bars later outgoing ISD; later barred ISD is `REJECTED` with no charge or usage mutation. Apply the credit check to the post-cap proposed charge.
- **Example:** If the ISD/premium bucket has Rs 4,990 left and the next call would cost Rs 25, charge Rs 10, mark `CAPPED`, and bar later outgoing ISD; do not charge Rs 25 and then add another cap adjustment.
- **Review:** The brief groups ISD and premium in a separately capped amount but only explicitly says ISD is barred after the cap. Confirm whether premium shares the same Rs 5,000 bucket and whether it is also barred.

## D-09 — Upgrade allowance and FUP transition

- **Proposed interpretation:** On an upgrade, prorate rental across the old-plan elapsed interval and new-plan remaining interval. Allowances are time-weighted by the same intervals: old allowance × elapsed fraction plus new allowance × remaining fraction. A downgrade changes plan and allowance only at the next cycle start. FUP three-cycle state emits a mandatory-upgrade flag at the next start; if no target plan is configured, print the flag but do not guess a plan ID.
- **Example:** An upgrade halfway through a 30-day cycle changes the data entitlement to 15/30 of the old plan's allowance plus 15/30 of the new plan's allowance.
- **Review:** The brief says the higher allowance applies for remaining days but does not explicitly define whether old allowance is retained, replaced, or time-weighted. Confirm using official examples. Also confirm how a mandatory FUP target is selected.

## D-10 — Family discount active interval

- **Proposed interpretation:** “At least 3 lines are active for the whole cycle” means each of at least three family members (including the primary) is active for every calendar date in that cycle. A third line joining on day two does not qualify the family for that cycle's discount. The 10% discount is 10% of the eligible active lines' sum of prorated rentals, after bill-shock adjustments and before GST. Apply the Rs 50 autopay discount once per eligible subscriber invoice before GST.
- **Example:** If the primary and one add-on are active on day one and a third activates on day two, only two lines were active for the whole cycle, so no 10% family discount applies for that cycle.
- **Review:** Confirm whether the family discount is applied once to a consolidated family bill or split across per-subscriber invoices, and whether a member must be active from the first through the last date.

## D-11 — GST and final invoice rounding

- **Proposed interpretation:** Sum taxable invoice line amounts first, calculate one 18% GST amount for that aggregate, and round the GST line to paise with `ROUND_HALF_UP`. Add non-taxable lines (including previous dues and late fee, provisionally) to form the pre-final-rounding payable. Round the payable to the nearest whole rupee using `ROUND_HALF_UP`; add a separate signed rounding line equal to rounded payable minus the unrounded payable. Keep the invoice's paise line detail and show the final rounded amount due.
- **Example:** Rs 100.01 taxable subtotal produces Rs 18.00 GST after paise rounding. A Rs 118.01 payable rounds to Rs 118.00; show a -Rs 0.01 rounding line.
- **Review:** The brief does not state whether late fees/previous dues are taxable, whether GST itself is rounded to paise before final rounding, or how the whole-rupee tie is handled. Proposed GST rounding is paise `HALF_UP`; final rupee rounding is also `HALF_UP`.

## D-12 — Late CDR after an invoice and replay adjustments

- **Proposed interpretation:** Keep issued invoices immutable. Insert the late CDR into its chronological position and replay the entire affected family/cycle from a clean cycle-start snapshot, including other family members whose pool allocation can change. Compare the newly calculated prior-cycle invoice components against the issued values. Store a deterministic signed adjustment (per affected subscriber, and per taxable/non-taxable component) once, keyed to the replay version; put it on the next invoice. Re-running the same replay replaces/reconciles the pending adjustment rather than adding a duplicate. Apply GST to taxable adjustment lines on the next invoice.
- **Example:** A late CDR changes the previous cycle's taxable usage from Rs 20 to Rs 30. The old invoice remains unchanged; the next invoice includes a +Rs 10 taxable adjustment and its GST is calculated with that invoice's taxable total.
- **Review:** The brief requires an adjustment line on the next invoice but does not define whether the adjustment is pre-tax or gross of tax, how family-impact adjustments are split among subscribers, or behavior when no next invoice exists yet.

## D-13 — Late fee, payment timing, and partial payment

- **Proposed interpretation:** Due date is invoice date plus 15 calendar days. A payment timestamp on or before due-date end-of-day is timely. On the first instant of the following day, if an overdue balance remains, assess one late fee for that cycle: `max(2% × overdue balance, Rs 100)`. Partial payments reduce overdue before late fee calculation; do not assess the fee again for later dates in the same cycle.
- **Example:** An invoice due 15 June with payment recorded 15 June at 23:59 has no late fee. If Rs 500 of a Rs 2,000 overdue balance is paid before the late-fee run, use Rs 1,500 as the 2% base, subject to the Rs 100 minimum.
- **Review:** Confirm inclusive due-date semantics and whether late fee applies to tax, prior late fees, or only unpaid invoice amount.

## D-14 — SMS tariff configuration

- **Proposed interpretation:** Consume an available SMS allowance before charging an out-of-bundle SMS. Use separate configured domestic and international SMS rates from the plan's rate card. The assignment brief specifies SMS input and allowances but supplies no SMS prices; missing applicable rates are a validation error, not a zero-price fallback.
- **Example:** With one SMS left in allowance, the first domestic SMS consumes one and costs Rs 0; a second domestic SMS uses the configured domestic rate (for example Rs 0.10 only if that value is present in the input plan).
- **Review:** Obtain domestic/international SMS rates and confirm whether international SMS can consume the same SMS allowance.

## D-15 — Roaming data and other data buckets

- **Proposed interpretation:** Track the 1 GB roaming-free allowance separately for each subscriber and local calendar day. Roaming sessions consume that free daily bucket first; excess bytes are charged at Rs 0.25/MB and do not consume the home/family data allowance or receive the home-plan 64 kbps free overage treatment. Apply the provisional 10 KB session rounding before splitting free and chargeable bytes.
- **Example:** With 999 MB of roaming-free usage already consumed that day, a 2 MB rounded session uses the remaining 1 MB free and charges the other 1 MB at Rs 0.25, subject to event paise rounding.
- **Review:** The brief does not state whether roaming also consumes plan/family allowance, whether a booster affects roaming, or whether the daily boundary is local time or UTC. Confirm against sample data.
