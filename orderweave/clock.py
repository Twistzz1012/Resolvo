from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone


# Shanghai has no DST; a fixed +08:00 offset works on Windows without tzdata.
LOCAL_TZ = timezone(timedelta(hours=8), name="Asia/Shanghai")


def now_utc() -> datetime:
    """Return now in UTC. ORDERWEAVE_NOW freezes time for tests/evaluation."""
    fixed = os.environ.get("ORDERWEAVE_NOW")
    if fixed:
        return datetime.fromisoformat(fixed).astimezone(timezone.utc)
    return datetime.now(timezone.utc)


def now_local() -> datetime:
    return now_utc().astimezone(LOCAL_TZ)


def iso_utc(dt: datetime | None = None) -> str:
    dt = dt or now_utc()
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def parse_iso(value: str) -> datetime:
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def local_date(dt: datetime):
    return dt.astimezone(LOCAL_TZ).date()
