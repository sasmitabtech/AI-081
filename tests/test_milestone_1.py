import contextlib
import io
import json
import unittest
from decimal import Decimal
from pathlib import Path

from postpaid_billing.billing import generate_invoice
from postpaid_billing.cli import main
from postpaid_billing.cycles import calculate_cycle
from postpaid_billing.parsing import parse_command_data, read_command_file
from postpaid_billing.rating import rate_voice_cdrs

FIXTURE = Path(__file__).parent / "fixtures" / "milestone_1_synthetic.json"


class MilestoneOneTests(unittest.TestCase):
    def setUp(self) -> None:
        self.command = read_command_file(FIXTURE)
        self.cycle = calculate_cycle(
            self.command.subscriber, self.command.billing_date
        )

    def test_local_voice_allowance_then_out_of_bundle_exact_charges(self) -> None:
        rated = rate_voice_cdrs(
            reversed(self.command.cdrs),
            self.command.subscriber,
            self.command.plan,
            self.cycle,
        )

        self.assertEqual([event.cdr_id for event in rated],
                         ["CALL-001", "CALL-002", "CALL-003"])
        self.assertEqual(
            [event.charge for event in rated],
            [Decimal("0.00"), Decimal("1.00"), Decimal("0.50")],
        )
        self.assertEqual(
            [event.allowance_consumed.voice_seconds for event in rated],
            [120, 5880, 0],
        )
        self.assertEqual(
            [event.rule_id for event in rated],
            [
                "VOICE_LOCAL_ALLOWANCE",
                "VOICE_LOCAL_OOB",
                "VOICE_LOCAL_OOB",
            ],
        )

    def test_invoice_aggregates_gst_and_rounds_once_to_rupee(self) -> None:
        rated = rate_voice_cdrs(
            self.command.cdrs,
            self.command.subscriber,
            self.command.plan,
            self.cycle,
        )
        invoice = generate_invoice(
            self.command.subscriber,
            self.command.plan,
            self.cycle,
            rated,
        )

        self.assertEqual(invoice.taxable_subtotal, Decimal("400.50"))
        self.assertEqual(invoice.gst, Decimal("72.09"))
        self.assertEqual(invoice.rounding_adjustment, Decimal("0.41"))
        self.assertEqual(invoice.amount_due, Decimal("473.00"))
        self.assertEqual(invoice.due_date.isoformat(), "2026-04-15")

    def test_command_file_cli_prints_rating_log_and_itemized_invoice(self) -> None:
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            result = main([str(FIXTURE)])

        self.assertEqual(result, 0)
        self.assertIn("RATING LOG", output.getvalue())
        self.assertIn("CALL-002", output.getvalue())
        self.assertIn("ITEMIZED BILL", output.getvalue())
        self.assertIn("Amount due: Rs 1615.00", output.getvalue())
        self.assertIn("Outstanding for SYNTH-001", output.getvalue())

    def test_command_file_accepts_sms_cdr(self) -> None:
        data = json.loads(FIXTURE.read_text(encoding="utf-8"))
        data["cdrs"][0]["type"] = "SMS"
        data["cdrs"][0]["destination_type"] = "DOMESTIC"

        command = parse_command_data(data)
        self.assertEqual(command.cdrs[0].kind, "SMS")


if __name__ == "__main__":
    unittest.main()
