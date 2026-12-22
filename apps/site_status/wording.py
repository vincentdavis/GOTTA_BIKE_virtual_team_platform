"""Short English for times and counts, as the status page says them.

Django's ``timesince`` and ``naturaltime`` give two units ("1 week, 3 days"), which is more
precision than "is this fresh?" needs and wraps in a narrow column.
"""

from datetime import datetime, timedelta

from django.utils import timezone


def plural(count: int, noun: str) -> str:
    """Count something.

    Args:
        count: How many.
        noun: Its singular, taking a plain "s".

    Returns:
        For example "1 rider" or "1,960 riders".

    """
    return f"{count:,} {noun}" if count == 1 else f"{count:,} {noun}s"


def span(length: timedelta) -> str:
    """Say how long something is, in one unit, to the nearest.

    Args:
        length: The time.

    Returns:
        For example "6 minutes", "14 hours" or "10 days".

    """
    minutes = max(1, int(length.total_seconds() // 60))
    if minutes < 60:
        return plural(minutes, "minute")
    hours = round(minutes / 60)
    return plural(hours, "hour") if hours < 48 else plural(round(hours / 24), "day")


def ago(at: datetime) -> str:
    """Say how long ago something happened.

    Args:
        at: When it did.

    Returns:
        For example "just now" or "14 hours ago".

    """
    age = timezone.now() - at
    return "just now" if age < timedelta(minutes=1) else f"{span(age)} ago"


def every(interval: timedelta) -> str:
    """Say how often something happens.

    Args:
        interval: The time between two.

    Returns:
        "daily", or for example "every 6 hours".

    """
    return "daily" if interval == timedelta(days=1) else f"every {span(interval)}"
