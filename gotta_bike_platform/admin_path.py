"""Where the Django admin is served from, set by the ``ADMIN_PATH`` environment variable.

Unset, it stays at ``/admin/``. Set to a long random string, the admin and its password login
answer only there and ``/admin/`` is an ordinary 404. The value is never logged or put in an
error message: this repository is public and logs are read by more people than the admin is.
"""

import re

from django.core.exceptions import ImproperlyConfigured

DEFAULT_ADMIN_PATH = "admin"
# Long enough not to be guessed, and not to be mistaken for one of the site's own pages.
MIN_LENGTH = 16

_ALLOWED = re.compile(r"[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*")


def clean_admin_path(value: str) -> str:
    """Turn the ``ADMIN_PATH`` setting into a path without its outer slashes.

    Args:
        value: The setting as typed. Spaces and slashes around it are ignored.

    Returns:
        The path to serve the admin from; the default when the setting is blank.

    Raises:
        ImproperlyConfigured: If it is too short, or holds anything a path should not.

    """
    path = value.strip().strip("/")
    if path in ("", DEFAULT_ADMIN_PATH):
        return DEFAULT_ADMIN_PATH
    if len(path) < MIN_LENGTH or not _ALLOWED.fullmatch(path):
        raise ImproperlyConfigured(
            f"ADMIN_PATH must be at least {MIN_LENGTH} characters, using only letters, numbers, "
            "hyphens and underscores: the path alone, not a full web address. Generate one with: "
            "openssl rand -hex 16"
        )
    return path
