"""Zero-dependency 5-field cron parser and next-fire calculator.

Format: `<minute> <hour> <day-of-month> <month> <day-of-week>`
Supports `*`, `*/step`, `a-b`, `a-b/step`, comma lists, month names
(`JAN`–`DEC`), weekday names (`SUN`–`SAT`), and `0` or `7` for Sunday.
Follows standard Vixie cron semantics: when both day-of-month and
day-of-week are restricted (neither is `*`), a date matches if EITHER
condition holds.
"""

from __future__ import annotations

import calendar
import time
from dataclasses import dataclass
from datetime import datetime, timedelta

_MONTH_NAMES = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}
_DOW_NAMES = {
    "sun": 0, "mon": 1, "tue": 2, "wed": 3, "thu": 4, "fri": 5, "sat": 6,
}
_DOW_LABELS = ("Sundays", "Mondays", "Tuesdays", "Wednesdays", "Thursdays", "Fridays", "Saturdays")


@dataclass(frozen=True)
class CronSpec:
    minutes: frozenset[int]
    hours: frozenset[int]
    days: frozenset[int]
    months: frozenset[int]
    dows: frozenset[int]
    dom_wildcard: bool
    dow_wildcard: bool

    def matches_day(self, year: int, month: int, day: int) -> bool:
        # Python weekday(): Monday=0 .. Sunday=6. Cron dow: Sunday=0, Monday=1 .. Saturday=6.
        py_wd = datetime(year, month, day).weekday()
        cron_dow = (py_wd + 1) % 7
        dom_ok = day in self.days
        dow_ok = cron_dow in self.dows
        if self.dom_wildcard and self.dow_wildcard:
            return True
        if self.dom_wildcard:
            return dow_ok
        if self.dow_wildcard:
            return dom_ok
        return dom_ok or dow_ok


def _parse_atom(token: str, lo: int, hi: int, names: dict[str, int] | None, *, is_dow: bool = False) -> int:
    raw = token.strip().lower()
    if names and raw in names:
        return names[raw]
    if not raw.isdigit():
        raise ValueError(f"Invalid cron value {token!r}")
    val = int(raw)
    if is_dow and val == 7:
        return 0
    if val < lo or val > hi:
        raise ValueError(f"Cron value {val} out of range {lo}..{hi}")
    return val


def _parse_field(
    field_str: str,
    lo: int,
    hi: int,
    *,
    names: dict[str, int] | None = None,
    is_dow: bool = False,
) -> tuple[frozenset[int], bool]:
    s = field_str.strip()
    if not s:
        raise ValueError("Empty cron field")
    wildcard = s == "*"
    out: set[int] = set()

    for part in s.split(","):
        part = part.strip()
        if not part:
            raise ValueError(f"Empty item in cron field {field_str!r}")
        step = 1
        if "/" in part:
            base, step_s = part.split("/", 1)
            if not step_s.isdigit() or int(step_s) <= 0:
                raise ValueError(f"Invalid cron step in {part!r}")
            step = int(step_s)
        else:
            base = part

        if base == "*":
            start, end = lo, hi
        elif "-" in base:
            a_s, b_s = base.split("-", 1)
            start = _parse_atom(a_s, lo, hi, names, is_dow=is_dow)
            # For dow ranges like FRI-SUN or 1-7, keep 7 as 7 for the upper bound before modulo.
            if is_dow and b_s.strip() == "7":
                end = 7
            else:
                end = _parse_atom(b_s, lo, hi, names, is_dow=is_dow)
            if end < start:
                raise ValueError(f"Cron range {base!r} has end < start")
        else:
            start = _parse_atom(base, lo, hi, names, is_dow=is_dow)
            end = hi if "/" in part else start

        for v in range(start, end + 1, step):
            out.add(0 if (is_dow and v == 7) else v)

    if not out:
        raise ValueError(f"Cron field {field_str!r} matched no values")
    return frozenset(out), wildcard


def parse_cron(expr: str) -> CronSpec:
    """Parse a 5-field cron expression or raise ValueError."""
    parts = (expr or "").strip().split()
    if len(parts) != 5:
        raise ValueError("Cron expression must have 5 fields: minute hour day-of-month month day-of-week")
    minutes, _ = _parse_field(parts[0], 0, 59)
    hours, _ = _parse_field(parts[1], 0, 23)
    days, dom_wild = _parse_field(parts[2], 1, 31)
    months, _ = _parse_field(parts[3], 1, 12, names=_MONTH_NAMES)
    dows, dow_wild = _parse_field(parts[4], 0, 6, names=_DOW_NAMES, is_dow=True)
    return CronSpec(
        minutes=minutes,
        hours=hours,
        days=days,
        months=months,
        dows=dows,
        dom_wildcard=dom_wild,
        dow_wildcard=dow_wild,
    )


def validate_cron(expr: str) -> str:
    """Validate and return a whitespace-normalized 5-field cron expression."""
    parse_cron(expr)
    return " ".join(expr.strip().split())


def next_cron_time(expr: str, after: float | None = None) -> float:
    """Return the next local Unix timestamp matching `expr` strictly after `after`."""
    spec = parse_cron(expr)
    base_ts = time.time() if after is None else float(after)
    # Start searching from the next whole minute strictly after base_ts.
    dt = datetime.fromtimestamp(base_ts).replace(second=0, microsecond=0) + timedelta(minutes=1)
    max_year = dt.year + 8  # Covers leap-year cycles (e.g. Feb 29 on a specific weekday).

    sorted_hours = sorted(spec.hours)
    sorted_minutes = sorted(spec.minutes)
    first_hour = sorted_hours[0]
    first_minute = sorted_minutes[0]

    while dt.year <= max_year:
        if dt.month not in spec.months:
            if dt.month == 12:
                dt = dt.replace(year=dt.year + 1, month=1, day=1, hour=first_hour, minute=first_minute)
            else:
                dt = dt.replace(month=dt.month + 1, day=1, hour=first_hour, minute=first_minute)
            continue

        days_in_month = calendar.monthrange(dt.year, dt.month)[1]
        if dt.day > days_in_month or not spec.matches_day(dt.year, dt.month, dt.day):
            dt = (dt.replace(hour=first_hour, minute=first_minute) + timedelta(days=1))
            continue

        if dt.hour not in spec.hours:
            next_h = next((h for h in sorted_hours if h > dt.hour), None)
            if next_h is None:
                dt = dt.replace(hour=first_hour, minute=first_minute) + timedelta(days=1)
            else:
                dt = dt.replace(hour=next_h, minute=first_minute)
            continue

        if dt.minute not in spec.minutes:
            next_m = next((m for m in sorted_minutes if m > dt.minute), None)
            if next_m is None:
                next_h = next((h for h in sorted_hours if h > dt.hour), None)
                if next_h is None:
                    dt = dt.replace(hour=first_hour, minute=first_minute) + timedelta(days=1)
                else:
                    dt = dt.replace(hour=next_h, minute=first_minute)
            else:
                dt = dt.replace(minute=next_m)
            continue

        ts = dt.timestamp()
        if ts > base_ts:
            return ts
        dt += timedelta(minutes=1)

    raise ValueError(f"Cron expression {expr!r} never matches within the next 8 years")


def preview_cron_times(expr: str, count: int = 3, after: float | None = None) -> list[float]:
    """Return the next `count` firing timestamps for `expr`."""
    out: list[float] = []
    cursor = time.time() if after is None else float(after)
    for _ in range(max(0, count)):
        nxt = next_cron_time(expr, after=cursor)
        out.append(nxt)
        cursor = nxt
    return out


def describe_cron(expr: str) -> str:
    """Best-effort human label for common 5-field cron expressions."""
    parts = (expr or "").strip().split()
    if len(parts) != 5:
        return expr
    m, h, dom, mon, dow = parts
    if (dom, mon, dow) == ("*", "*", "*"):
        if m == "*" and h == "*":
            return "Every minute"
        if m.startswith("*/") and h == "*" and m[2:].isdigit():
            n = int(m[2:])
            return "Every minute" if n == 1 else f"Every {n} minutes"
        if m.isdigit() and h == "*":
            return "Every hour" if m == "0" else f"Hourly at :{int(m):02d}"
        if m.isdigit() and h.startswith("*/") and h[2:].isdigit():
            n = int(h[2:])
            return f"Every {n} hours" if m == "0" else f"Every {n} hours at :{int(m):02d}"
        if m.isdigit() and h.isdigit():
            return f"Daily at {int(h):02d}:{int(m):02d}"
    if (dom, mon) == ("*", "*") and m.isdigit() and h.isdigit():
        hhmm = f"{int(h):02d}:{int(m):02d}"
        if dow.lower() in ("1-5", "mon-fri"):
            return f"Weekdays at {hhmm}"
        if dow.lower() in ("0,6", "6,0", "sat,sun", "sun,sat"):
            return f"Weekends at {hhmm}"
        if dow.isdigit() and 0 <= int(dow) <= 7:
            return f"{_DOW_LABELS[int(dow) % 7]} at {hhmm}"
    return " ".join(parts)
