"""A page admin can name Discord roles whose holders edit one page, and nothing beyond it."""

import pytest
from bs4 import BeautifulSoup
from constance.test import override_config
from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import ValidationError
from django.urls import reverse

from apps.accounts.models import User
from apps.cms.forms import PageContentForm, PageForm
from apps.cms.models import Page
from apps.cms.permissions import can_edit_page
from apps.team.models import DiscordRole

EDITOR_ROLE = "1000000000000000001"
OTHER_ROLE = "1000000000000000002"
BOT_ROLE = "1000000000000000003"
EVERYONE_ROLE = "1000000000000000004"

EMPTY_PARTS = {"cards_above": "", "cards_below": "", "accordions": "", "hero_title": "", "hero_subtitle": ""}


def _user(name: str, *, roles: tuple[str, ...] = (), **permissions: bool) -> User:
    return User.objects.create_user(
        username=name,
        password="x",  # noqa: S106
        discord_id=str(2 * 10**17 + User.objects.count()),
        discord_username=name,
        discord_roles={role: f"Role {role[-1]}" for role in roles},
        permission_overrides=permissions,
    )


@pytest.fixture(autouse=True)
def discord_roles(db) -> None:
    DiscordRole.objects.create(role_id=EDITOR_ROLE, name="Communications", position=3)
    DiscordRole.objects.create(role_id=OTHER_ROLE, name="Bike Mechanics", position=2)
    DiscordRole.objects.create(role_id=BOT_ROLE, name="Some Bot", managed=True)
    DiscordRole.objects.create(role_id=EVERYONE_ROLE, name="@everyone")


@pytest.fixture
def page() -> Page:
    return Page.objects.create(
        slug="kit",
        title="Team kit",
        content="Old words",
        status=Page.Status.PUBLISHED,
        editor_role_ids=[EDITOR_ROLE],
    )


@pytest.fixture
def editor() -> User:
    return _user("editor", roles=(EDITOR_ROLE,), team_member=True)


@pytest.fixture
def pages_admin() -> User:
    return _user("pagesadmin", team_member=True, pages_admin=True)


def _admin_post(**changes: object) -> dict[str, object]:
    return {
        "title": "Team kit",
        "slug": "kit",
        "status": "published",
        "content": "Words",
        "nav_order": "0",
        "nav_location": "main_nav",
        **EMPTY_PARTS,
        **changes,
    }


# Choosing the roles


def test_a_page_admin_chooses_editor_roles_when_creating_a_page(client, pages_admin) -> None:
    client.force_login(pages_admin)
    form_page = client.get(reverse("cms:page_create")).content.decode()
    assert "Communications" in form_page
    assert "Bike Mechanics" in form_page

    response = client.post(reverse("cms:page_create"), _admin_post(editor_role_ids=[EDITOR_ROLE, OTHER_ROLE]))

    assert response.status_code == 302
    assert set(Page.objects.get(slug="kit").editor_role_ids) == {EDITOR_ROLE, OTHER_ROLE}


def test_a_page_admin_can_take_every_editor_role_away(client, page, pages_admin) -> None:
    client.force_login(pages_admin)

    response = client.post(reverse("cms:page_edit", args=[page.pk]), _admin_post())

    assert response.url == reverse("cms:page_list")
    page.refresh_from_db()
    assert page.editor_role_ids == []


def test_bot_roles_and_everyone_are_not_offered(client, pages_admin) -> None:
    form = PageForm()
    assert [name for _, name in form.fields["editor_role_ids"].choices] == ["Bike Mechanics", "Communications"]

    client.force_login(pages_admin)
    response = client.post(reverse("cms:page_create"), _admin_post(editor_role_ids=[EVERYONE_ROLE]))
    assert response.status_code == 200
    assert "editor_role_ids" in response.context["form"].errors
    assert not Page.objects.exists()


def test_chosen_roles_come_first_and_a_deleted_one_is_not_dropped(page) -> None:
    page.editor_role_ids = ["999", EDITOR_ROLE]

    choices = PageForm(instance=page).fields["editor_role_ids"].choices

    assert [name for _, name in choices] == ["Communications", "Unknown role (999)", "Bike Mechanics"]


@pytest.mark.parametrize("value", ["123", [123], ["abc"], {"1": "x"}])
def test_the_django_admin_refuses_a_badly_typed_list(page, value) -> None:
    page.editor_role_ids = value
    with pytest.raises(ValidationError) as error:
        page.full_clean()
    assert "editor_role_ids" in error.value.message_dict


# Editing with a role


def test_an_editor_changes_the_page_and_comes_back_to_it(client, page, editor) -> None:
    client.force_login(editor)
    assert reverse("cms:page_edit", args=[page.pk]) in client.get(page.get_absolute_url()).content.decode()

    response = client.post(
        reverse("cms:page_edit", args=[page.pk]), {"title": "New kit", "content": "New words", **EMPTY_PARTS}
    )

    assert response.url == page.get_absolute_url()
    page.refresh_from_db()
    assert (page.title, page.content) == ("New kit", "New words")


def test_an_editor_cannot_change_the_page_settings(client, page, editor) -> None:
    Page.objects.filter(pk=page.pk).update(require_team_member=True, show_in_nav=True, nav_order=4)
    client.force_login(editor)
    url = reverse("cms:page_edit", args=[page.pk])

    body = client.get(url).content.decode()
    for name in PageForm.Meta.fields:
        shown = f'name="{name}"' in body
        assert shown == (name in PageContentForm.Meta.fields), name
    assert reverse("cms:page_delete", args=[page.pk]) not in body
    assert reverse("cms:page_list") not in body

    client.post(
        url, _admin_post(title="New", slug="moved", status="draft", nav_order="9", editor_role_ids=[OTHER_ROLE])
    )

    page.refresh_from_db()
    assert page.title == "New"
    assert (page.slug, page.status, page.nav_order) == ("kit", Page.Status.PUBLISHED, 4)
    assert page.require_team_member
    assert page.show_in_nav
    assert page.editor_role_ids == [EDITOR_ROLE]


def test_an_editor_cannot_add_other_editors(client, page, editor) -> None:
    """Try every way in: the page's own form, a new page, and the Django admin."""
    client.force_login(editor)
    edit_url = reverse("cms:page_edit", args=[page.pk])
    more_roles = _admin_post(title="Saved", editor_role_ids=[EDITOR_ROLE, OTHER_ROLE])

    assert "Bike Mechanics" not in client.get(edit_url).content.decode()  # the roles are not even listed
    assert client.post(edit_url, more_roles).status_code == 302
    assert client.post(reverse("cms:page_create"), {**more_roles, "slug": "mine"}).status_code == 403
    for is_staff in (False, True):
        User.objects.filter(pk=editor.pk).update(is_staff=is_staff)
        admin_url = reverse("admin:cms_page_change", args=[page.pk])
        response = client.post(admin_url, {**more_roles, "editor_role_ids": f'["{EDITOR_ROLE}", "{OTHER_ROLE}"]'})
        assert response.status_code == (403 if is_staff else 302)

    page.refresh_from_db()
    assert page.title == "Saved"  # their own change went in, the extra role did not
    assert page.editor_role_ids == [EDITOR_ROLE]
    assert Page.objects.count() == 1


def test_an_editor_cannot_manage_pages(client, page, editor) -> None:
    client.force_login(editor)
    for url in (
        reverse("cms:page_list"),
        reverse("cms:page_create"),
        reverse("cms:page_delete", args=[page.pk]),
    ):
        assert client.get(url).status_code == 403
        assert client.post(url).status_code == 403
    assert Page.objects.filter(pk=page.pk).exists()


def test_a_role_edits_only_the_pages_that_name_it(client, page, editor) -> None:
    other_page = Page.objects.create(slug="rules", title="Rules", status=Page.Status.PUBLISHED)
    client.force_login(editor)

    assert client.get(reverse("cms:page_edit", args=[other_page.pk])).status_code == 403
    assert "Edit page" not in client.get(other_page.get_absolute_url()).content.decode()


def test_others_cannot_edit(client, page) -> None:
    url = reverse("cms:page_edit", args=[page.pk])
    assert client.get(url).status_code == 302  # to sign in
    assert "Edit page" not in client.get(page.get_absolute_url()).content.decode()

    client.force_login(_user("member", roles=(OTHER_ROLE,), team_member=True))
    assert client.get(url).status_code == 403
    assert client.post(url, {"title": "Mine", **EMPTY_PARTS}).status_code == 403
    assert "Edit page" not in client.get(page.get_absolute_url()).content.decode()
    page.refresh_from_db()
    assert page.title == "Team kit"


def test_a_page_with_no_editor_roles_is_for_page_admins(page, editor, pages_admin) -> None:
    page.editor_role_ids = []
    assert not can_edit_page(editor, page)
    assert not can_edit_page(AnonymousUser(), page)
    assert can_edit_page(pages_admin, page)


# Seeing what they edit


def test_a_draft_is_open_to_its_editors_and_page_admins_only(client, page, editor, pages_admin) -> None:
    Page.objects.filter(pk=page.pk).update(status=Page.Status.DRAFT)
    url = page.get_absolute_url()

    assert client.get(url).status_code == 404
    client.force_login(_user("member", roles=(OTHER_ROLE,), team_member=True))
    assert client.get(url).status_code == 404
    for user in (editor, pages_admin):
        client.force_login(user)
        assert client.get(url).status_code == 200


def test_the_home_page_has_the_edit_button_for_its_editors(client, page, editor) -> None:
    with override_config(HOME_PAGE_SLUG=page.slug):
        assert "Edit page" not in client.get("/").content.decode()
        client.force_login(editor)
        assert "Edit page" in client.get("/").content.decode()


# Finding the page list


def _admin_menu(client, url: str) -> list[str]:
    """Read the links under the sidebar's Admin heading.

    Returns:
        Their names, in order, or an empty list when there is no such heading.

    """
    soup = BeautifulSoup(client.get(url).content, "html.parser")
    heading = soup.find("li", class_="menu-title", string="Admin")
    if heading is None:
        return []
    return [link.get_text(strip=True) for item in heading.find_next_siblings("li") for link in item.find_all("a")]


def test_a_pages_admin_has_only_the_page_list_in_the_admin_menu(client, page, pages_admin) -> None:
    client.force_login(pages_admin)
    assert _admin_menu(client, page.get_absolute_url()) == ["Manage Pages"]


def test_an_app_admin_keeps_the_whole_admin_menu(client, page) -> None:
    client.force_login(_user("appadmin", team_member=True, app_admin=True))
    menu = _admin_menu(client, page.get_absolute_url())
    assert menu[0] == "Site Settings"
    assert menu[-2:] == ["Manage Pages", "Analytics"]


def test_an_editor_has_no_admin_menu(client, page, editor) -> None:
    client.force_login(editor)
    assert _admin_menu(client, page.get_absolute_url()) == []
