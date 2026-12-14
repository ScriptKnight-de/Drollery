"""The time zone the app shows times in. One choice for the whole server (Settings > Profile, admins); empty = the server's own
clock. It changes what is shown and when the automatic backup runs, never file names or the stamps in metadata.json."""
from __future__ import annotations

import time
from datetime import datetime
from functools import lru_cache
from zoneinfo import ZoneInfo, available_timezones

from . import accounts

KEY = "timezone"


@lru_cache
def names() -> tuple[str, ...]:
    """The zones offered: UTC and the "Area/City" names."""
    return ("UTC", *sorted(n for n in available_timezones() if "/" in n and not n.startswith(("posix/", "right/", "SystemV/"))))


def chosen() -> str:
    """The zone picked in the settings, or "" (also when the stored one is unknown to this system)."""
    value = accounts.get_setting(KEY) or ""
    return value if value in names() else ""


def choose(name: str) -> bool:
    """Store a zone ("" = the server's clock). False for a name that does not exist."""
    if name and name not in names():
        return False
    accounts.set_setting(KEY, name or None)
    return True


def at(stamp: float) -> datetime:
    """A moment as a date and time in the chosen zone."""
    zone = chosen()
    return datetime.fromtimestamp(stamp, ZoneInfo(zone) if zone else None)


def now() -> datetime:
    return at(time.time())


def abbreviation() -> str:
    """CET, CEST, UTC ... of the zone in use right now."""
    moment = now()
    return (moment if moment.tzinfo else moment.astimezone()).strftime("%Z") or "UTC"
