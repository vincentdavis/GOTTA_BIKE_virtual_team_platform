"""Checks on the parts of a site page that are stored as JSON.

For text and addresses, these say what is wrong when a page is saved. What keeps a page safe to open is the rendering:
``render_markdown`` for the text and ``site_url`` for a card's button (``cms/partials/_cards.html``).
"""

from django.core.exceptions import ValidationError

from apps.accounts.markdown_safe import LINK_HELP, site_markdown_problems
from gotta_bike_platform.url_utils import site_url


def validate_cards(cards: object) -> None:
    """Refuse HTML in a card's description, and a button address that could not be used.

    Args:
        cards: The stored list of card dicts.

    Raises:
        ValidationError: Naming the card by its number, as the page editor does.

    """
    problems = []
    for number, card in _numbered_dicts(cards):
        problems += [f"Card {number}: {problem}" for problem in site_markdown_problems(card.get("description"))]
        link = card.get("link_url")
        if link and not site_url(link):
            problems.append(f"Card {number}: {link} can't be used as the button's address. {LINK_HELP}")
    if problems:
        raise ValidationError(problems)


def validate_accordions(items: object) -> None:
    """Refuse HTML and unusable addresses in an accordion item's content.

    Args:
        items: The stored list of accordion dicts.

    Raises:
        ValidationError: Naming the item by its number, as the page editor does.

    """
    problems = [
        f"Item {number}: {problem}"
        for number, item in _numbered_dicts(items)
        for problem in site_markdown_problems(item.get("content"))
    ]
    if problems:
        raise ValidationError(problems)


def validate_role_ids(role_ids: object) -> None:
    """Refuse anything but a list of Discord role ids, which the Django admin takes as raw JSON.

    Args:
        role_ids: The stored list of role ids.

    Raises:
        ValidationError: If it is not a list, or an entry is not a string of digits.

    """
    if not isinstance(role_ids, list) or not all(isinstance(rid, str) and rid.isdecimal() for rid in role_ids):
        raise ValidationError('Use a list of Discord role IDs in quotes, for example ["1234567890123456789"].')


def _numbered_dicts(entries: object) -> list[tuple[int, dict]]:
    """Pair each dict in the list with its position, counted from 1.

    Returns:
        The pairs; anything that is not a list of dicts is skipped, as the templates do.

    """
    if not isinstance(entries, list):
        return []
    return [(number, entry) for number, entry in enumerate(entries, start=1) if isinstance(entry, dict)]
