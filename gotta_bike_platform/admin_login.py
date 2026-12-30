"""The Django admin's login form, with a log line for every attempt that fails."""

from __future__ import annotations

from ipaddress import ip_address
from typing import TYPE_CHECKING

import logfire
from django.contrib.admin.forms import AdminAuthenticationForm
from django.core.exceptions import ValidationError

if TYPE_CHECKING:
    from django.http import HttpRequest


def visitor_address(request: HttpRequest) -> str:
    """Return the visitor's IP address, for the log.

    Behind Railway every request arrives from its proxy, which passes the visitor's own address
    in ``X-Real-IP``. Anything that is not an address is dropped, so the header cannot put text
    in the log.

    Args:
        request: The HTTP request.

    Returns:
        The address, or ``"unknown"``.

    """
    raw = request.headers.get("X-Real-IP") or request.META.get("REMOTE_ADDR", "")
    try:
        return str(ip_address(raw.strip()))
    except ValueError:
        return "unknown"


class LoggedAdminAuthenticationForm(AdminAuthenticationForm):
    """Logs a refused login: a wrong password, or a right one on an account that is not staff.

    The username is left out on purpose. People type their password into that box by mistake.
    """

    def clean(self) -> dict:
        """Check the username and password, and log it if they are refused.

        Returns:
            The cleaned data.

        Raises:
            ValidationError: If the login is refused.

        """
        try:
            return super().clean()
        except ValidationError:
            # The address is in the message too: the server's own log shows only that.
            logfire.warning("Admin login failed from {ip}", ip=visitor_address(self.request))
            raise
