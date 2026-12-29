"""The links the bot hands out open for people outside Railway.

The bot calls over Railway's private network, so the request's own host is one that no rider's
browser can reach. Every link an endpoint returns must carry the site's public address instead.
"""

import json
from pathlib import Path

import pytest
from constance.test import override_config
from django.contrib.auth import get_user_model
from django.test import Client, override_settings
from django.urls import resolve, reverse

from apps.magic_links.models import MagicLink

API_KEY = "test-bot-key"
GUILD_ID = 42
RIDER = "700000000000000001"
PRIVATE_HOST = "app.railway.internal"
PUBLIC = "https://app.example.com"

APPLICATION = {"discord_id": "700000000000000002", "discord_username": "new_rider"}


def _call(client, method: str, path: str, *, host: str, body: dict | None = None) -> dict:
    """Call a bot endpoint as the bot does.

    Returns:
        The answer.

    """
    with override_config(DBOT_AUTH_KEY=API_KEY, GUILD_ID=GUILD_ID):
        response = client.generic(
            method,
            f"/api/dbot/{path}",
            json.dumps(body) if body is not None else "",
            content_type="application/json",
            HTTP_HOST=host,
            HTTP_X_API_KEY=API_KEY,
            HTTP_X_GUILD_ID=str(GUILD_ID),
            HTTP_X_DISCORD_USER_ID=RIDER,
        )
    assert response.status_code == 200, response.content
    return response.json()


def _links(client, host: str) -> dict[str, str]:
    """Collect every link the bot's endpoints return.

    Returns:
        ``{endpoint: link}``.

    """
    get_user_model().objects.create_user(username="ana", discord_id=RIDER)
    channel = {"discord_ids": [RIDER], "channel_name": "general"}
    application = f"membership_application/{APPLICATION['discord_id']}"
    return {
        "recent videos": _call(client, "GET", "recent_videos", host=host)["team_feed_url"],
        "in channel": _call(client, "POST", "roster_filter", host=host, body=channel)["url"],
        "new application": _call(client, "POST", "membership_application", host=host, body=APPLICATION)[
            "application_url"
        ],
        "same application again": _call(client, "POST", "membership_application", host=host, body=APPLICATION)[
            "application_url"
        ],
        "application lookup": _call(client, "GET", application, host=host)["application_url"],
    }


@pytest.mark.django_db
@override_settings(RAILWAY_PRIVATE_DOMAIN=PRIVATE_HOST, ALLOWED_HOSTS=["localhost", "app.example.com", PRIVATE_HOST])
def test_links_are_public_when_the_bot_calls_over_the_private_network(client) -> None:
    for name, link in _links(client, f"{PRIVATE_HOST}:8080").items():
        assert link.startswith(f"{PUBLIC}/"), name
        assert resolve(link.removeprefix(PUBLIC)), name


@pytest.mark.django_db
@override_settings(RAILWAY_PRIVATE_DOMAIN="", ALLOWED_HOSTS=["localhost"])
def test_links_keep_the_host_the_bot_called_when_it_is_not_private(client) -> None:
    for name, link in _links(client, "localhost:8000").items():
        assert link.startswith("http://localhost:8000/"), name


@pytest.mark.django_db
def test_no_link_signs_anybody_in(client) -> None:
    """A link posted in Discord can be forwarded, so it must be safe in anybody's hands."""
    for name, link in _links(client, "localhost:8000").items():
        browser = Client()
        browser.get(link.removeprefix("http://localhost:8000"), follow=True)
        assert "_auth_user_id" not in browser.session, name


@pytest.mark.django_db
def test_the_bot_cannot_get_a_sign_in_link(client) -> None:
    """The bot sends the Team Links page's own address, and signing in leads back to it."""
    with override_config(DBOT_AUTH_KEY=API_KEY, GUILD_ID=GUILD_ID):
        response = client.get(
            "/api/dbot/team_links",
            headers={"X-API-Key": API_KEY, "X-Guild-Id": str(GUILD_ID), "X-Discord-User-Id": RIDER},
        )
    assert response.status_code == 404
    assert not MagicLink.objects.exists()

    page = client.get(reverse("team:links"))
    assert page.status_code == 302
    assert page["Location"].endswith("?next=/team/links/")


def test_nothing_creates_a_sign_in_link() -> None:
    """The old ones may run out; no code may make a new one."""
    root = Path(__file__).parents[2]
    makers = [
        path.relative_to(root).as_posix()
        for folder in ("apps", "gotta_bike_platform")
        for path in (root / folder).rglob("*.py")
        if "magic_links" not in path.parts and not path.name.startswith("test") and "MagicLink" in path.read_text()
    ]
    # The settings line names the app's config class, nothing more.
    assert makers == ["gotta_bike_platform/settings.py"]


def test_no_endpoint_builds_a_link_from_the_request() -> None:
    """Only ``_public_site_url`` may use the request's own address."""
    source = (Path(__file__).parent / "api.py").read_text()
    assert source.count("request.build_absolute_uri(") == 1
