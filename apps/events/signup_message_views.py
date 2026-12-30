"""The Signup Message page: choose what an event's signup notification carries.

``apps.events.signup_message`` holds the fields and writes the message. The page shows it
about a made-up rider, redrawn as boxes are ticked (``HX-Target: signup-message-preview``),
and can post that example to the event's channel. Open to event admins and the event's head
captain (``views._can_manage_signup_message``); the channel itself is chosen on Edit Event,
which only event admins can open.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import logfire
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_http_methods

from apps.accounts.decorators import team_member_required
from apps.accounts.discord_service import post_discord_channel_message
from apps.events import signup_message
from apps.events.models import Event
from apps.events.signup_questions import active_questions
from apps.events.views import _cached_public_channel_ids, _can_manage_signup_message, _channel_post_problem
from apps.team.models import DiscordChannel

if TYPE_CHECKING:
    from django.http import HttpRequest, HttpResponse

    from apps.events.models import SignupQuestion

PREVIEW_ID = "signup-message-preview"
TEST_ID = "signup-message-test"
CHANNEL_ID = "signup-message-channel"


def _target(request: HttpRequest) -> str:
    """Read which part of the page a request will fill.

    Args:
        request: The request.

    Returns:
        The id of the element HTMX will fill, or "" for an ordinary request.

    """
    htmx = getattr(request, "htmx", None)
    return (htmx.target or "") if htmx else ""


def _channel_name(event: Event) -> str:
    """Name the channel the message goes to.

    Args:
        event: The event.

    Returns:
        "#name", the bare id of a channel the server sync hasn't seen, or "" when none is set.

    """
    channel_id = event.signup_notification_channel_id
    if not channel_id:
        return ""
    name = DiscordChannel.objects.filter(channel_id=str(channel_id)).values_list("name", flat=True).first()
    return f"#{name}" if name else f"channel {channel_id}"


def _preview_context(
    request: HttpRequest, event: Event, questions: list[SignupQuestion], keys: list[str]
) -> dict[str, object]:
    """Build the example message and what there is to say about it.

    Args:
        request: The request; the example's links go to the viewer's own profile.
        event: The event.
        questions: Its active signup questions.
        keys: The ticked fields.

    Returns:
        The preview partial's context.

    """
    profile_url = request.build_absolute_uri(reverse("accounts:public_profile", args=[request.user.pk]))
    return {
        "message": signup_message.build_message(
            event, questions, signup_message.example_entry(event, questions), keys=keys, profile_url=profile_url
        ),
        "reveals_weight": signup_message.reveals_weight(keys),
    }


def _send_test(event: Event, message: signup_message.SignupMessage, channel: str) -> tuple[bool, str]:
    """Post the example to the event's channel.

    Args:
        event: The event.
        message: The example message.
        channel: The channel's name.

    Returns:
        ``(posted, what to tell the person who asked)``.

    """
    if not event.signup_notification_channel_id:
        return False, "This event has no signup notification channel, so there is nowhere to send a test."
    result = post_discord_channel_message(
        event.signup_notification_channel_id,
        f"🧪 **Test: not a real signup**\n{message.discord()}",
        allowed_user_ids=[],
    )
    if result.ok:
        return True, f"Test sent to {channel}."
    return False, _channel_post_problem(result, channel="the signup notification channel", page="Edit Event")


@login_required
@team_member_required()
@require_http_methods(["GET", "POST"])
def signup_message_view(request: HttpRequest, pk: int) -> HttpResponse:
    """Show, preview, test or save the fields an event's signup message carries.

    A POST aimed at the preview only redraws it, and a test posts the ticked fields without
    saving them. Otherwise ``action`` says what to do: save, copy another event's choice, or go
    back to the usual fields. A refused fetch gets a 403, never a redirect htmx would follow.

    Args:
        request: The HTTP request.
        pk: The event primary key.

    Returns:
        The page, one of its parts, or a redirect after a change or when refused.

    """
    event = get_object_or_404(Event, pk=pk)
    target = _target(request)
    if not _can_manage_signup_message(request.user, event):
        logfire.warning("Unauthorized signup message access", event_id=pk, user_id=request.user.id)
        if target in {PREVIEW_ID, TEST_ID}:
            return HttpResponseForbidden()
        messages.error(request, "You don't have permission to change this event's signup message.")
        return redirect("events:event_detail", pk=pk)

    questions = active_questions(event)
    channel = _channel_name(event)
    unsaved = False
    if request.method == "POST":
        keys = signup_message.valid_keys(event, questions, request.POST.getlist("fields"))
        action = request.POST.get("action", "")
        if target == PREVIEW_ID:
            return render(
                request, "events/_signup_message_preview.html", _preview_context(request, event, questions, keys)
            )
        if action != "test":
            _change(request, event, questions, keys, action)
            return redirect("events:signup_message", pk=pk)
        ok, text = _send_test(event, _preview_context(request, event, questions, keys)["message"], channel)
        logfire.info("Signup message test", event_id=pk, user_id=request.user.id, posted=ok)
        if target == TEST_ID:
            return render(request, "events/_signup_message_test.html", {"ok": ok, "text": text})
        # Without JavaScript the page comes back with the boxes as they were ticked.
        (messages.success if ok else messages.error)(request, text)
        unsaved = True
    else:
        keys = signup_message.chosen_keys(event, questions)

    ticked = set(keys)
    all_questions = signup_message.ALL_QUESTIONS in ticked
    groups = []
    for group in signup_message.field_groups(event, questions):
        is_questions = group.key == signup_message.QUESTIONS_GROUP
        fields = [
            {
                "key": column.key,
                "label": column.header if is_questions else column.choice_label,
                "ticked": column.key in ticked or (is_questions and all_questions),
            }
            for column in group.columns
        ]
        on = sum(field["ticked"] for field in fields)
        groups.append({
            "key": group.key,
            "title": group.title,
            "is_questions": is_questions,
            "fields": fields,
            "on": on,
            "open": bool(on) or not group.optional,
        })
    # Only events whose message this viewer may change: a head captain isn't shown the others.
    sources = [
        source
        for source in Event.objects.exclude(pk=pk).filter(signup_message_fields__isnull=False).order_by("-start_date")
        if _can_manage_signup_message(request.user, source)
    ][:50]
    return render(
        request,
        "events/signup_message.html",
        {
            "event": event,
            "channel": channel,
            "groups": groups,
            "all_questions": all_questions,
            "customised": event.signup_message_fields is not None,
            "unsaved": unsaved,
            "sources": sources,
            "can_edit_event": request.user.is_event_admin or request.user.is_superuser,
            **_preview_context(request, event, questions, keys),
        },
    )


def _change(request: HttpRequest, event: Event, questions: list[SignupQuestion], keys: list[str], action: str) -> None:
    """Save, copy or reset an event's chosen fields, and say what happened.

    Args:
        request: The POST, carrying ``source`` for a copy.
        event: The event.
        questions: Its active signup questions.
        keys: The ticked fields, already checked.
        action: ``save``, ``copy`` or ``reset``.

    """
    log = {"event_id": event.pk, "user_id": request.user.id}
    if action == "save":
        event.signup_message_fields = keys
        event.save(update_fields=["signup_message_fields", "updated_at"])
        logfire.info("Signup message saved", **log, fields=keys)
        messages.success(request, "Signup message saved.")
    elif action == "reset":
        event.signup_message_fields = None
        event.save(update_fields=["signup_message_fields", "updated_at"])
        logfire.info("Signup message reset", **log)
        messages.success(request, "Back to the usual fields.")
    elif action == "copy":
        source_pk = request.POST.get("source", "")
        source = (
            Event.objects.filter(pk=source_pk, signup_message_fields__isnull=False).exclude(pk=event.pk).first()
            if source_pk.isdigit()
            else None
        )
        if source is None or not _can_manage_signup_message(request.user, source):
            messages.error(request, "Choose an event to copy from.")
            return
        copied, missing = signup_message.copy_fields(source, active_questions(source), event, questions)
        event.signup_message_fields = copied
        event.save(update_fields=["signup_message_fields", "updated_at"])
        logfire.info("Signup message copied", **log, source_event_id=source.pk, fields=copied, missing=missing)
        note = (
            f" {missing} field{' was' if missing == 1 else 's were'} left out: this event doesn't have "
            f"{'it' if missing == 1 else 'them'}."
            if missing
            else ""
        )
        messages.success(request, f"Copied the message from {source.title}.{note}")
    else:
        messages.error(request, "That change isn't one this page makes.")


@login_required
@team_member_required()
@require_GET
def signup_message_channel_view(request: HttpRequest, pk: int) -> HttpResponse:
    """Say whether the whole Discord server can read the channel the message goes to.

    Fetched by the page once it is showing, because the answer waits on Discord.

    Args:
        request: The HTTP request.
        pk: The event primary key.

    Returns:
        A warning, or nothing when the channel is private; a redirect to the page for anything
        but its own fetch.

    """
    event = get_object_or_404(Event, pk=pk)
    embedded = _target(request) == CHANNEL_ID
    if not _can_manage_signup_message(request.user, event):
        return HttpResponseForbidden() if embedded else redirect("events:event_detail", pk=pk)
    if not embedded:
        return redirect("events:signup_message", pk=pk)
    channel_id = event.signup_notification_channel_id
    public = _cached_public_channel_ids() if channel_id else set()
    return render(
        request,
        "events/_signup_message_channel.html",
        {
            "channel": _channel_name(event),
            "unknown": public is None,
            "is_public": bool(public) and str(channel_id) in public,
        },
    )
