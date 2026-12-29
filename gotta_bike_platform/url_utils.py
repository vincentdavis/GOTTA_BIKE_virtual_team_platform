"""The rules for putting an address somebody typed into a link."""

import re

_SCHEME = re.compile(r"([a-z][a-z0-9+.\-]*):", re.IGNORECASE)

#: What a link in site text may open: the web, or an email. Anything else either runs script
#: (``javascript:``, ``data:``) or opens an app on the reader's machine.
LINK_SCHEMES = frozenset({"http", "https", "mailto"})


def http_url(value: object) -> str:
    """Return the value if it is an http(s) address, otherwise "".

    Constance holds several addresses an admin types in -- ``DISCORD_URL`` and the
    ``SOCIAL_*_URL`` links -- and templates put them straight into ``href``. Auto-escaping
    stops a value breaking out of the attribute, but not a ``javascript:`` or ``data:``
    address, which is a perfectly well-formed ``href`` that runs script when clicked. The
    footer is on every page, so one bad value would reach every visitor.

    Surrounding whitespace is stripped and the scheme compared case-insensitively, as a
    browser does. Anything that does not then start with ``http://`` or ``https://`` is
    refused -- including a relative path or ``#``, which no setting here should hold.

    Args:
        value: The address as stored.

    Returns:
        The stripped address, or "" when it is not an http(s) one.

    """
    text = str(value or "").strip()
    return text if text.lower().startswith(("http://", "https://")) else ""


def site_url(value: object) -> str:
    """Return the value if it is a web, email or same-site address, otherwise "".

    Wider than :func:`http_url`: site pages and their card buttons link to other pages of this
    site ("/page/help/", "#rules") as well as out to the web, and an address with no scheme can
    only ever be one of those.

    Args:
        value: The address as stored.

    Returns:
        The stripped address, or "" when it names any other scheme. An address holding a
        control character is refused outright: browsers drop tabs and newlines from an address
        before reading its scheme, so "java<tab>script:" is a script link.

    """
    text = str(value or "").strip()
    if any(ch < " " or ch == "\x7f" for ch in text):
        return ""
    scheme = _SCHEME.match(text)
    if scheme and scheme.group(1).lower() not in LINK_SCHEMES:
        return ""
    return text
