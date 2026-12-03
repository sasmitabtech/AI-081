from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from enum import Enum


@dataclass(frozen=True)
class RateCard:
    local_per_minute: Decimal
    std_per_minute: Decimal
    isd_per_minute_by_country: dict[str, Decimal] = field(default_factory=dict)
    premium_per_minute: Decimal = Decimal("5")
    roaming_data_per_mb: Decimal = Decimal("0.25")
    sms_domestic: Decimal | None = None
    sms_international: Decimal | None = None


@dataclass(frozen=True)
class Plan:
    plan_id: str
    name: str
    rental: Decimal
    voice_allowance_seconds: int
    rate_card: RateCard
    data_allowance_bytes: int = 0
    sms_allowance_count: int = 0
    fup_speed_kbps: int = 64
    fup_higher_plan_id: str | None = None


@dataclass(frozen=True)
class Subscriber:
    subscriber_id: str
    plan_id: str
    cycle_start_day: int
    activated_on: date
    deactivated_on: date | None = None
    family_id: str | None = None
    autopay: bool = False
    credit_limit: Decimal | None = None


@dataclass(frozen=True)
class Family:
    family_id: str
    primary_subscriber_id: str
    addon_subscriber_ids: tuple[str, ...]


@dataclass(frozen=True)
class CDR:
    cdr_id: str
    subscriber_id: str
    started_at: datetime
    duration_seconds: int = 0
    destination_type: str = "LOCAL"
    kind: str = "VOICE"
    data_bytes: int = 0
    roaming: bool = False
    destination_country: str | None = None
    received_at: datetime | None = None


@dataclass(frozen=True)
class PlanChange:
    change_id: str
    subscriber_id: str
    effective_on: date
    plan_id: str


@dataclass(frozen=True)
class Booster:
    booster_id: str
    subscriber_id: str
    purchased_at: datetime
    price: Decimal = Decimal("199")
    data_bytes: int = 10_000_000_000
    validity_days: int = 31


@dataclass(frozen=True)
class Payment:
    payment_id: str
    subscriber_id: str
    paid_at: datetime
    amount: Decimal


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
    data_bytes: int = 0
    sms_count: int = 0
    family_pool_bytes: int = 0
    family_pool_voice_seconds: int = 0
    booster_data_bytes: int = 0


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
    raw_voice_seconds: int = 0
    raw_data_bytes: int = 0
    raw_sms_count: int = 0
    rerate: bool = False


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
