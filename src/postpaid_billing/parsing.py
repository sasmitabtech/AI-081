import json
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from .models import CDR, Plan, RateCard, Subscriber


@dataclass(frozen=True)
class CommandFile:
    billing_date: date
    plan: Plan
    subscriber: Subscriber
    cdrs: tuple[CDR, ...]


def _object(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"{label} must be a JSON object")
    return value


def _required(data: dict[str, Any], key: str, label: str) -> Any:
    if key not in data:
        raise ValueError(f"{label} is missing required field {key!r}")
    return data[key]


def _text(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be a non-empty string")
    return value.strip()


def _money(value: Any, label: str) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (str, int, Decimal)):
        raise ValueError(f"{label} must be a decimal string or number")
    try:
        amount = Decimal(value) if isinstance(value, str) else Decimal(value)
    except InvalidOperation as error:
        raise ValueError(f"{label} must be a valid decimal amount") from error
    if not amount.is_finite() or amount < 0:
        raise ValueError(f"{label} must be a finite nonnegative amount")
    return amount


def _integer(value: Any, label: str, minimum: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ValueError(f"{label} must be an integer of at least {minimum}")
    return value


def _date(value: Any, label: str) -> date:
    try:
        return date.fromisoformat(_text(value, label))
    except ValueError as error:
        raise ValueError(f"{label} must use YYYY-MM-DD format") from error


def _timestamp(value: Any, label: str, offset_minutes: int) -> datetime:
    try:
        parsed = datetime.fromisoformat(_text(value, label))
    except ValueError as error:
        raise ValueError(f"{label} must be an ISO-8601 timestamp") from error
    if parsed.tzinfo is None:
        raise ValueError(f"{label} must include a timezone offset")
    target_timezone = timezone(timedelta(minutes=offset_minutes))
    return parsed.astimezone(target_timezone)


def parse_command_data(data: Any) -> CommandFile:
    root = _object(data, "command file")
    billing_date = _date(_required(root, "billing_date", "command file"), "billing_date")
    offset_minutes = _integer(root.get("billing_timezone_offset_minutes", 330),
                              "billing_timezone_offset_minutes", -720)
    if offset_minutes > 840:
        raise ValueError("billing_timezone_offset_minutes must not exceed 840")

    plans = _required(root, "plans", "command file")
    subscribers = _required(root, "subscribers", "command file")
    cdr_records = _required(root, "cdrs", "command file")
    if not isinstance(plans, list) or len(plans) != 1:
        raise ValueError("Milestone 1 requires exactly one plan")
    if not isinstance(subscribers, list) or len(subscribers) != 1:
        raise ValueError("Milestone 1 requires exactly one subscriber")
    if not isinstance(cdr_records, list):
        raise ValueError("cdrs must be a JSON array")

    plan_data = _object(plans[0], "plans[0]")
    plan_id = _text(_required(plan_data, "plan_id", "plans[0]"), "plan_id")
    allowance_minutes = _money(
        _required(plan_data, "voice_allowance_minutes", "plans[0]"),
        "voice_allowance_minutes",
    )
    allowance_seconds = allowance_minutes * 60
    if allowance_seconds != allowance_seconds.to_integral_value():
        raise ValueError("voice allowance must resolve to a whole number of seconds")
    plan = Plan(
        plan_id=plan_id,
        name=_text(_required(plan_data, "name", "plans[0]"), "plan name"),
        rental=_money(_required(plan_data, "monthly_rental", "plans[0]"),
                      "monthly_rental"),
        voice_allowance_seconds=int(allowance_seconds),
        rate_card=RateCard(
            local_per_minute=_money(
                _required(plan_data, "local_rate_per_minute", "plans[0]"),
                "local_rate_per_minute",
            ),
            std_per_minute=_money(
                plan_data.get(
                    "std_rate_per_minute",
                    _required(plan_data, "local_rate_per_minute", "plans[0]"),
                ),
                "std_rate_per_minute",
            ),
        ),
    )

    subscriber_data = _object(subscribers[0], "subscribers[0]")
    subscriber_id = _text(
        _required(subscriber_data, "subscriber_id", "subscribers[0]"),
        "subscriber_id",
    )
    if _text(_required(subscriber_data, "plan_id", "subscribers[0]"),
             "subscriber plan_id") != plan.plan_id:
        raise ValueError("subscriber references an unknown plan")
    cycle_start_day = _integer(
        _required(subscriber_data, "cycle_start_day", "subscribers[0]"),
        "cycle_start_day",
        1,
    )
    if cycle_start_day not in (1, 11, 21):
        raise ValueError("cycle_start_day must be 1, 11, or 21")
    deactivation_value = subscriber_data.get("deactivated_on")
    subscriber = Subscriber(
        subscriber_id=subscriber_id,
        plan_id=plan.plan_id,
        cycle_start_day=cycle_start_day,
        activated_on=_date(
            _required(subscriber_data, "activated_on", "subscribers[0]"),
            "activated_on",
        ),
        deactivated_on=(
            _date(deactivation_value, "deactivated_on")
            if deactivation_value is not None
            else None
        ),
    )

    cdrs = []
    seen_cdr_ids: set[str] = set()
    for index, record in enumerate(cdr_records):
        label = f"cdrs[{index}]"
        cdr_data = _object(record, label)
        cdr_id = _text(_required(cdr_data, "cdr_id", label), f"{label}.cdr_id")
        if cdr_id in seen_cdr_ids:
            raise ValueError(f"duplicate cdr_id {cdr_id!r}")
        seen_cdr_ids.add(cdr_id)
        cdr_subscriber_id = _text(
            _required(cdr_data, "subscriber_id", label),
            f"{label}.subscriber_id",
        )
        if cdr_subscriber_id != subscriber.subscriber_id:
            raise ValueError(f"{label} references an unknown subscriber")
        kind = _text(_required(cdr_data, "type", label), f"{label}.type").upper()
        if kind != "VOICE":
            raise ValueError(f"{label}: Milestone 1 supports VOICE CDRs only")
        cdrs.append(
            CDR(
                cdr_id=cdr_id,
                subscriber_id=cdr_subscriber_id,
                started_at=_timestamp(
                    _required(cdr_data, "timestamp", label),
                    f"{label}.timestamp",
                    offset_minutes,
                ),
                duration_seconds=_integer(
                    _required(cdr_data, "duration_seconds", label),
                    f"{label}.duration_seconds",
                    1,
                ),
                destination_type=_text(
                    _required(cdr_data, "destination_type", label),
                    f"{label}.destination_type",
                ).upper(),
            )
        )
    return CommandFile(
        billing_date=billing_date,
        plan=plan,
        subscriber=subscriber,
        cdrs=tuple(cdrs),
    )


def read_command_file(path: str | Path) -> CommandFile:
    command_path = Path(path)
    try:
        data = json.loads(
            command_path.read_text(encoding="utf-8"),
            parse_float=Decimal,
        )
    except json.JSONDecodeError as error:
        raise ValueError(f"{command_path}: invalid JSON: {error}") from error
    return parse_command_data(data)
