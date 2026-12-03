from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import Enum


@dataclass(frozen=True)
class RateCard:
    local_per_minute: Decimal
    std_per_minute: Decimal


@dataclass(frozen=True)
class Plan:
    plan_id: str
    name: str
    rental: Decimal
    voice_allowance_seconds: int
    rate_card: RateCard


@dataclass(frozen=True)
class Subscriber:
    subscriber_id: str
    plan_id: str
    cycle_start_day: int
    activated_on: date
    deactivated_on: date | None = None


@dataclass(frozen=True)
class CDR:
    cdr_id: str
    subscriber_id: str
    started_at: datetime
    duration_seconds: int
    destination_type: str


@dataclass(frozen=True)
class BillingCycle:
    cycle_id: str
    subscriber_id: str
    start_date: date
    end_date: date


class RatingStatus(str, Enum):
    ACCEPTED = "ACCEPTED"
    CAPPED = "CAPPED"
    REJECTED = "REJECTED"


@dataclass(frozen=True)
class AllowanceUse:
    voice_seconds: int = 0


@dataclass(frozen=True)
class RatedEvent:
    cdr_id: str
    segment_index: int
    subscriber_id: str
    cycle_id: str
    occurred_at: datetime
    charge: Decimal
    allowance_consumed: AllowanceUse
    rule_id: str
    status: RatingStatus
    raw_voice_seconds: int


@dataclass(frozen=True)
class InvoiceLine:
    line_id: str
    description: str
    amount: Decimal
    taxable: bool
    rule_id: str | None = None


@dataclass(frozen=True)
class Invoice:
    invoice_id: str
    subscriber_id: str
    cycle_id: str
    invoice_date: date
    due_date: date
    lines: tuple[InvoiceLine, ...]
    taxable_subtotal: Decimal
    gst: Decimal
    rounding_adjustment: Decimal
    previous_due: Decimal
    late_fee: Decimal
    amount_due: Decimal
