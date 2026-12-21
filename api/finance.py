"""Append-only, admin-reviewed LR finance ledger. Never initiates a bank payment.

The existing Advance column is a legacy balance, not a transaction history.
A confirmed opening entry captures it once. Subsequent payments reduce the
controlled balance only; historical evidence is recorded without deducting twice.
"""
from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal, InvalidOperation
import re
import uuid

from api.lr_access import lr_identity
from api.reports import money as legacy_money

SHEET = "LR Finance Events"
HEADERS = ["Event ID", "LR Number", "Event Type", "Event Date", "Amount INR",
           "Reference", "Note", "Recorded By", "Recorded At UTC", "Reverses Event ID"]
KINDS = {"customer_invoice", "customer_receipt", "transporter_opening",
         "transporter_advance_match", "transporter_payment", "reverse"}
MAX_AMOUNT = Decimal("999999999.99")


def canonical_lr(value):
    identity = lr_identity(value)
    if not identity or identity[0] is None:
        raise ValueError("Use an existing full LR number (BLR-YYYY-NNNN).")
    return f"BLR-{identity[0]}-{identity[1]:04d}"


def amount(value, allow_zero=False):
    text = str(value if value is not None else "").strip()
    if not re.fullmatch(r"\d{1,9}(?:\.\d{1,2})?", text):
        raise ValueError("Enter a valid INR amount with at most two decimal places.")
    try:
        number = Decimal(text).quantize(Decimal(".01"))
    except InvalidOperation:
        raise ValueError("Invalid INR amount.")
    if number > MAX_AMOUNT or number < 0 or (number == 0 and not allow_zero):
        raise ValueError("Amount must be positive (zero is allowed only for an opening or reversal).")
    return number


def iso_date(value):
    text = str(value or "").strip()
    try:
        result = date.fromisoformat(text)
    except ValueError:
        raise ValueError("Use an ISO date (YYYY-MM-DD).")
    if result.isoformat() != text:
        raise ValueError("Use an ISO date (YYYY-MM-DD).")
    return text


def text(value, label, limit, required=False):
    result = str(value or "").strip()
    if len(result) > limit or (required and not result) or any(ord(c) < 32 for c in result):
        raise ValueError(f"{label} must be {'1 to ' if required else 'at most '}{limit} characters, without control characters.")
    return result


def ref_key(kind, reference):
    # Invoice references and customer/transporter bank references belong to
    # different ledgers; a historical payment and new payment share one lane.
    lane = {"customer_invoice": "invoice", "customer_receipt": "incoming",
            "transporter_advance_match": "outgoing", "transporter_payment": "outgoing"}.get(kind)
    return (lane, re.sub(r"\s+", "", reference).casefold()) if lane else None


def parse_events(values):
    if not values or list(values[0]) != HEADERS:
        raise ValueError("Finance tab headers do not match the required schema. No finance totals are available.")
    events = []
    seen = {}
    for idx, raw in enumerate(values[1:], 2):
        if not any(str(x).strip() for x in raw):
            continue
        row = list(raw) + [""] * max(0, len(HEADERS) - len(raw))
        if len(row) > len(HEADERS) and any(str(x).strip() for x in row[len(HEADERS):]):
            raise ValueError(f"Finance row {idx} contains unexpected columns.")
        try:
            event_id = str(uuid.UUID(str(row[0])))
            lr = canonical_lr(row[1])
            kind = str(row[2])
            if kind not in KINDS:
                raise ValueError("Unknown event type.")
            day = iso_date(row[3])
            val = amount(row[4], kind in {"transporter_opening", "reverse"})
            reference = text(row[5], "Reference", 100, kind != "reverse")
            note = text(row[6], "Note", 240, kind == "reverse")
            actor = text(row[7], "Recorded by", 100, True)
            recorded_at = text(row[8], "Recorded at", 40, True)
            reverses = str(uuid.UUID(str(row[9]))) if row[9] else ""
            if kind == "reverse" and (not reverses or val != 0):
                raise ValueError("Invalid reversal.")
            if kind != "reverse" and reverses:
                raise ValueError("Unexpected reversal target.")
            event = dict(id=event_id, lr_number=lr, kind=kind, date=day, amount=val,
                         reference=reference, note=note, actor=actor, recorded_at=recorded_at,
                         reverses=reverses)
            if event_id in seen:
                # Identical retries do not count twice. Any different record with
                # the same id fails closed rather than silently picking a value.
                if any(seen[event_id][k] != event[k] for k in event if k != "recorded_at"):
                    raise ValueError("Conflicting duplicate event ID.")
                continue
            seen[event_id] = event
            events.append(event)
        except (ValueError, TypeError) as exc:
            raise ValueError(f"Invalid finance row {idx}: {exc}") from exc
    effective_events(events)  # Validate references and reversals before displaying totals.
    return events


def effective_events(events):
    by_id = {e["id"]: e for e in events}
    reversed_ids = set()
    for e in events:
        if e["kind"] == "reverse":
            prior = by_id.get(e["reverses"])
            if not prior or prior["kind"] == "reverse" or prior["lr_number"] != e["lr_number"] or prior["id"] in reversed_ids:
                raise ValueError("Finance ledger contains an invalid or duplicate reversal.")
            reversed_ids.add(prior["id"])
    active = [e for e in events if e["kind"] != "reverse" and e["id"] not in reversed_ids]
    refs = [ref_key(e["kind"], e["reference"]) for e in active]
    if any(n > 1 for k, n in Counter(k for k in refs if k).items()):
        raise ValueError("Finance ledger contains duplicate transaction references. Review before using balances.")
    openings = Counter(e["lr_number"] for e in active if e["kind"] == "transporter_opening")
    if any(n > 1 for n in openings.values()):
        raise ValueError("Finance ledger contains more than one active opening per LR.")
    return active, reversed_ids


def unique_records(records):
    grouped = defaultdict(list)
    for row in records:
        try:
            grouped[canonical_lr(row["lr_number"])].append(row)
        except (KeyError, ValueError):
            continue
    return {key: rows[0] for key, rows in grouped.items() if len(rows) == 1}, {key for key, rows in grouped.items() if len(rows) != 1}


def number(value):
    return format(value, "f") if value is not None else None


def summary(records, events):
    active, reversed_ids = effective_events(events)
    by_lr = defaultdict(list)
    for event in active:
        by_lr[event["lr_number"]].append(event)
    unique, duplicate = unique_records(records)
    rows = []
    for lr, record in unique.items():
        entries = by_lr[lr]
        cancelled = str(record.get("current_status", "")).strip().casefold() == "cancelled"
        sums = defaultdict(lambda: Decimal("0.00"))
        for event in entries:
            sums[event["kind"]] += event["amount"]
        invoices = [e for e in entries if e["kind"] == "customer_invoice"]
        opening = next((e for e in entries if e["kind"] == "transporter_opening"), None)
        legacy_advance = legacy_money(record.get("advance_amount"))
        booking = legacy_money(record.get("booking_amount"))
        gross = legacy_money(record.get("freight_amount"))
        others = legacy_money(record.get("others_amount"), True)
        flags = []
        receivable = sums["customer_invoice"] - sums["customer_receipt"] if invoices else None
        payable = None
        if not invoices:
            flags.append("Confirm invoice(s) and historical receipts")
        if not opening:
            flags.append("Confirm opening advance")
        elif legacy_advance is None or legacy_advance != opening["amount"]:
            flags.append("Advance changed since opening; reconcile")
        elif booking is None or booking < 0:
            flags.append("Missing/invalid booking cost")
        elif any(e["kind"] == "transporter_payment" and e["date"] < opening["date"] for e in entries):
            flags.append("New payment predates opening; reconcile")
        else:
            payable = booking - opening["amount"] - sums["transporter_payment"]
        if opening and sums["transporter_advance_match"] > opening["amount"]:
            flags.append("Historical evidence exceeds opening")
            payable = None
        if receivable is not None and receivable < 0:
            flags.append("Customer credit / overpayment")
        if payable is not None and payable < 0:
            flags.append("Transporter credit / overpayment")
        if cancelled:
            flags.append("Cancelled LR: review manually")
        rows.append(dict(lr_number=lr, lr_date=record.get("lr_date", ""), status=record.get("current_status", ""),
                         customer=record.get("consignor", ""), vehicle=record.get("vehicle_no", ""),
                         invoice_total=number(sums["customer_invoice"]) if invoices else None,
                         receipt_total=number(sums["customer_receipt"]), receivable=number(receivable),
                         booking=number(booking), legacy_advance=number(legacy_advance),
                         opening=number(opening["amount"]) if opening else None,
                         matched_advance=number(sums["transporter_advance_match"]),
                         additional_paid=number(sums["transporter_payment"]), payable=number(payable),
                         gross_profit=number(gross + others - booking) if None not in (gross, others, booking) and not cancelled else None,
                         flags=flags))
    rows.sort(key=lambda r: r["lr_number"])
    history = [dict(e, amount=number(e["amount"]), reversed=e["id"] in reversed_ids) for e in reversed(events)]
    unmatched = sorted(set(by_lr) - set(unique))
    return dict(rows=rows, history=history, duplicate_lrs=sorted(duplicate), unmatched_lrs=unmatched)


def make_event(payload, records, events, actor, today, now):
    kind = str(payload.get("kind", ""))
    if kind not in KINDS:
        raise ValueError("Choose a supported finance event type.")
    lr = canonical_lr(payload.get("lr_number"))
    day = iso_date(payload.get("date"))
    if day > today:
        raise ValueError("Use an actual transaction date, not a future date.")
    event_id = str(uuid.UUID(str(payload.get("id", ""))))
    note = text(payload.get("note"), "Note", 240, kind == "reverse")
    reference = text(payload.get("reference"), "Reference", 100, kind not in {"reverse"})
    val = amount(payload.get("amount"), kind in {"transporter_opening", "reverse"})
    reverses = str(uuid.UUID(str(payload["reverses"]))) if payload.get("reverses") else ""
    candidate = dict(id=event_id, lr_number=lr, kind=kind, date=day, amount=val, reference=reference,
                     note=note, actor=actor, recorded_at=now, reverses=reverses)
    for prior in events:
        if prior["id"] == event_id:
            if all(prior[k] == candidate[k] for k in candidate if k != "recorded_at"):
                return prior, False
            raise ValueError("This event ID was already used for a different entry.")
    unique, duplicate = unique_records(records)
    active, _ = effective_events(events)
    own = [e for e in active if e["lr_number"] == lr]
    record = unique.get(lr)
    if kind != "reverse":
        if not record or lr in duplicate:
            raise ValueError("Select one unique active LR before recording payments.")
        if str(record.get("current_status", "")).strip().casefold() == "cancelled":
            raise ValueError("Cancelled LR: review before recording new financial events.")
        if reverses:
            raise ValueError("Only a reversal may include a target event.")
    if kind == "reverse":
        prior = next((e for e in own if e["id"] == reverses), None)
        if not prior or val != 0:
            raise ValueError("Select an unreversed event and explain the correction.")
        if prior["kind"] == "transporter_opening" and any(e["kind"] in {"transporter_payment", "transporter_advance_match"} for e in own):
            raise ValueError("Reverse related transporter payment/evidence entries before reversing the opening.")
        if day < prior["date"]:
            raise ValueError("Reversal date cannot precede the original event.")
    if kind == "transporter_opening":
        legacy = legacy_money(record.get("advance_amount"))
        # Blank isn't evidence of zero; correct the source through the existing
        # LR workflow before confirming an opening.
        if legacy is None or val != legacy:
            raise ValueError("Opening must equal a valid, explicitly recorded tracker advance.")
        if any(e["kind"] == kind for e in own):
            raise ValueError("An opening already exists for this LR.")
    if kind in {"transporter_payment", "transporter_advance_match"}:
        opening = next((e for e in own if e["kind"] == "transporter_opening"), None)
        if not opening or legacy_money(record.get("advance_amount")) != opening["amount"]:
            raise ValueError("Confirm and reconcile the opening advance before recording transporter payments.")
        if kind == "transporter_payment" and day < opening["date"]:
            raise ValueError("A new payment cannot predate the opening. Use historical advance evidence instead.")
        if kind == "transporter_advance_match":
            if day > opening["date"]:
                raise ValueError("Historical evidence cannot postdate the opening.")
            if sum(e["amount"] for e in own if e["kind"] == kind) + val > opening["amount"]:
                raise ValueError("Historical evidence exceeds the confirmed opening.")
    key = ref_key(kind, reference)
    if key and any(ref_key(e["kind"], e["reference"]) == key for e in active):
        raise ValueError("This reference is already recorded. Verify it rather than allocating it twice. Split payments require separate reconciliation.")
    effective_events(events + [candidate])
    return candidate, True


def event_row(event):
    return [event["id"], event["lr_number"], event["kind"], event["date"], number(event["amount"]),
            event["reference"], event["note"], event["actor"], event["recorded_at"], event["reverses"]]
