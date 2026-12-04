"""Shared CST clock, kept free of database imports."""

from datetime import datetime, timedelta, timezone

CST = timezone(timedelta(hours=8))


def now():
    return datetime.now(CST)
