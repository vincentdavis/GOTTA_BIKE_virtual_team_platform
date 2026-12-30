"""Background tasks for events app."""

from __future__ import annotations

import logfire
from django.tasks import task  # ty:ignore[unresolved-import]
from django.template.defaultfilters import date as date_filter
from django.urls import reverse
from django.utils import timezone

from apps.accounts.discord_service import send_discord_channel_message, send_discord_dm
from apps.events import ds_service
from apps.events.availability_post import refresh_post
from apps.events.models import EventSignup, SlotDS
from apps.events.signup_message import answers_of, build_message, changed_keys
from apps.events.signup_questions import active_questions
from gotta_bike_platform.log_utils import log_id


def _signup_message(signup: EventSignup, profile_url: str | None, changed: list[str] | None) -> str:
    """Write the Discord channel message about a signup, with the fields its event chose.

    Args:
        signup: The signup.
        profile_url: Absolute URL to the rider's public profile in the app.
        changed: The fields the rider just changed; None when they are signing up.

    Returns:
        Multi-line Markdown string ready for Discord.

    """
    from apps.events.views import _enrich_signups

    event = signup.event
    entry = _enrich_signups([signup], event)[0]
    message = build_message(event, active_questions(event), entry, profile_url=profile_url or "", changed=changed)
    return message.discord()


def post_signup_notification(signup_id: int, profile_url: str | None = None, changed: list[str] | None = None) -> dict:
    """Post the signup notification synchronously.

    No-op if the event has no ``signup_notification_channel_id`` configured.
    Failures are logged and swallowed — they must not affect the signup flow.

    Args:
        signup_id: PK of the freshly created EventSignup.
        profile_url: Absolute URL to the rider's public profile in this app.
        changed: The fields the rider just changed, for an "Updated" post; None for a new signup.

    Returns:
        Dict describing the outcome (status: posted / skipped / error).

    """
    with logfire.span("notify_signup_to_channel", signup_id=signup_id):
        try:
            signup = EventSignup.objects.select_related("user", "event").get(pk=signup_id)
        except EventSignup.DoesNotExist:
            logfire.error("Signup not found", signup_id=signup_id)
            return {"status": "error", "reason": "signup_not_found"}

        channel_id = signup.event.signup_notification_channel_id
        if not channel_id:
            logfire.debug("Event has no signup notification channel; skipping")
            return {"status": "skipped", "reason": "channel_not_configured"}

        # Riders type some of this, so nothing in it may ping anyone.
        ok = send_discord_channel_message(
            channel_id, _signup_message(signup, profile_url, changed), allowed_user_ids=[]
        )
        if not ok:
            logfire.warning(
                "Signup notification not sent",
                signup_id=signup_id,
                event_id=signup.event_id,
                channel_id=log_id(channel_id),
            )
            return {"status": "error", "reason": "send_failed", "channel_id": str(channel_id)}

        logfire.info(
            "Signup notification posted",
            signup_id=signup_id,
            event_id=signup.event_id,
            channel_id=log_id(channel_id),
            updated=changed is not None,
        )
        return {"status": "posted", "channel_id": str(channel_id)}


@task
def notify_signup_to_channel(signup_id: int, profile_url: str | None = None, changed: list[str] | None = None) -> dict:
    """Background-task wrapper around ``post_signup_notification``.

    Args:
        signup_id: PK of the EventSignup.
        profile_url: Absolute URL to the rider's public profile in this app.
        changed: The fields the rider just changed; None for a new signup.

    Returns:
        See :func:`post_signup_notification`.

    """
    return post_signup_notification(signup_id=signup_id, profile_url=profile_url, changed=changed)


def _format_signup_dm(signup: EventSignup, my_events_url: str | None) -> str:
    """Build the confirmation DM sent to a rider who just signed up.

    Args:
        signup: The freshly created EventSignup.
        my_events_url: Absolute URL to the rider's "My Events" page, if known.

    Returns:
        Multi-line Markdown string for a Discord DM.

    """
    event = signup.event
    start = date_filter(event.start_date, "M j, Y")
    end = date_filter(event.end_date, "M j, Y")

    lines: list[str] = [
        f"✅ **You're signed up — {event.title}**",
        "",
        f"📅 **Dates:** {start} – {end}",  # ruff:ignore[ambiguous-unicode-character-string] — en dash for the date range is intentional
    ]
    if event.discord_channel_id:
        lines.append(f"💬 **Event channel:** <#{event.discord_channel_id}>")
    lines.append("")
    lines.append(
        "Head to **My Events** to set your availability, see your squad and scheduled races, "
        "and find all the event details:"
    )
    if my_events_url:
        lines.append(my_events_url)
    lines.append("")
    lines.append("See you on course! 🚴")
    return "\n".join(lines)


def send_signup_dm(signup_id: int, my_events_url: str | None = None) -> dict:
    """Send the rider a confirmation DM for their signup, synchronously.

    Non-fatal: any failure is logged and swallowed so it never affects the signup flow.

    Args:
        signup_id: PK of the freshly created EventSignup.
        my_events_url: Absolute URL to the rider's "My Events" page, if known.

    Returns:
        Dict describing the outcome (status: sent / skipped / error).

    """
    with logfire.span("dm_signup_confirmation", signup_id=signup_id):
        try:
            signup = EventSignup.objects.select_related("user", "event").get(pk=signup_id)
        except EventSignup.DoesNotExist:
            logfire.error("Signup not found for DM", signup_id=signup_id)
            return {"status": "error", "reason": "signup_not_found"}

        user = signup.user
        if not user.discord_id:
            logfire.debug("Rider has no linked Discord; skipping signup DM")
            return {"status": "skipped", "reason": "no_discord_id"}

        message = _format_signup_dm(signup, my_events_url)
        ok = send_discord_dm(user.discord_id, message)
        if not ok:
            logfire.warning("Signup DM not sent", signup_id=signup_id, user_id=user.id, event_id=signup.event_id)
            return {"status": "error", "reason": "send_failed"}

        logfire.info("Signup DM sent", signup_id=signup_id, user_id=user.id, event_id=signup.event_id)
        return {"status": "sent"}


@task
def dm_signup_confirmation(signup_id: int, my_events_url: str | None = None) -> dict:
    """Background-task wrapper around :func:`send_signup_dm`.

    Args:
        signup_id: PK of the freshly created EventSignup.
        my_events_url: Absolute URL to the rider's "My Events" page, if known.

    Returns:
        See :func:`send_signup_dm`.

    """
    return send_signup_dm(signup_id=signup_id, my_events_url=my_events_url)


# Convenience for code that wants to enqueue with the right URL builder.
def _profile_url(signup: EventSignup, request) -> str | None:
    """Build the absolute URL of a rider's profile.

    Args:
        signup: The rider's signup.
        request: The HttpRequest to take the host from, or None.

    Returns:
        The URL, or None when it can't be built.

    """
    if request is None:
        return None
    try:
        return request.build_absolute_uri(reverse("accounts:public_profile", kwargs={"user_id": signup.user_id}))
    except Exception:
        return None


def enqueue_signup_notification(signup: EventSignup, *, request=None, post_to_channel: bool = True) -> None:
    """Enqueue the signup channel notification and the rider confirmation DM.

    The channel notification fires only when the event has a signup notification channel
    configured; the rider DM fires only when the rider has a linked Discord account.

    Args:
        signup: The newly created EventSignup.
        request: Optional HttpRequest; used to build absolute URLs.
        post_to_channel: False for a rider someone else added: they are told, the channel isn't
            (nobody asked them the questions it would show).

    """
    my_events_url: str | None = None
    if request is not None:
        try:
            my_events_url = request.build_absolute_uri(reverse("events:my_events"))
        except Exception:
            my_events_url = None

    if post_to_channel and signup.event.signup_notification_channel_id:
        profile_url = _profile_url(signup, request)
        notify_signup_to_channel.enqueue(signup_id=signup.pk, profile_url=profile_url)

    if signup.user.discord_id:
        dm_signup_confirmation.enqueue(signup_id=signup.pk, my_events_url=my_events_url)


def enqueue_signup_update(signup: EventSignup, before: dict, *, request=None) -> None:
    """Enqueue an "Updated" channel post when a rider changed an answer the message shows.

    Args:
        signup: The signup, saved with its new answers.
        before: ``signup_message.answers_of`` the signup before the edit.
        request: Optional HttpRequest; used to build absolute URLs.

    """
    event = signup.event
    if not event.signup_notification_channel_id:
        return
    changed = changed_keys(event, active_questions(event), before, answers_of(signup))
    if changed:
        notify_signup_to_channel.enqueue(
            signup_id=signup.pk, profile_url=_profile_url(signup, request), changed=changed
        )


@task
def refresh_availability_post(grid_id: str) -> dict:
    """Redraw a series sheet's ``/availability`` post in Discord after something on it changed.

    Args:
        grid_id: PK of the series sheet.

    Returns:
        Dict with ``status``: none, updated, gone or failed.

    """
    status = refresh_post(grid_id)
    logfire.info("Availability post refreshed", grid_id=grid_id, status=status)
    return {"status": status}


@task
def remove_expired_ds_roles() -> dict:
    """Remove squad roles from Directeurs Sportifs whose races have finished.

    Daily sweep: for each DS we gave the squad role to (``role_was_assigned``) whose race
    start is in the past and that hasn't been handled yet, remove the role — but only if it
    is safe to do so (the DS isn't a squad member/captain and has no other still-active DS
    assignment for the same squad). Each handled assignment is stamped ``role_removed_at``.

    Returns:
        Dict with ``checked``, ``removed``, and ``kept`` counts.

    """
    now = timezone.now()
    pending = SlotDS.objects.filter(role_was_assigned=True, role_removed_at__isnull=True).select_related(
        "user", "selection__grid__squad"
    )
    checked = removed = kept = 0
    for ds in pending:
        if ds.selection.race_datetime_utc >= now:
            continue  # race not finished yet
        checked += 1
        squad = ds.selection.grid.squad
        if ds_service.should_remove_squad_role(ds.user, squad, exclude_slot_ds_pk=ds.pk):
            ds_service.remove_squad_role(ds.user, squad)
            removed += 1
        else:
            kept += 1  # entitled (member/captain) or another active DS assignment keeps the role
        ds.role_removed_at = now
        ds.save(update_fields=["role_removed_at"])

    result = {"checked": checked, "removed": removed, "kept": kept}
    logfire.info("DS role sweep complete", **result)
    return result


@task
def run_availability_schedules() -> dict:
    """Post, remind about and close each squad's scheduled availability sheets that are due.

    Runs every few minutes; ``apps.events.availability_schedules`` decides what is due and
    makes sure nothing is done twice.

    Returns:
        Dict with ``schedules`` and ``failed`` counts.

    """
    from apps.events.availability_schedules import run_schedules

    result = run_schedules()
    logfire.info("Availability schedules run", **result)
    return result
