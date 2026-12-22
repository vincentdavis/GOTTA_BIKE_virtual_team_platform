"""Counting how Discord sign-ins end, for the status page.

Called from the sign-in path itself (``DiscordSocialAccountAdapter`` and allauth's
``user_logged_in`` signal), so the one hard rule is that a failure here never costs anybody
their sign-in: ``record`` swallows database errors and logs them.

Two endings are left out on purpose. A Cancel on Discord's screen is the rider changing their
mind. A blocked account is refused silently, and a count every member can read would say so.

A login through a magic link, or the admin's own login form, is not counted either: neither
touches Discord, and this answers "can people sign in with Discord?".
"""

import logfire
from django.db import DatabaseError, transaction

from apps.accounts.login_help import GuildCheck, GuildStatus, OAuthProblem
from apps.site_status.models import SignInEvent


def record(outcome: str) -> None:
    """Store one outcome, never raising.

    Args:
        outcome: A ``SignInEvent.Outcome`` value.

    """
    try:
        # A savepoint, so a failed insert cannot poison a transaction the caller is in.
        with transaction.atomic():
            SignInEvent.objects.create(outcome=outcome)
    except DatabaseError as e:
        logfire.warning("Could not record a sign-in outcome", outcome=str(outcome), error_type=type(e).__name__)


def record_success(sender=None, **kwargs) -> None:
    """Count a completed sign-in. Receives allauth's ``user_logged_in``.

    Sent at the very end, after a TOTP step where there is one, so an abandoned second step is
    not counted as signed in.

    Args:
        sender: The user class (unused).
        **kwargs: The signal's other arguments (unused).

    """
    record(SignInEvent.Outcome.SUCCESS)


def record_refusal(guild: GuildCheck, *, email_verified: bool) -> None:
    """Count a sign-in refused by our own checks, once, by its most telling reason.

    A check that could not run comes first: whatever else is wrong with the account, that
    refusal was not the rider's doing.

    Args:
        guild: The server check's outcome.
        email_verified: Whether Discord has verified the account's email.

    """
    if guild.status not in (GuildStatus.MEMBER, GuildStatus.NOT_MEMBER):
        record(SignInEvent.Outcome.FAILED)
    elif guild.status == GuildStatus.NOT_MEMBER:
        record(SignInEvent.Outcome.NOT_MEMBER)
    elif not email_verified:
        record(SignInEvent.Outcome.EMAIL_UNVERIFIED)


def record_oauth_problem(request, problem: OAuthProblem) -> None:
    """Count a failure of Discord's own step.

    Discord always returns the ``state`` we sent it. A callback without one is a crawler or a
    typed address, and would otherwise read as sign-ins failing.

    Args:
        request: The callback request.
        problem: What went wrong.

    """
    if problem != OAuthProblem.CANCELLED and request.GET.get("state"):
        record(SignInEvent.Outcome.FAILED)
