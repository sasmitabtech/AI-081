import json
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from .models import (
    Booster,
    CDR,
    Family,
    Payment,
    Plan,
    PlanChange,
    RateCard,
    Subscriber,
)


@dataclass(frozen=True)
class CommandFile:
    billing_date: date
    plans: dict[str, Plan]
    subscribers: dict[str, Subscriber]
    families: dict[str, Family]
    cdrs: tuple[CDR, ...]
    plan_changes: tuple[PlanChange, ...] = ()
    boosters: tuple[Booster, ...] = ()
    payments: tuple[Payment, ...] = ()

    @property
    def plan(self) -> Plan:
        return next(iter(self.plans.values()))

    @property
    def subscriber(self) -> Subscriber:
        return next(iter(self.subscribers.values()))


def _object(value: Any, label: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError(f"{label} must be a JSON object")
    return value


def _array(data: dict[str, Any], key: str, required: bool = True) -> list[Any]:
    value = data.get(key, [] if not required else None)
    if not isinstance(value, list):
        raise ValueError(f"{key} must be a JSON array")
    return value


def _required(data: dict[str, Any], key: str, label: str) -> Any:
    if key not in data:
        raise ValueError(f"{label} is missing required field {key!r}")
    return data[key]


def _text(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be a non-empty string")
    return value.strip()


def _money(value: Any, label: str, default: Any = None) -> Decimal:
    if value is None and default is not None:
        value = default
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


def _boolean(value: Any, label: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{label} must be a boolean")
    return value


def _date(value: Any, label: str) -> date:
    try:
        return date.fromisoformat(_text(value, label))
    except ValueError as error:
        raise ValueError(f"{label} must use YYYY-MM-DD format") from error


def _timestamp(value: Any, label: str, target_timezone: timezone) -> datetime:
    try:
        value_text = _text(value, label)
        if value_text.endswith("Z"):
            value_text = f"{value_text[:-1]}+00:00"
        parsed = datetime.fromisoformat(value_text)
    except ValueError as error:
        raise ValueError(f"{label} must be an ISO-8601 timestamp") from error
    if parsed.tzinfo is None:
        raise ValueError(f"{label} must include a timezone offset")
    return parsed.astimezone(target_timezone)


def _convert_size(
    record: dict[str, Any],
    bytes_key: str,
    unit_key: str,
    label: str,
    multiplier: int = 1_000_000,
) -> int:
    if bytes_key in record:
        return _integer(record[bytes_key], f"{label}.{bytes_key}")
    if unit_key in record:
        amount = _money(record[unit_key], f"{label}.{unit_key}")
        size = amount * Decimal(multiplier)
        if size != size.to_integral_value():
            raise ValueError(f"{label}.{unit_key} must resolve to whole bytes")
        return int(size)
    return 0


def parse_command_data(data: Any) -> CommandFile:
    root = _object(data, "command file")
    billing_date = _date(_required(root, "billing_date", "command file"), "billing_date")
    offset_minutes = _integer(root.get("billing_timezone_offset_minutes", 330),
                              "billing_timezone_offset_minutes", -720)
    if offset_minutes > 840:
        raise ValueError("billing_timezone_offset_minutes must not exceed 840")
    target_timezone = timezone(timedelta(minutes=offset_minutes))

    plan_records = _array(root, "plans")
    subscriber_records = _array(root, "subscribers")
    if not plan_records or not subscriber_records:
        raise ValueError("plans and subscribers must each contain at least one record")

    plans: dict[str, Plan] = {}
    for index, value in enumerate(plan_records):
        label = f"plans[{index}]"
        item = _object(value, label)
        plan_id = _text(_required(item, "plan_id", label), f"{label}.plan_id")
        if plan_id in plans:
            raise ValueError(f"duplicate plan_id {plan_id!r}")
        isd = item.get("isd_rates_per_minute", {"USA": "6", "UK": "9", "UAE": "12"})
        if not isinstance(isd, dict):
            raise ValueError(f"{label}.isd_rates_per_minute must be an object")
        isd_rates = {
            _text(country, f"{label}.isd country").upper(): _money(rate, f"{label}.isd rate")
            for country, rate in isd.items()
        }
        local_rate = _money(
            _required(item, "local_rate_per_minute", label),
            f"{label}.local_rate_per_minute",
        )
        std_rate = _money(item.get("std_rate_per_minute", local_rate),
                          f"{label}.std_rate_per_minute")
        allowance_minutes = _money(item.get("voice_allowance_minutes", 0),
                                   f"{label}.voice_allowance_minutes")
        allowance_seconds = allowance_minutes * 60
        if allowance_seconds != allowance_seconds.to_integral_value():
            raise ValueError(f"{label}.voice_allowance_minutes must resolve to whole seconds")
        data_bytes = _convert_size(
            item, "data_allowance_bytes", "data_allowance_gb", label, 1_000_000_000
        )
        plans[plan_id] = Plan(
            plan_id=plan_id,
            name=_text(item.get("name", plan_id), f"{label}.name"),
            rental=_money(_required(item, "monthly_rental", label),
                          f"{label}.monthly_rental"),
            voice_allowance_seconds=int(allowance_seconds),
            data_allowance_bytes=data_bytes,
            sms_allowance_count=_integer(item.get("sms_allowance_count", 0),
                                         f"{label}.sms_allowance_count"),
            fup_speed_kbps=_integer(item.get("fup_speed_kbps", 64),
                                    f"{label}.fup_speed_kbps", 1),
            fup_higher_plan_id=(
                _text(item["fup_higher_plan_id"], f"{label}.fup_higher_plan_id")
                if item.get("fup_higher_plan_id") is not None
                else None
            ),
            rate_card=RateCard(
                local_per_minute=local_rate,
                std_per_minute=std_rate,
                isd_per_minute_by_country=isd_rates,
                premium_per_minute=_money(item.get("premium_rate_per_minute", "5"),
                                          f"{label}.premium_rate_per_minute"),
                roaming_data_per_mb=_money(item.get("roaming_rate_per_mb", "0.25"),
                                           f"{label}.roaming_rate_per_mb"),
                sms_domestic=(
                    _money(item["sms_domestic_rate"], f"{label}.sms_domestic_rate")
                    if "sms_domestic_rate" in item else None
                ),
                sms_international=(
                    _money(item["sms_international_rate"], f"{label}.sms_international_rate")
                    if "sms_international_rate" in item else None
                ),
            ),
        )

    subscribers: dict[str, Subscriber] = {}
    for index, value in enumerate(subscriber_records):
        label = f"subscribers[{index}]"
        item = _object(value, label)
        subscriber_id = _text(_required(item, "subscriber_id", label),
                              f"{label}.subscriber_id")
        if subscriber_id in subscribers:
            raise ValueError(f"duplicate subscriber_id {subscriber_id!r}")
        plan_id = _text(_required(item, "plan_id", label), f"{label}.plan_id")
        if plan_id not in plans:
            raise ValueError(f"{label} references unknown plan {plan_id!r}")
        cycle_day = _integer(_required(item, "cycle_start_day", label),
                             f"{label}.cycle_start_day", 1)
        if cycle_day not in (1, 11, 21):
            raise ValueError("cycle_start_day must be 1, 11, or 21")
        credit_limit = (
            _money(item["credit_limit"], f"{label}.credit_limit")
            if item.get("credit_limit") is not None else None
        )
        family_id = item.get("family_id")
        subscribers[subscriber_id] = Subscriber(
            subscriber_id=subscriber_id,
            plan_id=plan_id,
            cycle_start_day=cycle_day,
            activated_on=_date(_required(item, "activated_on", label),
                               f"{label}.activated_on"),
            deactivated_on=(
                _date(item["deactivated_on"], f"{label}.deactivated_on")
                if item.get("deactivated_on") else None
            ),
            family_id=_text(family_id, f"{label}.family_id") if family_id else None,
            autopay=_boolean(item.get("autopay", False), f"{label}.autopay"),
            credit_limit=credit_limit,
        )
        if (
            subscribers[subscriber_id].deactivated_on is not None
            and subscribers[subscriber_id].deactivated_on
            <= subscribers[subscriber_id].activated_on
        ):
            raise ValueError(f"{label}.deactivated_on must be after activation")

    families: dict[str, Family] = {}
    family_members: set[str] = set()
    for index, value in enumerate(_array(root, "families", required=False)):
        label = f"families[{index}]"
        item = _object(value, label)
        family_id = _text(_required(item, "family_id", label), f"{label}.family_id")
        if family_id in families:
            raise ValueError(f"duplicate family_id {family_id!r}")
        primary = _text(_required(item, "primary_subscriber_id", label),
                        f"{label}.primary_subscriber_id")
        addons_value = item.get("addon_subscriber_ids", [])
        if not isinstance(addons_value, list):
            raise ValueError(f"{label}.addon_subscriber_ids must be an array")
        addons = tuple(_text(member, f"{label}.addon_subscriber_ids")
                       for member in addons_value)
        if len(addons) > 4 or primary in addons or len(set(addons)) != len(addons):
            raise ValueError(f"{label} must have one primary and at most four unique add-on lines")
        members = (primary, *addons)
        if any(member not in subscribers for member in members):
            raise ValueError(f"{label} references an unknown subscriber")
        if family_members.intersection(members):
            raise ValueError(f"{label} contains a subscriber already in another family")
        family_members.update(members)
        for member in members:
            if subscribers[member].family_id not in (None, family_id):
                raise ValueError(f"subscriber {member!r} has conflicting family_id")
            if subscribers[member].cycle_start_day != subscribers[primary].cycle_start_day:
                raise ValueError("all family lines must use the same billing cycle start day")
            if subscribers[member].family_id is None:
                subscribers[member] = replace(subscribers[member], family_id=family_id)
        families[family_id] = Family(family_id, primary, addons)

    for subscriber in subscribers.values():
        if subscriber.family_id and subscriber.subscriber_id not in family_members:
            raise ValueError(
                f"subscriber {subscriber.subscriber_id!r} references an unregistered family"
            )
    for plan in plans.values():
        if plan.fup_higher_plan_id and plan.fup_higher_plan_id not in plans:
            raise ValueError(f"plan {plan.plan_id!r} references an unknown FUP plan")
        if (
            plan.fup_higher_plan_id
            and plans[plan.fup_higher_plan_id].rental <= plan.rental
        ):
            raise ValueError(f"plan {plan.plan_id!r} FUP target must have higher rental")

    cdrs: list[CDR] = []
    seen_cdr_ids: set[str] = set()
    for index, value in enumerate(_array(root, "cdrs", required=False)):
        label = f"cdrs[{index}]"
        item = _object(value, label)
        cdr_id = _text(_required(item, "cdr_id", label), f"{label}.cdr_id")
        if cdr_id in seen_cdr_ids:
            raise ValueError(f"duplicate cdr_id {cdr_id!r}")
        seen_cdr_ids.add(cdr_id)
        subscriber_id = _text(_required(item, "subscriber_id", label),
                              f"{label}.subscriber_id")
        if subscriber_id not in subscribers:
            raise ValueError(f"{label} references unknown subscriber {subscriber_id!r}")
        kind = _text(item.get("type", "VOICE"), f"{label}.type").upper()
        if kind not in ("VOICE", "DATA", "SMS"):
            raise ValueError(f"{label}.type must be VOICE, DATA, or SMS")
        destination = _text(item.get("destination_type", "LOCAL"),
                            f"{label}.destination_type").upper()
        timestamp = _timestamp(
            item.get("timestamp", item.get("started_at")), f"{label}.timestamp",
            target_timezone,
        )
        received = (
            _timestamp(item["received_at"], f"{label}.received_at", target_timezone)
            if item.get("received_at") else None
        )
        duration = _integer(item.get("duration_seconds", 0),
                            f"{label}.duration_seconds", 0)
        data_bytes = _convert_size(item, "data_bytes", "data_mb", label)
        if kind == "VOICE" and duration <= 0:
            raise ValueError(f"{label}.duration_seconds must be positive for voice")
        if kind == "DATA" and data_bytes <= 0:
            raise ValueError(f"{label} must specify positive data_bytes or data_mb")
        if kind == "SMS" and destination not in ("DOMESTIC", "INTERNATIONAL"):
            raise ValueError(f"{label}.destination_type must be DOMESTIC or INTERNATIONAL for SMS")
        cdrs.append(CDR(
            cdr_id=cdr_id,
            subscriber_id=subscriber_id,
            started_at=timestamp,
            received_at=received,
            kind=kind,
            duration_seconds=duration,
            destination_type=destination,
            data_bytes=data_bytes,
            roaming=_boolean(item.get("roaming", False), f"{label}.roaming"),
            destination_country=(
                _text(item["country"], f"{label}.country").upper()
                if item.get("country") else None
            ),
        ))

    plan_changes: list[PlanChange] = []
    seen_change_ids: set[str] = set()
    for index, value in enumerate(_array(root, "plan_changes", required=False)):
        label = f"plan_changes[{index}]"
        item = _object(value, label)
        subscriber_id = _text(_required(item, "subscriber_id", label),
                              f"{label}.subscriber_id")
        plan_id = _text(_required(item, "plan_id", label), f"{label}.plan_id")
        if subscriber_id not in subscribers or plan_id not in plans:
            raise ValueError(f"{label} references an unknown subscriber or plan")
        change_id = _text(item.get("change_id", f"CHANGE-{index + 1}"),
                          f"{label}.change_id")
        if change_id in seen_change_ids:
            raise ValueError(f"duplicate change_id {change_id!r}")
        seen_change_ids.add(change_id)
        plan_changes.append(PlanChange(
            change_id=change_id,
            subscriber_id=subscriber_id,
            effective_on=_date(_required(item, "effective_on", label),
                               f"{label}.effective_on"),
            plan_id=plan_id,
        ))

    boosters: list[Booster] = []
    seen_booster_ids: set[str] = set()
    for index, value in enumerate(_array(root, "boosters", required=False)):
        label = f"boosters[{index}]"
        item = _object(value, label)
        subscriber_id = _text(_required(item, "subscriber_id", label),
                              f"{label}.subscriber_id")
        if subscriber_id not in subscribers:
            raise ValueError(f"{label} references an unknown subscriber")
        booster_id = _text(item.get("booster_id", f"BOOSTER-{index + 1}"),
                           f"{label}.booster_id")
        if booster_id in seen_booster_ids:
            raise ValueError(f"duplicate booster_id {booster_id!r}")
        seen_booster_ids.add(booster_id)
        boosters.append(Booster(
            booster_id=booster_id,
            subscriber_id=subscriber_id,
            purchased_at=_timestamp(_required(item, "purchased_at", label),
                                    f"{label}.purchased_at", target_timezone),
            price=_money(item.get("price", "199"), f"{label}.price"),
            data_bytes=_integer(item.get("data_bytes", 10_000_000_000),
                                f"{label}.data_bytes", 1),
            validity_days=_integer(item.get("validity_days", 31),
                                    f"{label}.validity_days", 1),
        ))

    payments: list[Payment] = []
    seen_payment_ids: set[str] = set()
    for index, value in enumerate(_array(root, "payments", required=False)):
        label = f"payments[{index}]"
        item = _object(value, label)
        subscriber_id = _text(_required(item, "subscriber_id", label),
                              f"{label}.subscriber_id")
        if subscriber_id not in subscribers:
            raise ValueError(f"{label} references an unknown subscriber")
        payment_id = _text(item.get("payment_id", f"PAYMENT-{index + 1}"),
                           f"{label}.payment_id")
        if payment_id in seen_payment_ids:
            raise ValueError(f"duplicate payment_id {payment_id!r}")
        seen_payment_ids.add(payment_id)
        amount = _money(_required(item, "amount", label), f"{label}.amount")
        if amount <= 0:
            raise ValueError(f"{label}.amount must be greater than zero")
        payments.append(Payment(
            payment_id=payment_id,
            subscriber_id=subscriber_id,
            paid_at=_timestamp(_required(item, "paid_at", label),
                               f"{label}.paid_at", target_timezone),
            amount=amount,
        ))

    return CommandFile(
        billing_date=billing_date,
        plans=plans,
        subscribers=subscribers,
        families=families,
        cdrs=tuple(cdrs),
        plan_changes=tuple(plan_changes),
        boosters=tuple(boosters),
        payments=tuple(payments),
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
