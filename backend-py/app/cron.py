"""A 6-field cron (second minute hour day month weekday), for the schedule of a standing agent."""

from __future__ import annotations

from datetime import date, datetime, timedelta

_FIELD_RANGES = (("second", 0, 59), ("minute", 0, 59), ("hour", 0, 23), ("day", 1, 31), ("month", 1, 12), ("weekday", 0, 7))


def _parse_field(text: str, lo: int, hi: int, name: str) -> set[int]:
    values: set[int] = set()
    for part in text.split(","):
        base, _, step_text = part.partition("/")
        step = int(step_text) if step_text else 1
        if step < 1:
            raise ValueError(f"{name}: step must be at least 1")
        if base == "*":
            start, end = lo, hi
        elif "-" in base:
            a, b = base.split("-", 1)
            start, end = int(a), int(b)
        else:
            start = int(base)
            end = hi if step_text else start
        if not (lo <= start <= hi and lo <= end <= hi and start <= end):
            raise ValueError(f"{name}: '{part}' is outside {lo}-{hi}")
        values.update(range(start, end + 1, step))
    if name == "weekday":
        values = {0 if v == 7 else v for v in values}
    return values


class Cron:
    def __init__(self, expression: str) -> None:
        fields = expression.split()
        if len(fields) != 6:
            raise ValueError("cron needs exactly 6 fields: second minute hour day month weekday")
        parsed = [_parse_field(f, lo, hi, name) for f, (name, lo, hi) in zip(fields, _FIELD_RANGES)]
        self.seconds, self.minutes, self.hours, self.days, self.months, self.weekdays = parsed
        # Vixie-cron rule: if either day field is '*', both must match; otherwise either may.
        self.dom_star = fields[3].startswith("*")
        self.dow_star = fields[5].startswith("*")

    def _day_matches(self, d: date) -> bool:
        if d.month not in self.months:
            return False
        dom_ok = d.day in self.days
        dow_ok = (d.isoweekday() % 7) in self.weekdays
        if self.dom_star or self.dow_star:
            return dom_ok and dow_ok
        return dom_ok or dow_ok

    def next_after(self, after: datetime) -> datetime:
        local_after = after.astimezone().replace(tzinfo=None, microsecond=0)
        start = local_after + timedelta(seconds=1)
        for offset in range(366 * 8):
            d = start.date() + timedelta(days=offset)
            if not self._day_matches(d):
                continue
            for h in sorted(self.hours):
                for m in sorted(self.minutes):
                    for s in sorted(self.seconds):
                        candidate = datetime(d.year, d.month, d.day, h, m, s)
                        if candidate >= start:
                            return candidate.astimezone()
        raise ValueError("cron expression never matches")
