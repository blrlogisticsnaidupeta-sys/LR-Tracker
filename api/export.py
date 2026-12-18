"""Export authorized LR records as an Excel-compatible CSV."""
import csv
import re
from datetime import date
from decimal import Decimal, InvalidOperation
from io import StringIO

COLUMNS = [
    ('LR Number', 'lr_number'), ('LR Date', 'lr_date'), ('Vehicle Number', 'vehicle_no'),
    ('Source', 'origin'), ('Destination', 'destination'), ('Freight Amount (INR)', 'freight_amount'),
    ('Booking Amount (INR)', 'booking_amount'), ('Advance (INR)', 'advance_amount'),
    ('Balance (INR)', 'balance_amount'), ('Others (INR)', 'others_amount'),
]
AMOUNTS = {'freight_amount', 'booking_amount', 'advance_amount', 'balance_amount', 'others_amount'}
FILTERS = {
    'lr_number': lambda r: r.get('lr_number'), 'current_status': lambda r: r.get('current_status'),
    'route': lambda r: f"{r.get('origin') or ''} → {r.get('destination') or ''}",
    'consignee': lambda r: r.get('consignee'), 'vehicle_no': lambda r: r.get('vehicle_no'),
    'date': lambda r: r.get('actual_delivery_date') or r.get('eta_date'),
    'needs_review': lambda r: r.get('needs_review'), 'sla_status': lambda r: r.get('sla_status'),
    'balance_amount': lambda r: r.get('balance_amount'),
}


def month_key(record):
    try:
        return date.fromisoformat(str(record.get('lr_date') or '')).strftime('%Y-%m')
    except ValueError:
        return 'undated'


def filtered_records(records, filters):
    if set(filters) - (set(FILTERS) | {'month'}):
        raise ValueError('Unsupported export filter.')
    def matches(record):
        if filters.get('month') and month_key(record) != filters['month']:
            return False
        return all(not query or (str(FILTERS[key](record) if FILTERS[key](record) is not None else '').strip() or '—') == query
                   for key, query in filters.items() if key != 'month')
    result = [record for record in records if matches(record)]
    def natural_lr(record):
        value = str(record.get('lr_number') or '').casefold()
        return [(1, int(part)) if part.isdecimal() else (0, part) for part in re.split(r'(\d+)', value)]
    result.sort(key=natural_lr)
    result.sort(key=lambda r: (month_key(r) != 'undated', month_key(r)), reverse=True)
    return result


def safe_cell(value, amount=False):
    text = '' if value is None else str(value)
    if amount and text.strip():
        try:
            number = Decimal(text.replace(',', '').replace('₹', '').strip())
            if number.is_finite():
                return format(number, 'f')
        except InvalidOperation:
            pass
    # Spreadsheet apps must treat user-entered identifiers and locations as text.
    if text.lstrip().startswith(('=', '+', '-', '@')) or text.startswith(('\t', '\r', '\n')):
        return "'" + text
    return text


def export_csv(records, filters):
    selected = filtered_records(records, filters)
    stream = StringIO(newline='')
    writer = csv.writer(stream)
    writer.writerow([label for label, _ in COLUMNS])
    for record in selected:
        writer.writerow([safe_cell(record.get(field), field in AMOUNTS) for _, field in COLUMNS])
    return ('\ufeff' + stream.getvalue()).encode('utf-8')
