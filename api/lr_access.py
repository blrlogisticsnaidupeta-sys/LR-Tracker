"""Pure helpers for inclusive LR range authorization."""
import re


def lr_identity(value):
    """Return (year, sequence), or (None, sequence) for numeric sheet bounds."""
    normalized = re.sub(r'\s+', '', str(value or '')).translate(str.maketrans('‐‑‒–—−', '------'))
    if re.fullmatch(r'\d+', normalized):
        return None, int(normalized)
    match = re.fullmatch(r'BLR-?(\d{4})-(\d+)', normalized, re.IGNORECASE)
    return (int(match[1]), int(match[2])) if match else None


def lr_in_range(lr_number, first, last):
    number, start, end = lr_identity(lr_number), lr_identity(first), lr_identity(last)
    if not number or not start or not end:
        return False
    if start[0] is None and end[0] is None:
        return start[1] <= number[1] <= end[1]
    if start[0] is None or end[0] is None or number[0] is None:
        return False
    return start <= number <= end


def user_can_access_lr(user, lr_number):
    return user.get('role') == 'admin' or lr_in_range(lr_number, user.get('lr_from'), user.get('lr_to'))


def next_assigned_lr(user, existing, current_year):
    """Next sequence in the assigned interval; never expose another user's sequence."""
    start, end = lr_identity(user.get('lr_from')), lr_identity(user.get('lr_to'))
    if not start or not end or (start[0] is None) != (end[0] is None) or start > end:
        return None
    year = int(current_year)
    if start[0] is not None:
        year = min(max(year, start[0]), end[0])
    lower = start[1] if start[0] in (None, year) else 1
    upper = end[1] if end[0] in (None, year) else 999999999
    used = [identity[1] for value in existing
            if (identity := lr_identity(value)) and identity[0] == year and user_can_access_lr(user, value)]
    sequence = max(used, default=lower - 1) + 1
    if sequence > upper:
        return None
    candidate = f'BLR-{year}-{sequence:04d}'
    return candidate if user_can_access_lr(user, candidate) else None


def row_is_active(row):
    return len(row) > 33 and str(row[33]).strip().upper() == 'A'
