import unittest
from datetime import date
from decimal import Decimal

from postpaid_billing.engine import run_billing
from postpaid_billing.models import RatingStatus
from postpaid_billing.parsing import parse_command_data


def plan(plan_id="P", rental="100", voice_minutes=0, data_gb="0",
         sms_count=0, **extra):
    return {
        "plan_id": plan_id,
        "name": plan_id,
        "monthly_rental": rental,
        "voice_allowance_minutes": voice_minutes,
        "data_allowance_gb": data_gb,
        "sms_allowance_count": sms_count,
        "local_rate_per_minute": "0.50",
        "std_rate_per_minute": "0.50",
        **extra,
    }


def subscriber(subscriber_id="S1", plan_id="P", **extra):
    return {
        "subscriber_id": subscriber_id,
        "plan_id": plan_id,
        "cycle_start_day": 1,
        "activated_on": "2026-01-01",
        **extra,
    }


def cdr(cdr_id, timestamp, kind="VOICE", **extra):
    item = {
        "cdr_id": cdr_id,
        "subscriber_id": extra.pop("subscriber_id", "S1"),
        "timestamp": timestamp,
        "type": kind,
        **extra,
    }
    return item


def run(data):
    data.setdefault("billing_timezone_offset_minutes", 330)
    return run_billing(parse_command_data(data))


class FullEngineTests(unittest.TestCase):
    def test_registration_rejects_unsupported_cycle_day_and_family_size(self):
        invalid_cycle = {
            "billing_date": "2026-01-31",
            "plans": [plan()],
            "subscribers": [subscriber(cycle_start_day=10)],
            "cdrs": [],
        }
        with self.assertRaisesRegex(ValueError, "cycle_start_day must be 1, 11, or 21"):
            parse_command_data(invalid_cycle)

        members = [subscriber("PRIMARY")]
        members.extend(subscriber(f"A{i}") for i in range(5))
        invalid_family = {
            "billing_date": "2026-01-31",
            "plans": [plan()],
            "subscribers": members,
            "families": [{
                "family_id": "F1",
                "primary_subscriber_id": "PRIMARY",
                "addon_subscriber_ids": ["A0", "A1", "A2", "A3", "A4"],
            }],
            "cdrs": [],
        }
        with self.assertRaisesRegex(ValueError, "at most four unique add-on"):
            parse_command_data(invalid_family)

    def test_isd_call_is_capped_midcall_and_later_is_barred(self):
        result = run({
            "billing_date": "2026-01-31",
            "plans": [plan(rental="5000")],
            "subscribers": [subscriber()],
            "cdrs": [
                cdr("ISD-1", "2026-01-02T09:00:00+05:30",
                    destination_type="ISD", country="USA", duration_seconds=60000),
                cdr("ISD-2", "2026-01-03T09:00:00+05:30",
                    destination_type="ISD", country="USA", duration_seconds=60),
            ],
        })

        self.assertEqual(result.rated_events[0].charge, Decimal("5000.00"))
        self.assertEqual(result.rated_events[0].status, RatingStatus.CAPPED)
        self.assertEqual(result.rated_events[1].rule_id, "ISD_BARRED")
        self.assertEqual(result.rated_events[1].status, RatingStatus.REJECTED)

    def test_isd_uses_sixty_second_pulse_and_premium_never_uses_allowance(self):
        result = run({
            "billing_date": "2026-01-31",
            "plans": [plan("P"), plan("P2", voice_minutes=2)],
            "subscribers": [subscriber("S1"), subscriber("S2", "P2")],
            "cdrs": [
                cdr("ISD-PULSE", "2026-01-02T09:00:00+05:30",
                    subscriber_id="S1", destination_type="ISD", country="UK",
                    duration_seconds=61),
                cdr("PREMIUM", "2026-01-02T10:00:00+05:30",
                    subscriber_id="S2", destination_type="PREMIUM",
                    duration_seconds=60),
            ],
        })

        by_id = {event.cdr_id: event for event in result.rated_events}
        self.assertEqual(by_id["ISD-PULSE"].charge, Decimal("18.00"))
        self.assertEqual(by_id["PREMIUM"].charge, Decimal("5.00"))
        self.assertEqual(by_id["PREMIUM"].allowance_consumed.voice_seconds, 0)

    def test_roaming_bucket_charges_only_daily_excess(self):
        result = run({
            "billing_date": "2026-01-31",
            "plans": [plan()],
            "subscribers": [subscriber()],
            "cdrs": [
                cdr("ROAM-1", "2026-01-02T09:00:00+05:30", "DATA",
                    data_bytes=1_000_000_000, roaming=True),
                cdr("ROAM-2", "2026-01-02T10:00:00+05:30", "DATA",
                    data_bytes=2_000_000, roaming=True),
            ],
        })

        self.assertEqual(result.rated_events[0].charge, Decimal("0.00"))
        self.assertEqual(result.rated_events[1].charge, Decimal("0.50"))
        self.assertEqual(result.rated_events[1].rule_id, "ROAMING_EXCESS")

    def test_addon_consumes_reserve_then_shared_pool(self):
        result = run({
            "billing_date": "2026-01-31",
            "plans": [plan(data_gb="10")],
            "subscribers": [
                subscriber("PRIMARY"),
                subscriber("ADDON", family_id="F1"),
            ],
            "families": [{
                "family_id": "F1",
                "primary_subscriber_id": "PRIMARY",
                "addon_subscriber_ids": ["ADDON"],
            }],
            "cdrs": [
                cdr("FAM-1", "2026-01-02T09:00:00+05:30", "DATA",
                    subscriber_id="ADDON", data_bytes=20_000_000_000),
                cdr("FAM-2", "2026-01-02T10:00:00+05:30", "DATA",
                    subscriber_id="PRIMARY", data_bytes=10_000),
            ],
        })

        event = next(event for event in result.rated_events if event.cdr_id == "FAM-1")
        self.assertEqual(event.allowance_consumed.data_bytes, 20_000_000_000)
        self.assertEqual(event.allowance_consumed.family_pool_bytes, 20_000_000_000)
        self.assertEqual(event.charge, Decimal("0.00"))
        primary_event = next(event for event in result.rated_events if event.cdr_id == "FAM-2")
        self.assertEqual(primary_event.status, RatingStatus.ACCEPTED)
        self.assertEqual(primary_event.charge, Decimal("0.00"))

    def test_family_voice_pool_is_allocated_in_global_timestamp_order(self):
        result = run({
            "billing_date": "2026-01-31",
            "plans": [
                plan("PRIMARY-PLAN", voice_minutes=1),
                plan("ADDON-PLAN"),
            ],
            "subscribers": [
                subscriber("PRIMARY", "PRIMARY-PLAN"),
                subscriber("ADDON", "ADDON-PLAN"),
            ],
            "families": [{
                "family_id": "F1",
                "primary_subscriber_id": "PRIMARY",
                "addon_subscriber_ids": ["ADDON"],
            }],
            "cdrs": [
                cdr("PRIMARY-LATE", "2026-01-02T10:02:00+05:30",
                    subscriber_id="PRIMARY", duration_seconds=60),
                cdr("ADDON-EARLY", "2026-01-02T10:01:00+05:30",
                    subscriber_id="ADDON", duration_seconds=60),
            ],
        })

        by_id = {event.cdr_id: event for event in result.rated_events}
        self.assertEqual(by_id["ADDON-EARLY"].allowance_consumed.voice_seconds, 60)
        self.assertEqual(by_id["PRIMARY-LATE"].allowance_consumed.voice_seconds, 0)
        self.assertEqual(by_id["PRIMARY-LATE"].charge, Decimal("0.50"))

    def test_booster_purchase_can_trigger_credit_bar(self):
        result = run({
            "billing_date": "2026-01-31",
            "plans": [plan(rental="100", voice_minutes=1)],
            "subscribers": [subscriber(credit_limit="110")],
            "boosters": [{
                "booster_id": "B1",
                "subscriber_id": "S1",
                "purchased_at": "2026-01-02T09:00:00+05:30",
            }],
            "cdrs": [
                cdr("COVERED", "2026-01-02T10:00:00+05:30",
                    duration_seconds=60),
                cdr("BARRED", "2026-01-02T10:01:00+05:30",
                    duration_seconds=60),
                cdr("AFTER-PAYMENT", "2026-01-02T10:03:00+05:30",
                    duration_seconds=60),
            ],
            "payments": [{
                "payment_id": "PAY-1",
                "subscriber_id": "S1",
                "paid_at": "2026-01-02T10:02:00+05:30",
                "amount": "200",
            }],
        })

        by_id = {event.cdr_id: event for event in result.rated_events}
        self.assertEqual(by_id["B1"].rule_id, "BOOSTER_PURCHASE")
        self.assertEqual(by_id["B1"].charge, Decimal("199.00"))
        self.assertEqual(by_id["COVERED"].status, RatingStatus.ACCEPTED)
        self.assertEqual(by_id["BARRED"].status, RatingStatus.REJECTED)
        self.assertEqual(by_id["BARRED"].rule_id, "CREDIT_LIMIT_BAR")
        self.assertEqual(by_id["AFTER-PAYMENT"].status, RatingStatus.ACCEPTED)

    def test_first_day_upgrade_receives_full_new_rental(self):
        result = run({
            "billing_date": "2026-01-31",
            "plans": [plan("P", "100"), plan("P2", "500")],
            "subscribers": [subscriber()],
            "plan_changes": [{
                "change_id": "UP-1",
                "subscriber_id": "S1",
                "effective_on": "2026-01-01",
                "plan_id": "P2",
            }],
            "cdrs": [],
        })

        rental = next(line for line in result.invoices[0].lines if line.line_id == "rental")
        self.assertEqual(rental.amount, Decimal("500.00"))

    def test_activation_and_deactivation_prorate_using_calendar_days(self):
        result = run({
            "billing_date": "2026-01-31",
            "plans": [plan()],
            "subscribers": [
                subscriber("ACTIVATED", activated_on="2026-01-11"),
                subscriber("DEACTIVATED", deactivated_on="2026-01-21"),
            ],
            "cdrs": [],
        })

        rental_by_subscriber = {
            invoice.subscriber_id: next(
                line.amount for line in invoice.lines if line.rule_id == "PLAN_RENTAL"
            )
            for invoice in result.invoices
        }
        self.assertEqual(rental_by_subscriber["ACTIVATED"], Decimal("67.74"))
        self.assertEqual(rental_by_subscriber["DEACTIVATED"], Decimal("64.52"))

    def test_midcycle_upgrade_prorates_each_rental_segment(self):
        result = run({
            "billing_date": "2026-01-31",
            "plans": [plan("P", "100"), plan("P2", "200")],
            "subscribers": [subscriber()],
            "plan_changes": [{
                "change_id": "UP-MID",
                "subscriber_id": "S1",
                "effective_on": "2026-01-16",
                "plan_id": "P2",
            }],
            "cdrs": [],
        })

        rental = sum(
            (line.amount for line in result.invoices[0].lines
             if line.rule_id == "PLAN_RENTAL"),
            Decimal("0.00"),
        )
        self.assertEqual(rental, Decimal("151.62"))

    def test_downgrade_waits_until_next_cycle(self):
        result = run({
            "billing_date": "2026-02-28",
            "plans": [plan("P", "100"), plan("P2", "500")],
            "subscribers": [subscriber(plan_id="P2")],
            "plan_changes": [{
                "change_id": "DOWN-1",
                "subscriber_id": "S1",
                "effective_on": "2026-01-15",
                "plan_id": "P",
            }],
            "cdrs": [],
        })

        first_rental = next(line for line in result.invoices[0].lines
                            if line.line_id == "rental")
        second_rental = next(line for line in result.invoices[1].lines
                             if line.line_id == "rental")
        self.assertEqual(first_rental.amount, Decimal("500.00"))
        self.assertEqual(second_rental.amount, Decimal("100.00"))

    def test_cycle_straddling_voice_is_split_across_invoices(self):
        result = run({
            "billing_date": "2026-02-28",
            "plans": [plan()],
            "subscribers": [subscriber()],
            "cdrs": [
                cdr("STRADDLE", "2026-01-31T23:59:50+05:30",
                    duration_seconds=20),
            ],
        })

        segments = [event for event in result.rated_events if event.cdr_id == "STRADDLE"]
        self.assertEqual([event.segment_index for event in segments], [0, 1])
        self.assertEqual([event.raw_voice_seconds for event in segments], [10, 10])
        self.assertEqual([event.charge for event in segments],
                         [Decimal("0.08"), Decimal("0.08")])

    def test_data_session_rounds_up_to_ten_kilobytes(self):
        result = run({
            "billing_date": "2026-01-31",
            "plans": [plan(data_allowance_gb="0", data_allowance_bytes=10_000)],
            "subscribers": [subscriber()],
            "cdrs": [
                cdr("DATA-ROUND", "2026-01-02T09:00:00+05:30", "DATA",
                    data_bytes=10_001),
            ],
        })

        self.assertEqual(result.rated_events[0].allowance_consumed.data_bytes, 10_000)
        self.assertEqual(result.rated_events[0].rule_id, "DATA_FUP_THROTTLE")

    def test_due_date_payment_at_2359_prevents_late_fee(self):
        result = run({
            "billing_date": "2026-02-16",
            "plans": [plan()],
            "subscribers": [subscriber()],
            "cdrs": [],
            "payments": [{
                "payment_id": "PAY-1",
                "subscriber_id": "S1",
                "paid_at": "2026-02-15T23:59:00+05:30",
                "amount": "118",
            }],
        })

        self.assertEqual(len(result.invoices), 1)
        self.assertEqual(result.outstanding["S1"], Decimal("0.00"))
        self.assertEqual(result.invoices[0].late_fee, Decimal("0.00"))

    def test_partial_payment_causes_minimum_late_fee_on_next_invoice(self):
        result = run({
            "billing_date": "2026-02-28",
            "plans": [plan()],
            "subscribers": [subscriber()],
            "cdrs": [],
            "payments": [{
                "payment_id": "PAY-1",
                "subscriber_id": "S1",
                "paid_at": "2026-02-15T23:59:00+05:30",
                "amount": "50",
            }],
        })

        next_invoice = result.invoices[1]
        self.assertEqual(next_invoice.previous_due, Decimal("68.00"))
        self.assertEqual(next_invoice.late_fee, Decimal("100.00"))
        self.assertEqual(result.outstanding["S1"], Decimal("286.00"))

    def test_family_discount_requires_three_full_cycle_lines(self):
        result = run({
            "billing_date": "2026-01-31",
            "plans": [plan()],
            "subscribers": [
                subscriber("PRIMARY", family_id="F1"),
                subscriber("ADDON-1", family_id="F1"),
                subscriber("ADDON-2", family_id="F1", activated_on="2026-01-02"),
            ],
            "families": [{
                "family_id": "F1",
                "primary_subscriber_id": "PRIMARY",
                "addon_subscriber_ids": ["ADDON-1", "ADDON-2"],
            }],
            "cdrs": [],
        })

        self.assertTrue(all(
            not any(line.line_id == "discount:family" for line in invoice.lines)
            for invoice in result.invoices
        ))

    def test_family_and_autopay_discounts_are_applied_before_gst(self):
        result = run({
            "billing_date": "2026-01-31",
            "plans": [plan()],
            "subscribers": [
                subscriber("PRIMARY", family_id="F1", autopay=True),
                subscriber("ADDON-1", family_id="F1"),
                subscriber("ADDON-2", family_id="F1"),
            ],
            "families": [{
                "family_id": "F1",
                "primary_subscriber_id": "PRIMARY",
                "addon_subscriber_ids": ["ADDON-1", "ADDON-2"],
            }],
            "cdrs": [],
        })

        primary_invoice = next(
            invoice for invoice in result.invoices
            if invoice.subscriber_id == "PRIMARY"
        )
        self.assertEqual(primary_invoice.taxable_subtotal, Decimal("40.00"))
        self.assertEqual(primary_invoice.gst, Decimal("7.20"))
        self.assertEqual(primary_invoice.amount_due, Decimal("47.00"))

    def test_ordinary_bill_shock_cap_limits_charges_per_line(self):
        result = run({
            "billing_date": "2026-01-31",
            "plans": [plan(rental="100")],
            "subscribers": [subscriber()],
            "cdrs": [
                cdr("OOB-1", "2026-01-02T09:00:00+05:30",
                    duration_seconds=24_000),
                cdr("OOB-2", "2026-01-03T09:00:00+05:30",
                    duration_seconds=60),
            ],
        })

        self.assertEqual(result.rated_events[0].charge, Decimal("200.00"))
        self.assertEqual(result.rated_events[1].charge, Decimal("0.00"))
        self.assertEqual(result.rated_events[1].status, RatingStatus.CAPPED)

    def test_late_cdr_is_rerated_and_adjusted_on_next_invoice(self):
        result = run({
            "billing_date": "2026-02-28",
            "plans": [plan()],
            "subscribers": [subscriber()],
            "cdrs": [
                cdr("LATE-1", "2026-01-02T09:00:00+05:30",
                    duration_seconds=60, received_at="2026-02-10T09:00:00+05:30"),
            ],
        })

        self.assertTrue(result.rated_events[0].rerate)
        self.assertTrue(any("RERATE LATE-1" in notice for notice in result.notices))
        adjustment = [
            line for line in result.invoices[1].lines
            if line.rule_id == "LATE_CDR_ADJUSTMENT"
        ]
        self.assertEqual(len(adjustment), 1)
        self.assertEqual(adjustment[0].amount, Decimal("0.50"))

    def test_late_family_cdr_adjusts_other_line_after_pool_replay(self):
        result = run({
            "billing_date": "2026-02-28",
            "plans": [plan("PRIMARY-PLAN", voice_minutes=1), plan("ADDON-PLAN")],
            "subscribers": [
                subscriber("PRIMARY", "PRIMARY-PLAN"),
                subscriber("ADDON", "ADDON-PLAN"),
            ],
            "families": [{
                "family_id": "F1",
                "primary_subscriber_id": "PRIMARY",
                "addon_subscriber_ids": ["ADDON"],
            }],
            "cdrs": [
                cdr("PRIMARY-CALL", "2026-01-03T09:00:00+05:30",
                    subscriber_id="PRIMARY", duration_seconds=60),
                cdr("LATE-ADDON", "2026-01-02T09:00:00+05:30",
                    subscriber_id="ADDON", duration_seconds=60,
                    received_at="2026-02-10T09:00:00+05:30"),
            ],
        })

        primary_next = next(
            invoice for invoice in result.invoices
            if invoice.subscriber_id == "PRIMARY"
            and invoice.invoice_date == date(2026, 2, 28)
        )
        adjustment = next(
            line for line in primary_next.lines
            if line.rule_id == "LATE_CDR_ADJUSTMENT"
        )
        self.assertEqual(adjustment.amount, Decimal("0.50"))

    def test_three_fup_cycles_flag_plan_transition_at_next_cycle(self):
        result = run({
            "billing_date": "2026-03-31",
            "plans": [
                plan("P", "100", data_allowance_gb="0.00001",
                     fup_higher_plan_id="P2"),
                plan("P2", "200", data_allowance_gb="1"),
            ],
            "subscribers": [subscriber(plan_id="P")],
            "cdrs": [
                cdr("DATA-1", "2026-01-02T09:00:00+05:30", "DATA",
                    data_bytes=20_000),
                cdr("DATA-2", "2026-02-02T09:00:00+05:30", "DATA",
                    data_bytes=20_000),
                cdr("DATA-3", "2026-03-02T09:00:00+05:30", "DATA",
                    data_bytes=20_000),
            ],
        })

        self.assertTrue(any("mandatory plan transition to P2 effective 2026-04-01"
                            in notice for notice in result.notices))

    def test_sms_uses_allowance_then_configured_rate(self):
        result = run({
            "billing_date": "2026-01-31",
            "plans": [plan(sms_count=1, sms_domestic_rate="0.10")],
            "subscribers": [subscriber()],
            "cdrs": [
                cdr("SMS-1", "2026-01-02T09:00:00+05:30", "SMS",
                    destination_type="DOMESTIC"),
                cdr("SMS-2", "2026-01-02T09:01:00+05:30", "SMS",
                    destination_type="DOMESTIC"),
            ],
        })

        self.assertEqual(result.rated_events[0].charge, Decimal("0.00"))
        self.assertEqual(result.rated_events[1].charge, Decimal("0.10"))

    def test_out_of_bundle_sms_requires_configured_rate(self):
        with self.assertRaisesRegex(ValueError, "SMS rate is not configured"):
            run({
                "billing_date": "2026-01-31",
                "plans": [plan()],
                "subscribers": [subscriber()],
                "cdrs": [
                    cdr("SMS-1", "2026-01-02T09:00:00+05:30", "SMS",
                        destination_type="DOMESTIC"),
                ],
            })


if __name__ == "__main__":
    unittest.main()
