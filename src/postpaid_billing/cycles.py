import calendar
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP

from .models import BillingCycle, Subscriber

CENT = Decimal("0.01")


def _month_start(year: int, month: int, start_day: int) -> date:
    last_day = calendar.monthrange(year, month)[1]
    return date(year, month, min(start_day, last_day))


def _shift_month(year: int, month: int, offset: int) -> tuple[int, int]:
    month_index = year * 12 + month - 1 + offset
    return month_index // 12, month_index % 12 + 1


def calculate_cycle(subscriber: Subscriber, on_date: date) -> BillingCycle:
    if subscriber.cycle_start_day not in (1, 11, 21):
        raise ValueError("cycle_start_day must be 1, 11, or 21")

    month_offset = 0 if on_date.day >= subscriber.cycle_start_day else -1
    start_year, start_month = _shift_month(
        on_date.year, on_date.month, month_offset
    )
    start = _month_start(start_year, start_month, subscriber.cycle_start_day)
    next_year, next_month = _shift_month(start.year, start.month, 1)
    next_start = _month_start(next_year, next_month, subscriber.cycle_start_day)
    end = next_start - timedelta(days=1)
    return BillingCycle(
        cycle_id=f"{subscriber.subscriber_id}:{start.isoformat()}",
        subscriber_id=subscriber.subscriber_id,
        start_date=start,
        end_date=end,
    )


def cycle_start_date(on_date: date, start_day: int) -> date:
    if start_day not in (1, 11, 21):
        raise ValueError("cycle_start_day must be 1, 11, or 21")
    offset = 0 if on_date.day >= start_day else -1
    year, month = _shift_month(on_date.year, on_date.month, offset)
    return _month_start(year, month, start_day)


def next_cycle_start(on_date: date, start_day: int) -> date:
    current = cycle_start_date(on_date, start_day)
    year, month = _shift_month(current.year, current.month, 1)
    return _month_start(year, month, start_day)


def prorated_rental(
    monthly_rental: Decimal,
    subscriber: Subscriber,
    cycle: BillingCycle,
) -> Decimal:
    active_start = max(cycle.start_date, subscriber.activated_on)
    active_end = cycle.end_date
    if subscriber.deactivated_on is not None:
        active_end = min(active_end, subscriber.deactivated_on - timedelta(days=1))

    active_days = max(0, (active_end - active_start).days + 1)
    cycle_days = (cycle.end_date - cycle.start_date).days + 1
    return (monthly_rental * Decimal(active_days) / Decimal(cycle_days)).quantize(
        CENT, rounding=ROUND_HALF_UP
    )
