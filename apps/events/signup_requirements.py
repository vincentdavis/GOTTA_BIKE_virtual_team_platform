"""Per-event requirements a rider must meet before they can be put on an event.

Three optional flags on ``Event``: ``require_zauth_signup`` (off by default),
``require_complete_profile_signup`` (on by default) and ``require_race_verified_signup`` (off by
default). They apply to every way onto an event, not only the rider's own signup: a squad
invite link, and a captain or admin adding members, are held to them too -- so none of those can
become the way round them. ``signup_blockers`` is the
one rule all of those ask, so they cannot come to disagree about who may join.

A rider already signed up stays signed up when a requirement is turned on, or when they later
stop meeting it; the requirements govern joining, not staying. The Django admin is left
unrestricted, as the staff tool for fixing data.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from django.urls import reverse

if TYPE_CHECKING:
    from apps.accounts.models import User
    from apps.events.models import Event

# What each blocker needs, and where the rider goes to fix it. Keyed so the event page, the
# squad invite page and the messages all word a blocker the same way. A blocker with
# ``connect_url_name`` is fixed by a POST there that sends the rider to Zwift and back -- the
# pages render it as a button carrying the page to return to, not as a plain link.
BLOCKERS: dict[str, dict[str, str]] = {
    "zauth": {
        "needs": "a linked Zwift account",
        "missing": "Zwift not linked",
        "fix_label": "Link Zwift",
        "fix_url_name": "zwift:zauth",
        "connect_url_name": "zwift:zauth_connect",
    },
    "profile": {
        "needs": "a complete profile",
        "missing": "incomplete profile",
        "fix_label": "Complete your profile",
        "fix_url_name": "accounts:profile",
    },
    "race_verified": {
        "needs": "Race Verified status",
        "missing": "not Race Verified",
        "fix_label": "Get Race Verified",
        "fix_url_name": "accounts:verification",
    },
}


def signup_blockers(event: Event, user: User) -> list[str]:
    """Say what stops a rider being put on an event, if anything.

    Race Verified is the cached ``User.is_race_ready``, the same status the roster and the
    Discord race-ready role use; recalculating it here would be queries per rider. A linked
    Zwift account is ``User.is_zauth_verified`` -- Zwift OAuth only, whatever the site-wide
    ``ZAUTH_VERIFICATION_REQUIRED`` switch says, since an event asking for it means exactly
    that. It comes first because linking can also complete the profile (the Zwift
    verification, country and gender). There is no superuser exception, as with the event's
    availability requirement.

    Args:
        event: The event.
        user: The rider who would be signed up.

    Returns:
        ``BLOCKERS`` keys, in a fixed order; empty when nothing stops them.

    """
    blockers = []
    if event.require_zauth_signup and not user.is_zauth_verified:
        blockers.append("zauth")
    if event.require_complete_profile_signup and not user.is_profile_complete:
        blockers.append("profile")
    if event.require_race_verified_signup and not user.is_race_ready:
        blockers.append("race_verified")
    return blockers


def requirement_phrase(blockers: list[str]) -> str:
    """Name what the event requires, for a message: "a complete profile and Race Verified status".

    Args:
        blockers: Keys from ``signup_blockers``.

    Returns:
        The phrase.

    """
    return " and ".join(BLOCKERS[key]["needs"] for key in blockers)


def missing_phrase(blockers: list[str]) -> str:
    """Say briefly what a rider is missing, for a list of names: "incomplete profile, not Race Verified".

    Args:
        blockers: Keys from ``signup_blockers``.

    Returns:
        The phrase.

    """
    return ", ".join(BLOCKERS[key]["missing"] for key in blockers)


def blocker_details(blockers: list[str], return_to: str = "") -> list[dict[str, str]]:
    """Describe each blocker with where it is fixed, for a page to render.

    Args:
        blockers: Keys from ``signup_blockers``.
        return_to: The page (a path on this site) to come back to after a fix that leaves
            the site and returns, such as linking Zwift.

    Returns:
        One dict per blocker with ``key``, ``needs``, ``fix_label`` and ``fix_url``, plus
        ``connect_url`` and ``return_to`` when the fix is a POST that goes to Zwift and back.

    """
    details = []
    for key in blockers:
        blocker = BLOCKERS[key]
        detail = {
            "key": key,
            "needs": blocker["needs"],
            "fix_label": blocker["fix_label"],
            "fix_url": reverse(blocker["fix_url_name"]),
        }
        if "connect_url_name" in blocker:
            detail["connect_url"] = reverse(blocker["connect_url_name"])
            detail["return_to"] = return_to
        details.append(detail)
    return details
