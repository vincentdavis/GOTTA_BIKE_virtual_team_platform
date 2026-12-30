"""Saved keys and passwords are never shown again, and only a superuser may change them."""

import re
from unittest.mock import patch

import pytest
from constance import config
from django.conf import settings
from django.urls import reverse

from apps.accounts.secret_settings import SECRET_DESTINATIONS, is_secret

SAVED = "saved-value-0123456789"
TYPED = "typed-value-9876543210"
SECRETS = sorted(key for key in settings.CONSTANCE_CONFIG if is_secret(key))
SECTION_OF = {
    key: name.lower().replace(" ", "_") for name, keys in settings.CONSTANCE_CONFIG_FIELDSETS.items() for key in keys
}


@pytest.fixture
def saved_secrets(db):
    """Give every secret a value."""
    for key in SECRETS:
        setattr(config, key, SAVED)


@pytest.fixture
def superuser_client(client, superuser):
    """Log the test client in as a superuser.

    Returns:
        The client.

    """
    client.force_login(superuser)
    return client


def _page(client, key: str) -> str:
    """Open the settings page that holds a setting.

    Returns:
        The page.

    """
    response = client.get(reverse("config_section_page", args=[SECTION_OF[key]]))
    assert response.status_code == 200
    return response.content.decode()


def _whole_form(section: str, **changes) -> dict:
    """Build what a section's form sends when nothing but ``changes`` was typed.

    Returns:
        The form data.

    """
    keys = next(k for n, k in settings.CONSTANCE_CONFIG_FIELDSETS.items() if n.lower().replace(" ", "_") == section)
    data = {key: getattr(config, key) for key in keys if not is_secret(key) and key not in SECRET_DESTINATIONS}
    return {key: value for key, value in data.items() if value is not False} | changes


def _save(client, key: str, **changes) -> str:
    """Save the section that holds a setting.

    Returns:
        The form as it comes back.

    """
    section = SECTION_OF[key]
    response = client.post(reverse("config_section_update", args=[section]), _whole_form(section, **changes))
    assert response.status_code == 200
    return response.content.decode()


# --- never shown ---------------------------------------------------------------------------


@pytest.mark.parametrize("key", SECRETS)
@pytest.mark.usefixtures("saved_secrets")
def test_a_saved_secret_is_on_no_page(client, app_admin, superuser, key) -> None:
    for user in (app_admin, superuser):
        client.force_login(user)
        page = _page(client, key)
        assert key in page
        assert SAVED not in page
        assert ">Set</span>" in page


@pytest.mark.django_db
@pytest.mark.parametrize("key", SECRETS)
def test_a_missing_secret_says_so(admin_authed_client, key) -> None:
    setattr(config, key, "")
    assert ">Not set</span>" in _page(admin_authed_client, key)


@pytest.mark.usefixtures("saved_secrets")
def test_a_saved_secret_is_not_in_the_form_that_comes_back(superuser_client) -> None:
    page = _save(superuser_client, "DBOT_AUTH_KEY", DBOT_AUTH_KEY=TYPED)
    assert TYPED not in page
    assert SAVED not in page


@pytest.mark.usefixtures("saved_secrets")
def test_the_django_admin_does_not_show_them_either(superuser_client) -> None:
    page = superuser_client.get(reverse("admin:constance_config_changelist")).content.decode()
    assert 'name="DBOT_AUTH_KEY"' in page
    assert SAVED not in page


# --- app admins ----------------------------------------------------------------------------


@pytest.mark.usefixtures("saved_secrets")
def test_an_app_admin_gets_no_field_for_a_secret(admin_authed_client) -> None:
    for key in (*SECRETS, *SECRET_DESTINATIONS):
        page = _page(admin_authed_client, key)
        assert f'name="{key}' not in page
        assert "Only a superuser can change this" in page


@pytest.mark.usefixtures("saved_secrets")
@pytest.mark.parametrize("key", SECRETS)
@pytest.mark.parametrize("sent", ["", "__remove"])
def test_an_app_admin_cannot_change_a_secret(admin_authed_client, key, sent) -> None:
    with patch("apps.accounts.views.logfire.warning") as log:
        page = _save(admin_authed_client, key, **{f"{key}{sent}": "chosen-by-an-app-admin"})
    assert getattr(config, key) == SAVED
    assert f"{key}: Only a superuser can change this." in page
    assert "chosen-by-an-app-admin" not in f"{page}{log.call_args_list}"


@pytest.mark.django_db
@pytest.mark.parametrize("key", SECRET_DESTINATIONS)
def test_an_app_admin_cannot_redirect_a_secret(admin_authed_client, key) -> None:
    before = getattr(config, key)
    _save(admin_authed_client, key, **{key: "https://elsewhere.example.com/"})
    assert getattr(config, key) == before


@pytest.mark.usefixtures("saved_secrets")
def test_an_app_admin_can_still_save_the_rest_of_the_page(admin_authed_client) -> None:
    address = config.ZRAPP_API_URL
    for key, change in (("DBOT_AUTH_KEY", {"GUILD_NAME": "Renamed"}), ("ZRAPP_API_KEY", {"ZR_CATEGORY_SUFFIX": "x"})):
        page = _save(admin_authed_client, key, **change)
        assert "Settings saved successfully!" in page
        assert getattr(config, key) == SAVED
    assert config.GUILD_NAME == "Renamed"
    assert address == config.ZRAPP_API_URL


# --- superusers ----------------------------------------------------------------------------


@pytest.mark.usefixtures("saved_secrets")
@pytest.mark.parametrize("typed", [{}, {"DBOT_AUTH_KEY": ""}, {"DBOT_AUTH_KEY": "   "}])
def test_a_blank_field_keeps_the_saved_value(superuser_client, typed) -> None:
    page = _save(superuser_client, "DBOT_AUTH_KEY", **typed)
    assert "Settings saved successfully!" in page
    assert config.DBOT_AUTH_KEY == SAVED


@pytest.mark.usefixtures("saved_secrets")
def test_a_superuser_replaces_a_secret(superuser_client) -> None:
    page = _save(superuser_client, "DBOT_AUTH_KEY", DBOT_AUTH_KEY=TYPED)
    assert config.DBOT_AUTH_KEY == TYPED
    assert config.DISCORD_BOT_TOKEN == SAVED
    assert "DBOT_AUTH_KEY: New value saved." in page


@pytest.mark.usefixtures("saved_secrets")
def test_a_superuser_removes_a_secret(superuser_client) -> None:
    page = _save(superuser_client, "DBOT_AUTH_KEY", DBOT_AUTH_KEY__remove="on")
    assert not config.DBOT_AUTH_KEY
    assert "DBOT_AUTH_KEY: Removed." in page


@pytest.mark.usefixtures("saved_secrets")
def test_replacing_and_removing_at_once_does_neither(superuser_client) -> None:
    page = _save(superuser_client, "DBOT_AUTH_KEY", DBOT_AUTH_KEY=TYPED, DBOT_AUTH_KEY__remove="on")
    assert config.DBOT_AUTH_KEY == SAVED
    assert "Type a new value or tick Remove, not both." in page


@pytest.mark.django_db
def test_a_superuser_can_change_where_a_secret_is_sent(superuser_client) -> None:
    _save(superuser_client, "ZRAPP_API_URL", ZRAPP_API_URL="https://api.example.com/")
    assert config.ZRAPP_API_URL == "https://api.example.com/"


@pytest.mark.usefixtures("saved_secrets")
def test_the_django_admin_keeps_a_blank_secret_and_saves_a_typed_one(superuser_client) -> None:
    url = reverse("admin:constance_config_changelist")
    form = superuser_client.get(url).context["form"]
    data = {name: form.get_initial_for_field(field, name) for name, field in form.fields.items()}
    data = {name: value for name, value in data.items() if value is not None and value is not False}
    for key in SECRETS:
        data[key] = ""
    data["DISCORD_BOT_TOKEN"] = TYPED

    assert superuser_client.post(url, data).status_code == 302
    assert config.DISCORD_BOT_TOKEN == TYPED
    assert config.DBOT_AUTH_KEY == SAVED


# --- the next one added --------------------------------------------------------------------


def test_a_setting_named_like_a_secret_has_the_secret_type() -> None:
    """Hiding goes by type, so a key added as plain text would be shown to every app admin."""
    named = {key for key in settings.CONSTANCE_CONFIG if re.search(r"(_KEY|TOKEN|SECRET|PASSWORD)$", key)}
    assert named == set(SECRETS)
