"""Models for the status page."""

from typing import ClassVar

from django.db import models
from django.utils import timezone

from gotta_bike_platform.retention import RetentionPolicy


class SignInEvent(models.Model):
    """One Discord sign-in that finished: when, and how it ended.

    Nothing here says who. The status page only needs counts, and every member can open it, so
    there is deliberately no user, Discord id or address to leak -- the reason a particular
    person was refused is kept in that person's own session (``apps.accounts.login_help``).
    """

    class Outcome(models.TextChoices):
        """How a sign-in ended."""

        SUCCESS = "success", "Signed in"
        # Turned away: the checks worked, and the account did not meet them.
        NOT_MEMBER = "not_member", "Not in our Discord"
        EMAIL_UNVERIFIED = "email_unverified", "Unverified email"
        # Not the rider's doing: Discord failed or limited us, or we are misconfigured.
        FAILED = "failed", "Failed"

    TURNED_AWAY: ClassVar[tuple[str, ...]] = (Outcome.NOT_MEMBER, Outcome.EMAIL_UNVERIFIED)

    retention = RetentionPolicy.delete(
        "A time and an outcome, with nothing about the person. The status page counts the last "
        "day only, so older rows have no use.",
        anchor="at",
        setting="SIGN_IN_EVENT_MAX_DAYS",
        task="clear_expired_sessions",
    )

    outcome = models.CharField(max_length=20, choices=Outcome.choices, help_text="How the sign-in ended")
    at = models.DateTimeField(default=timezone.now, db_index=True, help_text="When it ended")

    class Meta:
        """Meta options for SignInEvent model."""

        verbose_name = "Sign-in Event"
        verbose_name_plural = "Sign-in Events"
        ordering: ClassVar[list[str]] = ["-at"]

    def __str__(self) -> str:
        """Return string representation.

        Returns:
            The outcome and when it happened.

        """
        return f"{self.get_outcome_display()} at {self.at}"


class StatusNote(models.Model):
    """The line admins can post at the top of the status page. One row at most.

    A model rather than a Constance setting so it carries the time it was written: "catching up
    after a fault" means something different ten minutes and ten days later.
    """

    MAX_LENGTH: ClassVar[int] = 300

    retention = RetentionPolicy.keep(
        "One row of admin-written status text, replaced or removed by hand. No personal content."
    )

    text = models.CharField(max_length=MAX_LENGTH, help_text="Shown to every signed-in member")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        """Meta options for StatusNote model."""

        verbose_name = "Status Note"
        verbose_name_plural = "Status Notes"

    def __str__(self) -> str:
        """Return string representation.

        Returns:
            The note's text.

        """
        return self.text

    def save(self, *args, **kwargs) -> None:
        """Keep a single row, so posting a note replaces the last one."""
        self.pk = 1
        super().save(*args, **kwargs)
