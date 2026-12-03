import argparse
import sys
from collections.abc import Sequence

from .billing import generate_invoice
from .cycles import calculate_cycle
from .formatting import format_invoice, format_rating_log
from .parsing import read_command_file
from .rating import rate_voice_cdrs


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Rate a command file and print its monthly invoice."
    )
    parser.add_argument("command_file", help="path to a Milestone 1 JSON command file")
    args = parser.parse_args(argv)

    try:
        command = read_command_file(args.command_file)
        cycle = calculate_cycle(command.subscriber, command.billing_date)
        rated_events = rate_voice_cdrs(
            command.cdrs, command.subscriber, command.plan, cycle
        )
        invoice = generate_invoice(
            command.subscriber, command.plan, cycle, rated_events
        )
    except (OSError, ValueError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 2

    print(format_rating_log(rated_events))
    print(format_invoice(invoice))
    return 0
