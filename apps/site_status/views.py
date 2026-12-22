"""Views for the status page.

``/status/`` is for anybody signed in, not only team members: somebody still waiting for their
team role is exactly who wonders whether the site is working. So it shows counts and times
only, and the viewer's own data, never another person.
"""

from typing import TYPE_CHECKING

import logfire
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect, render
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from apps.accounts.views import RIDER_CARD_RECHECK_SECONDS, RIDER_CARD_RECHECKS
from apps.rider_data.models import RiderProfile
from apps.rider_data.tasks import refresh_message, request_profile_refresh
from apps.site_status.checks import Check, State, failed_task_count, site_checks
from apps.site_status.models import StatusNote

if TYPE_CHECKING:
    from django.http import HttpRequest, HttpResponse

# What each problem state says about its part of the site, in the headline.
_PROBLEMS = {State.LATE: "is running late", State.STOPPED: "has stopped updating", State.FAILING: "is failing"}

_SOURCES = (("Zwift", "zwift_api"), ("ZwiftPower", "zwiftpower"), ("Zwift Racing", "zwiftracing"))


def _headline(checks: list[Check]) -> dict[str, str]:
    """Sum the page up in one line.

    Args:
        checks: Every line of the page.

    Returns:
        ``state`` for the badge and the ``text`` beside it.

    """
    problems = [check for check in checks if check.state in _PROBLEMS]
    if not problems:
        return {"state": State.WORKING, "text": "Everything is working"}
    if len(problems) == 1:
        only = problems[0]
        return {"state": only.state, "text": f"{only.name} {_PROBLEMS[only.state]}. Everything else is working."}
    names = ", ".join(check.name for check in problems[:-1])
    return {"state": problems[0].state, "text": f"{names} and {problems[-1].name} need attention"}


def _your_data(user, *, check: int = 0, message: str = "", level: str = "") -> dict:
    """Build the context for the viewer's own data times.

    Args:
        user: The viewer.
        check: Which re-check this render is; 0 for the page itself and for a press.
        message: What to announce after a press, if anything.
        level: That message's level; "error" when nothing is in flight.

    Returns:
        Template context, with the next re-check step while an update is under way.

    """
    linked = bool(user.has_accepted_zwid_verification and user.zwid)
    profile = RiderProfile.objects.filter(zwid=user.zwid).first() if linked else None
    in_flight = (check or message) and level != "error" and check < RIDER_CARD_RECHECKS
    if check and not in_flight:
        message = "Finished checking. These are the latest times."
    return {
        "linked": linked,
        "profile": profile,
        "times": [(label, profile.source_fetched_at(source)) for label, source in _SOURCES] if profile else [],
        "message": message,
        "level": level,
        "recheck_in": check + 1 if in_flight else 0,
        "recheck_seconds": RIDER_CARD_RECHECK_SECONDS,
    }


@login_required
@require_GET
def status(request: HttpRequest) -> HttpResponse:
    """Show whether each part of the site is working, and how old its data is.

    Args:
        request: The HTTP request.

    Returns:
        The rendered page.

    """
    checks = site_checks()
    is_admin = request.user.is_app_admin
    logfire.info(
        "Status page viewed",
        user_id=request.user.id,
        problems=[check.name for check in checks if check.state in _PROBLEMS],
    )
    return render(
        request,
        "site_status/status.html",
        {
            "checks": checks,
            "headline": _headline(checks),
            "note": StatusNote.objects.first(),
            "note_max_length": StatusNote.MAX_LENGTH,
            "is_status_admin": is_admin,
            "failed_tasks": failed_task_count() if is_admin else 0,
            **_your_data(request.user),
        },
    )


@login_required
@require_POST
def save_note(request: HttpRequest) -> HttpResponse:
    """Post, replace or (left empty) remove the admins' note.

    Args:
        request: The HTTP request, with ``text``.

    Returns:
        A redirect back to the page.

    Raises:
        PermissionDenied: For anybody who is not an app admin.

    """
    if not request.user.is_app_admin:
        raise PermissionDenied

    text = " ".join(request.POST.get("text", "").split())
    if len(text) > StatusNote.MAX_LENGTH:
        messages.error(request, f"Keep the note under {StatusNote.MAX_LENGTH} characters.")
    elif text:
        StatusNote(text=text).save()
        messages.success(request, "Status note posted.")
    else:
        StatusNote.objects.all().delete()
        messages.success(request, "Status note removed.")
    logfire.info("Status note changed", user_id=request.user.id, length=len(text))
    return redirect("site_status:status")


@login_required
@require_http_methods(["GET", "POST"])
def your_data(request: HttpRequest) -> HttpResponse:
    """Update the viewer's own racing data (POST), or re-read its times (GET).

    The same update as the button on their profile. The page comes back for a fresh copy of
    this part a few times while zauth works; ``refresh_rider_data`` in ``apps/accounts/views.py``
    explains the chain.

    Args:
        request: The HTTP request.

    Returns:
        The rendered times.

    """
    if request.method == "POST":
        user = request.user
        if not (user.has_accepted_zwid_verification and user.zwid):
            context = _your_data(user, message="Connect your Zwift account first.", level="error")
        else:
            outcome = request_profile_refresh(user.zwid)
            logfire.info("Rider profile refresh requested from status page", user_id=user.id, queued=outcome["queued"])
            message, level = refresh_message(outcome)
            context = _your_data(user, message=message, level=level)
    else:
        try:
            check = max(1, int(request.GET.get("check") or 1))
        except ValueError:
            check = 1
        context = _your_data(request.user, check=check)
    return render(request, "site_status/_your_data.html", {**context, "is_update": True})
