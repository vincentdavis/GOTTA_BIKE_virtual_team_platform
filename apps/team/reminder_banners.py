"""Hiding a reminder banner for the rest of the day.

The two verification reminders in ``base.html`` (the rider's own, and a captain's squad-mates)
sit above the page on every screen, so each can be closed. Closing hides that one until the
rider's next day, in their own timezone, or until it has something new to say: a second
verification starts to expire, one that was expiring has expired, another squad-mate needs
attention.

Kept in the session, like the Zwift prompt's dismissal: no model field and nothing to retain. It
is per browser, so a rider who closes a banner on their phone still sees it on their laptop.
"""

from typing import TYPE_CHECKING

from django.utils import timezone

if TYPE_CHECKING:
    from datetime import date

    from django.http import HttpRequest

#: Session key: ``{banner: {"day": the rider's date when they closed it, "items": what it said}}``.
HIDDEN_SESSION_KEY = "reminder_banners_hidden"

OWN_BANNER = "verification"
SQUAD_BANNER = "squad"


def _today_for(user) -> date:
    """Return today's date where the rider is, or in UTC when they have set no timezone.

    Args:
        user: The signed-in user.

    Returns:
        The local date.

    """
    # Local import: apps.events imports from apps.team, so a module-level one could close the loop.
    from apps.events.series import zone

    return timezone.now().astimezone(zone(user.timezone)).date()


def hide_until_tomorrow(request: HttpRequest, banner: str, items: list) -> None:
    """Hide a banner for the rest of the rider's day.

    Args:
        request: The rider's request.
        banner: ``OWN_BANNER`` or ``SQUAD_BANNER``.
        items: What the banner is about now, so that anything new brings it back.

    """
    hidden = dict(request.session.get(HIDDEN_SESSION_KEY, {}))
    hidden[banner] = {"day": _today_for(request.user).isoformat(), "items": list(items)}
    request.session[HIDDEN_SESSION_KEY] = hidden


def is_hidden(request: HttpRequest, banner: str, items: list) -> bool:
    """Whether the rider closed this banner today and it has nothing new to say.

    Args:
        request: The rider's request.
        banner: ``OWN_BANNER`` or ``SQUAD_BANNER``.
        items: What the banner is about now.

    Returns:
        True to leave the banner out of the page.

    """
    session = getattr(request, "session", None)
    closed = session.get(HIDDEN_SESSION_KEY, {}).get(banner) if session is not None else None
    if not closed or not set(items) <= set(closed["items"]):
        return False
    return closed["day"] == _today_for(request.user).isoformat()
