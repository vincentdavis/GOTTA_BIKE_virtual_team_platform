"""Who may manage site pages, and who may edit one of them.

Managing is for page admins: creating and deleting pages, and each page's address, publishing,
menu, access and editors. Editing one page's title and content is also open to anyone holding a
Discord role listed on that page (``Page.editor_role_ids``).
"""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from django.contrib.auth.models import AnonymousUser

    from apps.accounts.models import User
    from apps.cms.models import Page


def can_manage_pages(user: User | AnonymousUser) -> bool:
    """Check whether someone manages every page.

    Args:
        user: The requesting user.

    Returns:
        True for superusers, app admins and pages admins.

    """
    return user.is_superuser or getattr(user, "is_app_admin", False) or getattr(user, "is_pages_admin", False)


def can_edit_page(user: User | AnonymousUser, page: Page) -> bool:
    """Check whether someone may edit this page's title and content.

    Args:
        user: The requesting user.
        page: The page they want to edit.

    Returns:
        True for page admins, and for anyone holding one of the page's editor roles.

    """
    if not user.is_authenticated:
        return False
    return can_manage_pages(user) or any(user.has_discord_role(role_id) for role_id in page.editor_role_ids or [])
