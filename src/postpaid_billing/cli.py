import argparse
import sys
from collections.abc import Sequence

from .engine import run_billing
from .formatting import format_invoice, format_rating_log
from .parsing import read_command_file


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Rate postpaid CDRs and print cycle invoices."
    )
    parser.add_argument("command_file", help="path to a postpaid billing JSON command file")
    args = parser.parse_args(argv)

    try:
        command = read_command_file(args.command_file)
        run = run_billing(command)
    except (OSError, ValueError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 2

    for notice in run.notices:
        print(notice)
    print(format_rating_log(list(run.rated_events)))
    for invoice in run.invoices:
        print(format_invoice(invoice))
    for subscriber_id, balance in sorted(run.outstanding.items()):
        print(f"Outstanding for {subscriber_id} as of {command.billing_date}: Rs {balance:.2f}")
    return 0
