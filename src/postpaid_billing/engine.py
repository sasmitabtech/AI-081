from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP

from .billing import generate_invoice
from .cycles import calculate_cycle, cycle_start_date, next_cycle_start
from .models import (
    AllowanceUse,
    BillingCycle,
    Booster,
    CDR,
    Family,
    Invoice,
    InvoiceLine,
    Payment,
    Plan,
    PlanChange,
    RatedEvent,
    RatingStatus,
    Subscriber,
)
from .parsing import CommandFile

CENT = Decimal("0.01")
KB_BYTES = 1_000
MB_BYTES = 1_000_000
GB_BYTES = 1_000_000_000
DATA_SESSION_BYTES = 10 * KB_BYTES
BOOSTER_BYTES = 10 * GB_BYTES
BOOSTER_PRICE = Decimal("199.00")
VOICE_PULSE = {"LOCAL": 1, "STD": 1, "ISD": 60, "PREMIUM": 60}


@dataclass(frozen=True)
class BillingRun:
    rated_events: tuple[RatedEvent, ...]
    invoices: tuple[Invoice, ...]
    notices: tuple[str, ...]
    outstanding: dict[str, Decimal]


def _money(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def _ceil_multiple(value: int, multiple: int) -> int:
    return ((value + multiple - 1) // multiple) * multiple


def _cycle_sequence(subscriber: Subscriber, through: date) -> list[BillingCycle]:
    if through < subscriber.activated_on:
        return []
    current = calculate_cycle(subscriber, subscriber.activated_on)
    cycles = []
    while current.start_date <= through:
        cycles.append(current)
        next_start = current.end_date + timedelta(days=1)
        current = calculate_cycle(subscriber, next_start)
    return cycles


def _effective_change_dates(
    subscriber: Subscriber,
    changes: tuple[PlanChange, ...],
    plans: dict[str, Plan],
) -> list[tuple[date, str]]:
    result: list[tuple[date, str]] = []
    current_plan = plans[subscriber.plan_id]
    for change in sorted(
        (item for item in changes if item.subscriber_id == subscriber.subscriber_id),
        key=lambda item: (item.effective_on, item.change_id),
    ):
        target = plans[change.plan_id]
        effective = change.effective_on
        if target.rental < current_plan.rental:
            effective = next_cycle_start(effective, subscriber.cycle_start_day)
        result.append((effective, target.plan_id))
        current_plan = target
    return result


def _plan_on(
    subscriber: Subscriber,
    on_date: date,
    plans: dict[str, Plan],
    changes: list[tuple[date, str]],
    fup_changes: dict[tuple[str, date], str],
) -> Plan:
    transitions = [(effective, 1, changed) for effective, changed in changes]
    transitions.extend(
        (effective, 0, changed)
        for (subscriber_id, effective), changed in fup_changes.items()
        if subscriber_id == subscriber.subscriber_id
    )
    plan_id = subscriber.plan_id
    for effective, _, changed_plan in sorted(transitions):
        if effective <= on_date:
            plan_id = changed_plan
    return plans[plan_id]


def _active_days(subscriber: Subscriber, cycle: BillingCycle) -> int:
    start = max(cycle.start_date, subscriber.activated_on)
    end = cycle.end_date
    if subscriber.deactivated_on is not None:
        end = min(end, subscriber.deactivated_on - timedelta(days=1))
    return max(0, (end - start).days + 1)


def _plan_segments(
    subscriber: Subscriber,
    cycle: BillingCycle,
    plans: dict[str, Plan],
    changes: list[tuple[date, str]],
    fup_changes: dict[tuple[str, date], str],
) -> list[tuple[Plan, int]]:
    counts: dict[str, int] = defaultdict(int)
    for offset in range((cycle.end_date - cycle.start_date).days + 1):
        on_date = cycle.start_date + timedelta(days=offset)
        if on_date < subscriber.activated_on:
            continue
        if subscriber.deactivated_on is not None and on_date >= subscriber.deactivated_on:
            continue
        counts[_plan_on(subscriber, on_date, plans, changes, fup_changes).plan_id] += 1
    return [(plans[plan_id], count) for plan_id, count in counts.items()]


def _prorated_rental(
    segments: list[tuple[Plan, int]],
    cycle: BillingCycle,
) -> Decimal:
    cycle_days = (cycle.end_date - cycle.start_date).days + 1
    amount = Decimal("0")
    for plan, active_days in segments:
        amount += (plan.rental * Decimal(active_days) / Decimal(cycle_days)).quantize(
            CENT, rounding=ROUND_HALF_UP
        )
    return amount


def _weighted_allowance(
    segments: list[tuple[Plan, int]],
    cycle: BillingCycle,
    field: str,
) -> int:
    cycle_days = (cycle.end_date - cycle.start_date).days + 1
    total = sum(
        (Decimal(getattr(plan, field)) * Decimal(days) / Decimal(cycle_days)
         for plan, days in segments),
        Decimal("0"),
    )
    return int(total.quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def _split_cdr(cdr: CDR, subscriber: Subscriber) -> list[tuple[BillingCycle, CDR, int]]:
    if cdr.kind != "VOICE":
        cycle = calculate_cycle(subscriber, cdr.started_at.date())
        return [(cycle, cdr, 0)]
    remaining = cdr.duration_seconds
    cursor = cdr.started_at
    parts = []
    segment_index = 0
    while remaining > 0:
        cycle = calculate_cycle(subscriber, cursor.date())
        boundary = datetime.combine(
            cycle.end_date + timedelta(days=1), time.min, tzinfo=cursor.tzinfo
        )
        available = max(1, int((boundary - cursor).total_seconds()))
        duration = min(remaining, available)
        parts.append((cycle, replace(cdr, started_at=cursor, duration_seconds=duration),
                      segment_index))
        cursor += timedelta(seconds=duration)
        remaining -= duration
        segment_index += 1
    return parts


def _family_cycle_allowances(
    family: Family,
    cycle: BillingCycle,
    subscribers: dict[str, Subscriber],
    plans: dict[str, Plan],
    changes: dict[str, list[tuple[date, str]]],
    fup_changes: dict[tuple[str, date], str],
) -> tuple[int, int, dict[str, int]]:
    members = (family.primary_subscriber_id, *family.addon_subscriber_ids)
    primary = subscribers[family.primary_subscriber_id]
    primary_segments = _plan_segments(primary, cycle, plans,
                                       changes[primary.subscriber_id], fup_changes)
    data_pool = _weighted_allowance(primary_segments, cycle, "data_allowance_bytes")
    voice_pool = 0
    addon_active_days: dict[str, int] = {}
    cycle_days = (cycle.end_date - cycle.start_date).days + 1
    for member_id in members:
        member = subscribers[member_id]
        segments = _plan_segments(member, cycle, plans, changes[member_id], fup_changes)
        voice_pool += _weighted_allowance(segments, cycle, "voice_allowance_seconds")
        if member_id != family.primary_subscriber_id:
            active_days = _active_days(member, cycle)
            addon_active_days[member_id] = active_days
            data_pool += int(
                (Decimal(10 * GB_BYTES) * Decimal(active_days) / Decimal(cycle_days))
                .quantize(Decimal("1"), rounding=ROUND_HALF_UP)
            )
    reserves: dict[str, int] = {}
    for addon_id in family.addon_subscriber_ids:
        active_days = addon_active_days.get(addon_id, 0)
        if active_days:
            reserves[addon_id] = int(
                (Decimal(data_pool) * Decimal(active_days)
                 / Decimal(cycle_days * 5))
                .quantize(Decimal("1"), rounding=ROUND_HALF_UP)
            )
    shared = max(0, data_pool - sum(reserves.values()))
    return voice_pool, shared, reserves


def _event(
    cdr: CDR,
    segment_index: int,
    cycle: BillingCycle,
    charge: Decimal,
    use: AllowanceUse,
    rule_id: str,
    status: RatingStatus,
    *,
    rerate: bool = False,
) -> RatedEvent:
    return RatedEvent(
        cdr_id=cdr.cdr_id,
        segment_index=segment_index,
        subscriber_id=cdr.subscriber_id,
        cycle_id=cycle.cycle_id,
        occurred_at=cdr.started_at,
        charge=_money(charge),
        allowance_consumed=use,
        rule_id=rule_id,
        status=status,
        raw_voice_seconds=cdr.duration_seconds if cdr.kind == "VOICE" else 0,
        raw_data_bytes=cdr.data_bytes if cdr.kind == "DATA" else 0,
        raw_sms_count=1 if cdr.kind == "SMS" else 0,
        rerate=rerate,
    )


def _rate_voice(
    cdr: CDR,
    cycle: BillingCycle,
    segment_index: int,
    plan: Plan,
    state: dict,
    family_state: dict | None,
    credit_barred: bool,
    used_caps: dict,
    subscriber: Subscriber,
) -> tuple[RatedEvent, bool]:
    destination = cdr.destination_type.upper()
    if destination not in VOICE_PULSE:
        raise ValueError(f"CDR {cdr.cdr_id}: unknown voice destination {destination!r}")
    pulse = VOICE_PULSE[destination]
    usage = _ceil_multiple(cdr.duration_seconds, pulse)
    if destination in ("LOCAL", "STD"):
        rate = (
            plan.rate_card.local_per_minute if destination == "LOCAL"
            else plan.rate_card.std_per_minute
        )
    elif destination == "ISD":
        country = (cdr.destination_country or "").upper()
        if country not in plan.rate_card.isd_per_minute_by_country:
            raise ValueError(f"CDR {cdr.cdr_id}: no ISD rate configured for {country!r}")
        rate = plan.rate_card.isd_per_minute_by_country[country]
    else:
        rate = plan.rate_card.premium_per_minute

    if destination == "ISD" and state["isd_barred"]:
        return _event(cdr, segment_index, cycle, Decimal(0), AllowanceUse(),
                      "ISD_BARRED", RatingStatus.REJECTED), credit_barred

    if destination == "PREMIUM":
        allowance = 0
    elif family_state is not None:
        allowance = min(family_state["voice"], usage)
        family_state["voice"] -= allowance
    else:
        allowance = min(state["voice"], usage)
        state["voice"] -= allowance
    chargeable = usage - allowance
    proposed = _money(rate * Decimal(chargeable) / Decimal(60))
    cap_type = "intl" if destination in ("ISD", "PREMIUM") else "oob"
    cap = Decimal("5000") if cap_type == "intl" else plan.rental * 2
    cap_key = (subscriber.subscriber_id, cycle.start_date, cap_type)
    remaining_cap = max(Decimal(0), cap - used_caps[cap_key])
    charge = min(proposed, remaining_cap)
    if credit_barred and charge:
        if destination != "PREMIUM":
            if family_state is not None:
                family_state["voice"] += allowance
            else:
                state["voice"] += allowance
        return _event(cdr, segment_index, cycle, Decimal(0), AllowanceUse(),
                      "CREDIT_LIMIT_BAR", RatingStatus.REJECTED), credit_barred
    if proposed:
        used_caps[cap_key] += charge
    status = RatingStatus.CAPPED if charge < proposed else RatingStatus.ACCEPTED
    if used_caps[cap_key] >= cap:
        state["isd_barred"] = True
    return _event(
        cdr, segment_index, cycle, charge,
        AllowanceUse(
            voice_seconds=allowance,
            family_pool_voice_seconds=allowance if family_state is not None else 0,
        ),
        f"VOICE_{destination}_{'CAP' if status is RatingStatus.CAPPED else ('OOB' if chargeable else 'ALLOWANCE')}",
        status,
    ), credit_barred


def _rate_data(
    cdr: CDR,
    cycle: BillingCycle,
    segment_index: int,
    plan: Plan,
    state: dict,
    family_state: dict | None,
    credit_barred: bool,
    used_caps: dict,
    subscriber: Subscriber,
) -> tuple[RatedEvent, bool]:
    usage = _ceil_multiple(cdr.data_bytes, DATA_SESSION_BYTES)
    state["boosters"] = [
        booster for booster in state["boosters"]
        if booster[1] >= cdr.started_at.date()
    ]
    if cdr.roaming:
        day_key = (subscriber.subscriber_id, cdr.started_at.date())
        daily_remaining = max(0, GB_BYTES - state["roaming_daily"][day_key])
        free = min(usage, daily_remaining)
        state["roaming_daily"][day_key] += free
        excess = usage - free
        proposed = _money(
            Decimal(excess) / Decimal(MB_BYTES) * plan.rate_card.roaming_data_per_mb
        )
        allowance = 0
        rule = "ROAMING_DAILY_FREE" if not excess else "ROAMING_EXCESS"
        family_used = 0
        booster_used = 0
    elif family_state is not None:
        addon_reserve = family_state["reserves"].get(subscriber.subscriber_id, 0)
        reserve_remaining = family_state["reserve_remaining"].get(
            subscriber.subscriber_id, 0
        )
        from_reserve = min(usage, reserve_remaining) if addon_reserve else 0
        family_state["reserve_remaining"][subscriber.subscriber_id] = (
            reserve_remaining - from_reserve
        )
        from_shared = min(usage - from_reserve, family_state["shared"])
        family_state["shared"] -= from_shared
        pool_allowance = from_reserve + from_shared
        booster_allowance = min(
            usage - pool_allowance,
            sum(booster[0] for booster in state["boosters"]),
        )
        remaining_to_consume = booster_allowance
        for booster in state["boosters"]:
            consumed = min(remaining_to_consume, booster[0])
            booster[0] -= consumed
            remaining_to_consume -= consumed
            if remaining_to_consume == 0:
                break
        allowance = pool_allowance + booster_allowance
        family_used = pool_allowance
        booster_used = booster_allowance
        proposed = Decimal(0)
        if allowance < usage:
            rule = "DATA_FUP_THROTTLE"
        elif booster_allowance:
            rule = "DATA_BOOSTER"
        elif pool_allowance:
            rule = "FAMILY_DATA_POOL"
        else:
            rule = "DATA_FUP_THROTTLE"
    else:
        available = state["data"] + sum(booster[0] for booster in state["boosters"])
        allowance = min(usage, available)
        from_plan = min(allowance, state["data"])
        state["data"] -= from_plan
        remaining_to_consume = allowance - from_plan
        booster_used = remaining_to_consume
        for booster in state["boosters"]:
            consumed = min(remaining_to_consume, booster[0])
            booster[0] -= consumed
            remaining_to_consume -= consumed
            if remaining_to_consume == 0:
                break
        family_used = 0
        proposed = Decimal(0)
        rule = (
            "DATA_ALLOWANCE" if from_plan == usage
            else "DATA_BOOSTER" if allowance == usage
            else "DATA_FUP_THROTTLE"
        )

    cap_key = (subscriber.subscriber_id, cycle.start_date, "oob")
    cap = plan.rental * 2
    charge = min(proposed, max(Decimal(0), cap - used_caps[cap_key]))
    if credit_barred and charge:
        if cdr.roaming:
            day_key = (subscriber.subscriber_id, cdr.started_at.date())
            state["roaming_daily"][day_key] -= free
        return _event(cdr, segment_index, cycle, Decimal(0), AllowanceUse(),
                      "CREDIT_LIMIT_BAR", RatingStatus.REJECTED), credit_barred
    if proposed:
        used_caps[cap_key] += charge
    status = RatingStatus.CAPPED if charge < proposed else RatingStatus.ACCEPTED
    if status is RatingStatus.CAPPED:
        rule = "DATA_BILL_SHOCK_CAP"
    return _event(
        cdr, segment_index, cycle, charge,
        AllowanceUse(
            data_bytes=allowance,
            family_pool_bytes=family_used,
            booster_data_bytes=booster_used,
        ),
        rule, status,
    ), credit_barred


def _rate_sms(
    cdr: CDR,
    cycle: BillingCycle,
    segment_index: int,
    plan: Plan,
    state: dict,
    credit_barred: bool,
    used_caps: dict,
    subscriber: Subscriber,
) -> tuple[RatedEvent, bool]:
    if state["sms"] > 0:
        state["sms"] -= 1
        return _event(cdr, segment_index, cycle, Decimal(0),
                      AllowanceUse(sms_count=1), "SMS_ALLOWANCE",
                      RatingStatus.ACCEPTED), credit_barred
    rate = (
        plan.rate_card.sms_domestic
        if cdr.destination_type == "DOMESTIC"
        else plan.rate_card.sms_international
    )
    if rate is None:
        raise ValueError(
            f"CDR {cdr.cdr_id}: {cdr.destination_type.lower()} SMS rate is not configured"
        )
    proposed = _money(rate)
    cap_key = (subscriber.subscriber_id, cycle.start_date, "oob")
    cap = plan.rental * 2
    charge = min(proposed, max(Decimal(0), cap - used_caps[cap_key]))
    if credit_barred and charge:
        return _event(cdr, segment_index, cycle, Decimal(0), AllowanceUse(),
                      "CREDIT_LIMIT_BAR", RatingStatus.REJECTED), credit_barred
    used_caps[cap_key] += charge
    status = RatingStatus.CAPPED if charge < proposed else RatingStatus.ACCEPTED
    return _event(cdr, segment_index, cycle, charge, AllowanceUse(),
                  "SMS_OOB" if status is RatingStatus.ACCEPTED else "SMS_BILL_SHOCK_CAP",
                  status), credit_barred


def _base_invoice_inputs(
    command: CommandFile,
    subscribers: dict[str, Subscriber],
    plans: dict[str, Plan],
    families: dict[str, Family],
    changes: dict[str, list[tuple[date, str]]],
    fup_changes: dict[tuple[str, date], str],
    cycles_by_key: dict[tuple[str, date], BillingCycle],
    events_by_key: dict[tuple[str, date], list[RatedEvent]],
    late_adjustments: dict[tuple[str, date], list[InvoiceLine]],
) -> dict[tuple[str, date], dict]:
    inputs = {}
    for key, cycle in cycles_by_key.items():
        subscriber = subscribers[key[0]]
        if cycle.end_date > command.billing_date:
            continue
        segments = _plan_segments(
            subscriber, cycle, plans, changes[subscriber.subscriber_id], fup_changes
        )
        if not segments:
            continue
        rental = _prorated_rental(segments, cycle)
        cycle_days = (cycle.end_date - cycle.start_date).days + 1
        rental_lines = tuple(
            InvoiceLine(
                line_id=(
                    "rental" if len(segments) == 1
                    else f"rental:{index + 1}:{segment_plan.plan_id}"
                ),
                description=(
                    f"Plan rental - {segment_plan.name}"
                    if len(segments) == 1
                    else f"Plan rental - {segment_plan.name} ({active_days} days)"
                ),
                amount=(segment_plan.rental * Decimal(active_days)
                        / Decimal(cycle_days)).quantize(
                            CENT, rounding=ROUND_HALF_UP
                        ),
                taxable=True,
                rule_id="PLAN_RENTAL",
            )
            for index, (segment_plan, active_days) in enumerate(segments)
        )
        plan = _plan_on(
            subscriber, cycle.end_date, plans,
            changes[subscriber.subscriber_id], fup_changes,
        )
        family_discount = Decimal(0)
        family = families.get(subscriber.family_id) if subscriber.family_id else None
        if family:
            members = (family.primary_subscriber_id, *family.addon_subscriber_ids)
            fully_active = sum(
                subscribers[member].activated_on <= cycle.start_date
                and (subscribers[member].deactivated_on is None
                     or subscribers[member].deactivated_on > cycle.end_date)
                for member in members
            )
            if fully_active >= 3:
                family_discount = _money(rental * Decimal("0.10"))
        autopay_discount = Decimal("50.00") if subscriber.autopay else Decimal(0)
        inputs[key] = {
            "subscriber": subscriber,
            "plan": plan,
            "cycle": cycle,
            "events": tuple(events_by_key.get(key, [])),
            "rental": rental,
            "rental_lines": rental_lines,
            "family_discount": family_discount,
            "autopay_discount": autopay_discount,
            "adjustments": tuple(late_adjustments.get(key, [])),
        }
    return inputs


def _settle_invoices(
    inputs: dict[tuple[str, date], dict],
    payments: tuple[Payment, ...],
    billing_date: date,
) -> tuple[list[Invoice], dict[str, Decimal]]:
    invoices: list[Invoice] = []
    outstanding: dict[str, Decimal] = {}
    for subscriber_id in sorted({key[0] for key in inputs}):
        sub_inputs = sorted(
            ((key, value) for key, value in inputs.items() if key[0] == subscriber_id),
            key=lambda entry: entry[0][1],
        )
        sub_payments = sorted(
            (payment for payment in payments if payment.subscriber_id == subscriber_id),
            key=lambda payment: (payment.paid_at, payment.payment_id),
        )
        payment_index = 0
        buckets: list[dict] = []
        fee_events: list[tuple[datetime, int]] = []
        event_timezone = (
            sub_payments[0].paid_at.tzinfo if sub_payments else timezone.utc
        )
        for index, (_, data) in enumerate(sub_inputs):
            invoice_date = data["cycle"].end_date
            if invoice_date + timedelta(days=16) <= billing_date:
                fee_events.append((
                    datetime.combine(invoice_date + timedelta(days=16), time.min,
                                     tzinfo=event_timezone),
                    index,
                ))
        fee_index = 0

        def apply_payment(payment: Payment) -> None:
            remaining = payment.amount
            for bucket in buckets:
                principal_paid = min(remaining, bucket["principal"])
                bucket["principal"] -= principal_paid
                remaining -= principal_paid
                pending_paid = min(remaining, bucket["pending_fees"])
                bucket["pending_fees"] -= pending_paid
                bucket["fees"] -= pending_paid
                remaining -= pending_paid
                fees_paid = min(remaining, bucket["fees"])
                bucket["fees"] -= fees_paid
                remaining -= fees_paid
                if remaining <= 0:
                    return

        def accrue_fees_until(at: datetime) -> None:
            nonlocal fee_index
            while fee_index < len(fee_events) and fee_events[fee_index][0] <= at:
                fee_time, invoice_index = fee_events[fee_index]
                bucket = buckets[invoice_index]
                balance = bucket["principal"] + bucket["fees"]
                if balance > 0:
                    fee = max(_money(balance * Decimal("0.02")),
                              Decimal("100.00"))
                    bucket["fees"] += fee
                    bucket["pending_fees"] += fee
                fee_index += 1

        for index, (_, data) in enumerate(sub_inputs):
            cycle = data["cycle"]
            invoice_time = datetime.combine(
                cycle.end_date, time.max, tzinfo=event_timezone
            )
            while payment_index < len(sub_payments) and sub_payments[payment_index].paid_at <= invoice_time:
                accrue_fees_until(sub_payments[payment_index].paid_at)
                apply_payment(sub_payments[payment_index])
                payment_index += 1
            accrue_fees_until(invoice_time)
            total_previous = sum(
                (bucket["principal"] + bucket["fees"] for bucket in buckets),
                Decimal(0),
            )
            fee_line = sum(
                (bucket["pending_fees"] for bucket in buckets), Decimal(0)
            )
            previous_due = max(Decimal(0), total_previous - fee_line)
            invoice = generate_invoice(
                data["subscriber"],
                data["plan"],
                cycle,
                data["events"],
                rental_amount=data["rental"],
                rental_lines=data["rental_lines"],
                family_discount_amount=data["family_discount"],
                autopay_discount_amount=data["autopay_discount"],
                previous_due=previous_due,
                late_fee=fee_line,
                adjustments=data["adjustments"],
            )
            invoices.append(invoice)
            for bucket in buckets:
                bucket["pending_fees"] = Decimal(0)
            bucket_amount = invoice.amount_due - previous_due - fee_line
            buckets.append({
                "principal": max(Decimal(0), bucket_amount),
                "fees": Decimal(0),
                "pending_fees": Decimal(0),
            })

        cutoff = datetime.combine(billing_date, time.max, tzinfo=event_timezone)
        while payment_index < len(sub_payments) and sub_payments[payment_index].paid_at <= cutoff:
            accrue_fees_until(sub_payments[payment_index].paid_at)
            apply_payment(sub_payments[payment_index])
            payment_index += 1
        accrue_fees_until(cutoff)
        outstanding[subscriber_id] = sum(
            (bucket["principal"] + bucket["fees"] for bucket in buckets),
            Decimal(0),
        ).quantize(CENT, rounding=ROUND_HALF_UP)
    return invoices, outstanding


def run_billing(command: CommandFile, _calculate_late_adjustments: bool = True) -> BillingRun:
    subscribers = command.subscribers
    plans = command.plans
    changes = {
        subscriber_id: _effective_change_dates(
            subscriber, command.plan_changes, plans
        )
        for subscriber_id, subscriber in subscribers.items()
    }
    families = command.families
    cycles_by_key: dict[tuple[str, date], BillingCycle] = {}
    for subscriber in subscribers.values():
        for cycle in _cycle_sequence(subscriber, command.billing_date):
            cycles_by_key[(subscriber.subscriber_id, cycle.start_date)] = cycle

    arrival_latest: dict[str, datetime] = {}
    late_cdr_ids: set[str] = set()
    notices: list[str] = []
    split_records: dict[tuple[str, date], list[tuple[datetime, str, object, int]]] = defaultdict(list)
    for cdr in command.cdrs:
        if cdr.started_at.date() > command.billing_date:
            continue
        latest = arrival_latest.get(cdr.subscriber_id)
        cdr_cycle = calculate_cycle(subscribers[cdr.subscriber_id], cdr.started_at.date())
        late = (latest is not None and cdr.started_at < latest) or (
            cdr.received_at is not None
            and cdr.received_at.date() > cdr_cycle.end_date
        )
        if late:
            late_cdr_ids.add(cdr.cdr_id)
            notices.append(f"RERATE {cdr.cdr_id}: replaying cycle from event timestamp")
        arrival_latest[cdr.subscriber_id] = max(
            cdr.started_at, latest or cdr.started_at
        )
        subscriber = subscribers[cdr.subscriber_id]
        for cycle, part, segment_index in _split_cdr(cdr, subscriber):
            key = (subscriber.subscriber_id, cycle.start_date)
            cycles_by_key.setdefault(key, cycle)
            split_records[key].append((part.started_at, "CDR", part, segment_index))

    for booster in command.boosters:
        if booster.purchased_at.date() > command.billing_date:
            continue
        subscriber = subscribers[booster.subscriber_id]
        cycle = calculate_cycle(subscriber, booster.purchased_at.date())
        key = (subscriber.subscriber_id, cycle.start_date)
        cycles_by_key.setdefault(key, cycle)
        split_records[key].append((booster.purchased_at, "BOOSTER", booster, 0))
    for payment in command.payments:
        if payment.paid_at.date() > command.billing_date:
            continue
        subscriber = subscribers[payment.subscriber_id]
        cycle = calculate_cycle(subscriber, payment.paid_at.date())
        key = (subscriber.subscriber_id, cycle.start_date)
        cycles_by_key.setdefault(key, cycle)
        split_records[key].append((payment.paid_at, "PAYMENT", payment, 0))

    events_by_key: dict[tuple[str, date], list[RatedEvent]] = defaultdict(list)
    used_caps: dict[tuple[str, date, str], Decimal] = defaultdict(Decimal)
    roaming_daily: dict[tuple[str, date], int] = defaultdict(int)
    credit_running: dict[str, Decimal] = defaultdict(Decimal)
    credit_barred: dict[str, bool] = defaultdict(bool)
    fup_changes: dict[tuple[str, date], str] = {}
    fup_streak: dict[str, int] = defaultdict(int)
    fup_cycles_hit: set[tuple[str, date]] = set()
    late_adjustments: dict[tuple[str, date], list[InvoiceLine]] = defaultdict(list)
    throttle_notices: set[tuple[str, date]] = set()
    rated_events: list[RatedEvent] = []
    grouped_keys: dict[tuple[str, str, date], list[tuple[str, date]]] = defaultdict(list)
    for key, cycle in cycles_by_key.items():
        subscriber = subscribers[key[0]]
        if subscriber.family_id:
            group = ("family", subscriber.family_id, cycle.start_date)
        else:
            group = ("subscriber", subscriber.subscriber_id, cycle.start_date)
        grouped_keys[group].append(key)

    ordered_groups = sorted(grouped_keys.items(), key=lambda item: (item[0][2], item[0][0], item[0][1]))
    for group_key, group_keys in ordered_groups:
        group_keys.sort(key=lambda key: key[0])
        cycle = cycles_by_key[group_keys[0]]
        family = families.get(group_key[1]) if group_key[0] == "family" else None
        family_state = None
        if family is not None:
            voice, shared, reserves = _family_cycle_allowances(
                family, cycle, subscribers, plans, changes, fup_changes
            )
            family_state = {
                "voice": voice,
                "shared": shared,
                "reserves": reserves,
                "reserve_remaining": dict(reserves),
            }

        line_states: dict[tuple[str, date], dict] = {}
        flattened_events = []
        for key in group_keys:
            subscriber_id = key[0]
            subscriber = subscribers[subscriber_id]
            line_cycle = cycles_by_key[key]
            segments = _plan_segments(
                subscriber, line_cycle, plans, changes[subscriber_id], fup_changes
            )
            if not segments:
                continue
            line_states[key] = {
                "voice": _weighted_allowance(segments, line_cycle, "voice_allowance_seconds"),
                "data": _weighted_allowance(segments, line_cycle, "data_allowance_bytes"),
                "sms": _weighted_allowance(segments, line_cycle, "sms_allowance_count"),
                "boosters": [],
                "isd_barred": False,
                "roaming_daily": roaming_daily,
            }
            cycle_rent = _prorated_rental(segments, line_cycle)
            credit_running[subscriber_id] = cycle_rent
            start_plan = _plan_on(
                subscriber, line_cycle.start_date, plans, changes[subscriber_id],
                fup_changes,
            )
            initial_limit = (
                subscriber.credit_limit
                if subscriber.credit_limit is not None
                else max(start_plan.rental * 3, Decimal("3000"))
            )
            if cycle_rent > initial_limit:
                credit_barred[subscriber_id] = True
            for entry in split_records.get(key, []):
                timestamp, event_type, item, segment_index = entry
                if timestamp.date() > command.billing_date:
                    continue
                event_id = getattr(
                    item, "cdr_id",
                    getattr(item, "booster_id", getattr(item, "payment_id", "")),
                )
                priority = {"PAYMENT": 0, "BOOSTER": 1, "CDR": 2}[event_type]
                flattened_events.append(
                    (timestamp, priority, event_id, key, event_type, item, segment_index)
                )

        flattened_events.sort(key=lambda item: (item[0], item[1], item[2]))
        for timestamp, _, _, key, event_type, item, segment_index in flattened_events:
            subscriber_id = key[0]
            subscriber = subscribers[subscriber_id]
            line_cycle = cycles_by_key[key]
            state = line_states[key]
            current_plan = _plan_on(
                subscriber, timestamp.date(), plans, changes[subscriber_id], fup_changes
            )
            limit = (
                subscriber.credit_limit
                if subscriber.credit_limit is not None
                else max(current_plan.rental * 3, Decimal("3000"))
            )
            if event_type == "PAYMENT":
                payment = item
                assert isinstance(payment, Payment)
                credit_running[subscriber_id] = max(
                    Decimal(0), credit_running[subscriber_id] - payment.amount
                )
                if credit_running[subscriber_id] <= limit:
                    credit_barred[subscriber_id] = False
                continue
            if event_type == "BOOSTER":
                booster = item
                assert isinstance(booster, Booster)
                booster_charge = _money(booster.price)
                status = (
                    RatingStatus.REJECTED
                    if credit_barred[subscriber_id] and booster_charge
                    else RatingStatus.ACCEPTED
                )
                if status is RatingStatus.ACCEPTED:
                    expires = min(
                        booster.purchased_at.date() + timedelta(days=booster.validity_days - 1),
                        line_cycle.end_date,
                    )
                    state["boosters"].append([booster.data_bytes, expires])
                    credit_running[subscriber_id] += booster_charge
                    if credit_running[subscriber_id] > limit:
                        credit_barred[subscriber_id] = True
                booster_event = RatedEvent(
                    cdr_id=booster.booster_id,
                    segment_index=0,
                    subscriber_id=subscriber_id,
                    cycle_id=line_cycle.cycle_id,
                    occurred_at=booster.purchased_at,
                    charge=(
                        booster_charge if status is RatingStatus.ACCEPTED
                        else Decimal("0.00")
                    ),
                    allowance_consumed=AllowanceUse(),
                    rule_id="BOOSTER_PURCHASE" if status is RatingStatus.ACCEPTED
                    else "CREDIT_LIMIT_BAR",
                    status=status,
                )
                events_by_key[key].append(booster_event)
                rated_events.append(booster_event)
                continue

            cdr = item
            assert isinstance(cdr, CDR)
            if timestamp.date() < subscriber.activated_on or (
                subscriber.deactivated_on is not None
                and timestamp.date() >= subscriber.deactivated_on
            ):
                result = _event(cdr, segment_index, line_cycle, Decimal(0), AllowanceUse(),
                                "SUBSCRIBER_INACTIVE", RatingStatus.REJECTED)
            elif cdr.kind == "VOICE":
                result, _ = _rate_voice(
                    cdr, line_cycle, segment_index, current_plan, state, family_state,
                    credit_barred[subscriber_id], used_caps, subscriber,
                )
            elif cdr.kind == "DATA":
                result, _ = _rate_data(
                    cdr, line_cycle, segment_index, current_plan, state, family_state,
                    credit_barred[subscriber_id], used_caps, subscriber,
                )
            else:
                result, _ = _rate_sms(
                    cdr, line_cycle, segment_index, current_plan, state,
                    credit_barred[subscriber_id], used_caps, subscriber,
                )

            if result.status is not RatingStatus.REJECTED:
                credit_running[subscriber_id] += result.charge
                if credit_running[subscriber_id] > limit:
                    credit_barred[subscriber_id] = True
            if (
                result.rule_id == "DATA_FUP_THROTTLE"
                and (subscriber_id, line_cycle.start_date) not in throttle_notices
            ):
                notices.append(
                    f"FUP throttle {subscriber_id}: "
                    f"{current_plan.fup_speed_kbps} kbps until {line_cycle.end_date.isoformat()}"
                )
                throttle_notices.add((subscriber_id, line_cycle.start_date))
            if result.rule_id == "DATA_FUP_THROTTLE":
                fup_cycles_hit.add(key)
            if cdr.cdr_id in late_cdr_ids:
                result = replace(result, rerate=True)
            events_by_key[key].append(result)
            rated_events.append(result)

        for key in group_keys:
            subscriber_id = key[0]
            subscriber = subscribers[subscriber_id]
            line_cycle = cycles_by_key[key]
            plan_at_end = _plan_on(
                subscriber, line_cycle.end_date, plans, changes[subscriber_id], fup_changes
            )
            if key in fup_cycles_hit:
                fup_streak[subscriber_id] += 1
            else:
                fup_streak[subscriber_id] = 0
            if fup_streak[subscriber_id] == 3:
                effective = line_cycle.end_date + timedelta(days=1)
                target = plan_at_end.fup_higher_plan_id
                if target:
                    fup_changes[(subscriber_id, effective)] = target
                    notices.append(
                        f"FUP {subscriber_id}: mandatory plan transition to {target} "
                        f"effective {effective.isoformat()}"
                    )
                else:
                    notices.append(
                        f"FUP {subscriber_id}: mandatory higher plan required "
                        f"effective {effective.isoformat()} (target not configured)"
                    )

    if late_cdr_ids and _calculate_late_adjustments:
        baseline_command = replace(
            command,
            cdrs=tuple(cdr for cdr in command.cdrs if cdr.cdr_id not in late_cdr_ids),
        )
        baseline = run_billing(baseline_command, _calculate_late_adjustments=False)
        baseline_events_by_cycle: dict[tuple[str, str], list[RatedEvent]] = defaultdict(list)
        for event in baseline.rated_events:
            baseline_events_by_cycle[(event.subscriber_id, event.cycle_id)].append(event)
        late_cycles = {
            (event.subscriber_id, cycles_by_key[
                (event.subscriber_id, calculate_cycle(
                    subscribers[event.subscriber_id], event.occurred_at.date()
                ).start_date)
            ].start_date)
            for event in rated_events
            if event.cdr_id in late_cdr_ids
            and calculate_cycle(
                subscribers[event.subscriber_id], event.occurred_at.date()
            ).end_date < command.billing_date
        }
        for subscriber_id, cycle_start in late_cycles:
            cycle = cycles_by_key[(subscriber_id, cycle_start)]
            related_members = {subscriber_id}
            family_id = subscribers[subscriber_id].family_id
            if family_id:
                family = families[family_id]
                related_members.update(
                    (family.primary_subscriber_id, *family.addon_subscriber_ids)
                )
            for member_id in related_members:
                member_cycle = cycles_by_key.get((member_id, cycle_start))
                if member_cycle is None:
                    continue
                events_by_key[(member_id, cycle_start)] = list(
                    baseline_events_by_cycle.get(
                        (member_id, member_cycle.cycle_id), []
                    )
                )
                full_charge = sum(
                    (event.charge for event in rated_events
                     if event.subscriber_id == member_id
                     and event.cycle_id == member_cycle.cycle_id),
                    Decimal(0),
                )
                baseline_charge = sum(
                    (event.charge for event in baseline.rated_events
                     if event.subscriber_id == member_id
                     and event.cycle_id == member_cycle.cycle_id),
                    Decimal(0),
                )
                delta = _money(full_charge - baseline_charge)
                if delta or member_id == subscriber_id:
                    next_start = cycle.end_date + timedelta(days=1)
                    late_adjustments[(member_id, next_start)].append(InvoiceLine(
                        line_id=f"late-cdr-adjustment:{cycle_start.isoformat()}",
                        description=f"Late CDR replay adjustment for {cycle_start.isoformat()}",
                        amount=delta,
                        taxable=True,
                        rule_id="LATE_CDR_ADJUSTMENT",
                    ))

    inputs = _base_invoice_inputs(
        command, subscribers, plans, families, changes, fup_changes,
        cycles_by_key, events_by_key, late_adjustments,
    )
    invoices, outstanding = _settle_invoices(
        inputs, command.payments, command.billing_date
    )
    for subscriber_id in subscribers:
        outstanding.setdefault(subscriber_id, Decimal("0.00"))
    rated_events.sort(key=lambda event: (
        event.occurred_at, event.subscriber_id, event.cdr_id, event.segment_index
    ))
    return BillingRun(
        tuple(rated_events), tuple(invoices), tuple(notices), outstanding
    )
