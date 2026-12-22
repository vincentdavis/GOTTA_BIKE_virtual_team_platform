"""App configuration for the status page."""

from django.apps import AppConfig


class SiteStatusConfig(AppConfig):
    """Configuration for the site_status app."""

    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.site_status"
    verbose_name = "Site Status"

    def ready(self) -> None:
        """Connect the receiver that counts completed sign-ins."""
        from allauth.account.signals import user_logged_in

        from apps.site_status.sign_ins import record_success

        user_logged_in.connect(record_success, dispatch_uid="site_status.record_success")
