"""Scheduled breaks for the CME Globex E-mini Nasdaq-100 contract."""

from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo


def nq_closure_at(at: datetime) -> tuple[datetime, datetime] | None:
    """Return UTC close and reopen times during a regular NQ closure."""
    zone = ZoneInfo("America/New_York")
    local = at.astimezone(zone)
    day, weekday = local.date(), local.weekday()
    if weekday < 4:
        close_day = reopen_day = day
    else:
        close_day = day - timedelta(days=weekday - 4)
        reopen_day = close_day + timedelta(days=2)
    close = datetime.combine(close_day, time(17), zone).astimezone(timezone.utc)
    reopen = datetime.combine(reopen_day, time(18), zone).astimezone(timezone.utc)
    return (close, reopen) if close <= at < reopen else None


def nq_scheduled_gap(previous_end: datetime, next_start: datetime) -> bool:
    """Allow an exact regular closure, with no missing time on either side."""
    return nq_closure_at(previous_end) == (previous_end, next_start)
