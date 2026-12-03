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
    *,
    rental_amount: Decimal | None = None,
    rental_lines: Sequence[InvoiceLine] | None = None,
    family_discount_amount: Decimal = Decimal("0.00"),
    autopay_discount_amount: Decimal = Decimal("0.00"),
    previous_due: Decimal = Decimal("0.00"),
    late_fee: Decimal = Decimal("0.00"),
    adjustments: Sequence[InvoiceLine] = (),
) -> Invoice:
    if subscriber.subscriber_id != cycle.subscriber_id:
        raise ValueError("billing cycle belongs to another subscriber")

    if rental_lines is not None:
        lines = list(rental_lines)
    else:
        lines = [
            InvoiceLine(
                line_id="rental",
                description=f"Plan rental - {plan.name}",
                amount=(
                    rental_amount
                    if rental_amount is not None
                    else prorated_rental(plan.rental, subscriber, cycle)
                ),
                taxable=True,
            )
        ]
    lines.extend(adjustments)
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
    if family_discount_amount:
        lines.append(
            InvoiceLine(
                line_id="discount:family",
                description="Family rental discount (10%)",
                amount=-family_discount_amount.quantize(CENT, rounding=ROUND_HALF_UP),
                taxable=True,
                rule_id="FAMILY_RENTAL_DISCOUNT",
            )
        )
    if autopay_discount_amount:
        lines.append(
            InvoiceLine(
                line_id="discount:autopay",
                description="Auto-pay discount",
                amount=-autopay_discount_amount.quantize(CENT, rounding=ROUND_HALF_UP),
                taxable=True,
                rule_id="AUTOPAY_DISCOUNT",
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

    if previous_due:
        lines.append(
            InvoiceLine(
                line_id="previous_due",
                description="Previous dues",
                amount=previous_due.quantize(CENT, rounding=ROUND_HALF_UP),
                taxable=False,
                rule_id="PREVIOUS_DUE",
            )
        )
    if late_fee:
        lines.append(
            InvoiceLine(
                line_id="late_fee",
                description="Late fee",
                amount=late_fee.quantize(CENT, rounding=ROUND_HALF_UP),
                taxable=False,
                rule_id="LATE_FEE",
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
        previous_due=previous_due.quantize(CENT, rounding=ROUND_HALF_UP),
        late_fee=late_fee.quantize(CENT, rounding=ROUND_HALF_UP),
        amount_due=rounded_total.quantize(CENT),
    )
