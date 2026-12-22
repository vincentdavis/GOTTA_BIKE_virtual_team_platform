"""Template filters for the status page."""

from typing import TYPE_CHECKING

from django import template

from apps.site_status import wording

if TYPE_CHECKING:
    from datetime import datetime

register = template.Library()

_BADGES = {
    "working": ("badge-success", "Working"),
    "late": ("badge-warning", "Late"),
    "stopped": ("badge-error", "Stopped"),
    "failing": ("badge-error", "Failing"),
    "unknown": ("badge-neutral", "No data yet"),
}


@register.filter
def ago(at: datetime | None) -> str:
    """Say how long ago a time was.

    Args:
        at: The time, or None.

    Returns:
        For example "14 hours ago", or "" for None.

    """
    return wording.ago(at) if at else ""


@register.inclusion_tag("site_status/_badge.html")
def status_badge(state: str) -> dict[str, str]:
    """Draw a state as a solid badge that says it in words.

    Args:
        state: A ``checks.State`` value.

    Returns:
        The badge's colour class and label.

    """
    colour, label = _BADGES[str(state)]
    return {"colour": colour, "label": label}
