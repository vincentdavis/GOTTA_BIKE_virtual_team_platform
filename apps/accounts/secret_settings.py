"""Saved keys and passwords: never shown again once saved, and changed only by a superuser.

A Constance setting of type ``password_field`` is a secret, so a new one is covered by its type.
"""

from typing import TYPE_CHECKING

from constance import config
from constance.forms import ConstanceForm
from django.conf import settings

if TYPE_CHECKING:
    from django.http import QueryDict

#: Settings that decide where a secret is sent, with why. Whoever can change one can have the
#: secret delivered to them, so these are for superusers too -- though they are shown.
SECRET_DESTINATIONS = {
    "ZRAPP_API_URL": "the Zwift Racing App key is sent to this address",
}

#: Added to a secret's name for the box that clears it: a blank field means "leave it alone".
REMOVE_SUFFIX = "__remove"


def is_secret(key: str) -> bool:
    """Whether a setting holds a key or password.

    Args:
        key: The Constance setting's name.

    Returns:
        True for the ``password_field`` settings.

    """
    definition = settings.CONSTANCE_CONFIG.get(key, ())
    return len(definition) > 2 and definition[2] == "password_field"


def is_superuser_only(key: str) -> bool:
    """Whether only a superuser may change a setting.

    Args:
        key: The Constance setting's name.

    Returns:
        True for a secret, and for a setting that decides where one is sent.

    """
    return is_secret(key) or key in SECRET_DESTINATIONS


def was_sent(key: str, data: QueryDict) -> bool:
    """Whether a submitted form tries to change a setting.

    Args:
        key: The Constance setting's name.
        data: The submitted form.

    Returns:
        True if it holds the setting's field or the box that clears it.

    """
    return key in data or f"{key}{REMOVE_SUFFIX}" in data


def submitted_secret(key: str, data: QueryDict) -> str | None:
    """Read what a submitted form asks for a secret.

    Args:
        key: The secret's setting name.
        data: The submitted form.

    Returns:
        The new value, an empty string to clear it, or None to leave it as it is.

    Raises:
        ValueError: If the form both replaces and clears it.

    """
    typed = data.get(key, "")
    remove = f"{key}{REMOVE_SUFFIX}" in data
    if not typed.strip():
        return "" if remove else None
    if remove:
        raise ValueError("Type a new value or tick Remove, not both.")
    return typed


class SecretKeepingConstanceForm(ConstanceForm):
    """The Django admin's settings form, where a secret left blank keeps its saved value."""

    def clean(self) -> dict:
        """Put the saved value back for each secret left blank.

        Returns:
            The cleaned data.

        """
        cleaned_data = super().clean()
        for key in settings.CONSTANCE_CONFIG:
            if is_secret(key) and not (cleaned_data.get(key) or "").strip():
                cleaned_data[key] = getattr(config, key)
        return cleaned_data
