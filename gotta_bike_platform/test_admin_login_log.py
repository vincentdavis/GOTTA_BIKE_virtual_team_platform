"""A refused admin login leaves a line in the log, without what was typed."""

import pytest
from django.contrib.auth import get_user_model
from django.urls import reverse

from gotta_bike_platform import admin_login

RIGHT = "right-password-for-tests"
WRONG = "wrong-password-for-tests"


@pytest.fixture
def warnings(monkeypatch) -> list:
    """Collect what is logged as a warning.

    Returns:
        The list the warnings are added to.

    """
    seen: list = []
    monkeypatch.setattr(admin_login.logfire, "warning", lambda message, **kwargs: seen.append((message, kwargs)))
    return seen


def _log_in(client, username: str, password: str, **headers):
    return client.post(
        reverse("admin:login"), {"username": username, "password": password}, secure=True, headers=headers
    )


@pytest.mark.django_db
def test_a_wrong_password_is_logged_with_the_address_and_nothing_typed(client, warnings):
    get_user_model().objects.create_superuser(username="the-boss", password=RIGHT)
    assert _log_in(client, "the-boss", WRONG, **{"X-Real-IP": "203.0.113.7"}).status_code == 200
    assert warnings == [("Admin login failed from {ip}", {"ip": "203.0.113.7"})]


@pytest.mark.django_db
def test_an_unknown_username_is_logged_the_same_way(client, warnings):
    _log_in(client, "nobody", WRONG, **{"X-Real-IP": "2001:db8::7"})
    assert warnings == [("Admin login failed from {ip}", {"ip": "2001:db8::7"})]


@pytest.mark.django_db
def test_the_right_password_on_an_account_that_is_not_staff_is_logged(client, warnings):
    get_user_model().objects.create_user(username="a-rider", password=RIGHT)
    assert _log_in(client, "a-rider", RIGHT, **{"X-Real-IP": "203.0.113.7"}).status_code == 200
    assert len(warnings) == 1


@pytest.mark.django_db
def test_a_login_that_works_is_not_logged_as_failed(client, warnings):
    get_user_model().objects.create_superuser(username="the-boss", password=RIGHT)
    assert _log_in(client, "the-boss", RIGHT).status_code == 302
    assert warnings == []


@pytest.mark.parametrize(
    ("headers", "logged"),
    [
        ({}, "198.51.100.1"),
        ({"HTTP_X_REAL_IP": "not an address"}, "unknown"),
        ({"HTTP_X_REAL_IP": " 203.0.113.7 "}, "203.0.113.7"),
    ],
)
def test_only_an_address_is_ever_logged(rf, headers, logged):
    assert admin_login.visitor_address(rf.get("/", REMOTE_ADDR="198.51.100.1", **headers)) == logged
