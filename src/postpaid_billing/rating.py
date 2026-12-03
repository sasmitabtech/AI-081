from datetime import datetime, time, timedelta
from decimal import Decimal, ROUND_HALF_UP
from typing import Iterable

from .models import (
    AllowanceUse,
    BillingCycle,
    CDR,
    Plan,
    RatedEvent,
    RatingStatus,
    Subscriber,
)

CENT = Decimal("0.01")


def rate_voice_cdrs(
    cdrs: Iterable[CDR],
    subscriber: Subscriber,
    plan: Plan,
    cycle: BillingCycle,
) -> list[RatedEvent]:
    if subscriber.plan_id != plan.plan_id:
        raise ValueError("subscriber plan_id does not match the supplied plan")

    ordered_cdrs = sorted(cdrs, key=lambda cdr: (cdr.started_at, cdr.cdr_id))
    remaining_seconds = plan.voice_allowance_seconds
    results: list[RatedEvent] = []
    boundary = datetime.combine(
        cycle.end_date + timedelta(days=1),
        time.min,
        tzinfo=ordered_cdrs[0].started_at.tzinfo if ordered_cdrs else None,
    )

    for cdr in ordered_cdrs:
        if cdr.subscriber_id != subscriber.subscriber_id:
            raise ValueError(f"CDR {cdr.cdr_id} belongs to another subscriber")
        if cdr.destination_type not in ("LOCAL", "STD"):
            raise ValueError(
                f"CDR {cdr.cdr_id}: Milestone 1 supports LOCAL and STD voice only"
            )
        if cdr.duration_seconds <= 0:
            raise ValueError(f"CDR {cdr.cdr_id}: duration_seconds must be positive")
        if not cycle.start_date <= cdr.started_at.date() <= cycle.end_date:
            raise ValueError(f"CDR {cdr.cdr_id} is outside billing cycle {cycle.cycle_id}")
        if cdr.started_at + timedelta(seconds=cdr.duration_seconds) > boundary:
            raise ValueError(
                f"CDR {cdr.cdr_id} crosses a cycle boundary; supported in a later milestone"
            )

        allowance_used = min(remaining_seconds, cdr.duration_seconds)
        remaining_seconds -= allowance_used
        chargeable_seconds = cdr.duration_seconds - allowance_used
        rate = (
            plan.rate_card.local_per_minute
            if cdr.destination_type == "LOCAL"
            else plan.rate_card.std_per_minute
        )
        charge = (
            rate * Decimal(chargeable_seconds) / Decimal(60)
        ).quantize(CENT, rounding=ROUND_HALF_UP)
        rule_id = (
            f"VOICE_{cdr.destination_type}_OOB"
            if chargeable_seconds
            else f"VOICE_{cdr.destination_type}_ALLOWANCE"
        )
        results.append(
            RatedEvent(
                cdr_id=cdr.cdr_id,
                segment_index=0,
                subscriber_id=subscriber.subscriber_id,
                cycle_id=cycle.cycle_id,
                occurred_at=cdr.started_at,
                charge=charge,
                allowance_consumed=AllowanceUse(voice_seconds=allowance_used),
                rule_id=rule_id,
                status=RatingStatus.ACCEPTED,
                raw_voice_seconds=cdr.duration_seconds,
            )
        )
    return results
