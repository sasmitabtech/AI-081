from datetime import timedelta
from decimal import Decimal, ROUND_HALF_UP
from typing import Sequence

from .cycles import prorated_rental
from .models import (
    BillingCycle,
    Invoice,
    InvoiceLine,
    Plan,
    RatedEvent,
    Subscriber,
)

CENT = Decimal("0.01")
WHOLE_RUPEE = Decimal("1")


def generate_invoice(
    subscriber: Subscriber,
    plan: Plan,
    cycle: BillingCycle,
    rated_events: Sequence[RatedEvent],
) -> Invoice:
    if subscriber.subscriber_id != cycle.subscriber_id:
        raise ValueError("billing cycle belongs to another subscriber")
    if subscriber.plan_id != plan.plan_id:
        raise ValueError("subscriber plan_id does not match the supplied plan")

    lines = [
        InvoiceLine(
            line_id="rental",
            description=f"Plan rental - {plan.name}",
            amount=prorated_rental(plan.rental, subscriber, cycle),
            taxable=True,
        )
    ]
    for event in rated_events:
        if event.subscriber_id != subscriber.subscriber_id or event.cycle_id != cycle.cycle_id:
            raise ValueError(f"rated event {event.cdr_id} does not belong to this invoice")
        if event.charge:
            lines.append(
                InvoiceLine(
                    line_id=f"usage:{event.cdr_id}:{event.segment_index}",
                    description=f"Voice usage - CDR {event.cdr_id}",
                    amount=event.charge,
                    taxable=True,
                    rule_id=event.rule_id,
                )
            )

    taxable_subtotal = sum(
        (line.amount for line in lines if line.taxable), start=Decimal("0.00")
    ).quantize(CENT)
    gst = (taxable_subtotal * Decimal("0.18")).quantize(
        CENT, rounding=ROUND_HALF_UP
    )
    lines.append(
        InvoiceLine(
            line_id="gst",
            description="GST (18%)",
            amount=gst,
            taxable=False,
            rule_id="GST_18_PERCENT",
        )
    )

    unrounded_total = sum((line.amount for line in lines), start=Decimal("0.00"))
    rounded_total = unrounded_total.quantize(WHOLE_RUPEE, rounding=ROUND_HALF_UP)
    rounding_adjustment = (rounded_total - unrounded_total).quantize(CENT)
    lines.append(
        InvoiceLine(
            line_id="rounding",
            description="Invoice rounding adjustment",
            amount=rounding_adjustment,
            taxable=False,
            rule_id="INVOICE_ROUNDING",
        )
    )

    invoice_date = cycle.end_date
    return Invoice(
        invoice_id=f"INV-{subscriber.subscriber_id}-{cycle.start_date.isoformat()}",
        subscriber_id=subscriber.subscriber_id,
        cycle_id=cycle.cycle_id,
        invoice_date=invoice_date,
        due_date=invoice_date + timedelta(days=15),
        lines=tuple(lines),
        taxable_subtotal=taxable_subtotal,
        gst=gst,
        rounding_adjustment=rounding_adjustment,
        previous_due=Decimal("0.00"),
        late_fee=Decimal("0.00"),
        amount_due=rounded_total.quantize(CENT),
    )
