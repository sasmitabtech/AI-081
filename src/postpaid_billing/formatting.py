from .models import Invoice, RatedEvent


def format_rating_log(events: list[RatedEvent]) -> str:
    lines = [
        "RATING LOG",
        "Event ID | Timestamp | Charge (Rs) | Voice seconds | Data bytes | SMS | Rule | Status",
    ]
    for event in events:
        lines.append(
            f"{event.cdr_id} | {event.occurred_at.isoformat()} | "
            f"{event.charge:.2f} | {event.allowance_consumed.voice_seconds} | "
            f"{event.allowance_consumed.data_bytes} | "
            f"{event.allowance_consumed.sms_count} | {event.rule_id} | "
            f"{event.status.value}{' | RERATE' if event.rerate else ''}"
        )
    return "\n".join(lines)


def format_invoice(invoice: Invoice) -> str:
    lines = [
        "",
        f"INVOICE {invoice.invoice_id}",
        f"Cycle: {invoice.cycle_id}",
        f"Invoice date: {invoice.invoice_date.isoformat()}",
        f"Due date: {invoice.due_date.isoformat()}",
        "ITEMIZED BILL",
    ]
    for item in invoice.lines:
        lines.append(f"{item.description}: Rs {item.amount:.2f}")
    lines.extend(
        [
            f"Taxable subtotal: Rs {invoice.taxable_subtotal:.2f}",
            f"GST: Rs {invoice.gst:.2f}",
            f"Previous due: Rs {invoice.previous_due:.2f}",
            f"Late fee: Rs {invoice.late_fee:.2f}",
            f"Amount due: Rs {invoice.amount_due:.2f}",
        ]
    )
    return "\n".join(lines)
