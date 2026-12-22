"""Admin configuration for the status page."""

from typing import ClassVar

from django.contrib import admin

from apps.site_status.models import SignInEvent, StatusNote


@admin.register(SignInEvent)
class SignInEventAdmin(admin.ModelAdmin):
    """Read the sign-in counts, one row per sign-in."""

    list_display: ClassVar[list[str]] = ["at", "outcome"]
    list_filter: ClassVar[list[str]] = ["outcome"]
    date_hierarchy = "at"


@admin.register(StatusNote)
class StatusNoteAdmin(admin.ModelAdmin):
    """The note on the status page, which app admins normally edit on the page itself."""

    list_display: ClassVar[list[str]] = ["text", "updated_at"]
