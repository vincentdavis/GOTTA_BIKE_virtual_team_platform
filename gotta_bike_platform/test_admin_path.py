"""The Django admin can be moved off /admin/, and says nothing about where it went."""

import json
import os
import subprocess  # noqa: S404
import sys
from pathlib import Path

import pytest
from django.core.exceptions import ImproperlyConfigured

from gotta_bike_platform.admin_path import clean_admin_path

_ROOT = Path(__file__).resolve().parent.parent
_MOVED = "test-only-0123456789abcdef"
_REPORT = """
import json, django
django.setup()
from django.urls import Resolver404, resolve, reverse
def found(path):
    try:
        return resolve(path).namespace == "admin"
    except Resolver404:
        return False
report = {"login": reverse("admin:login"), "old": found("/admin/"), "old_login": found("/admin/login/")}
print("REPORT" + json.dumps(report))
"""


def _start(admin_path: str) -> subprocess.CompletedProcess:
    """Load the site in a new process: the address is read once, when it starts.

    Args:
        admin_path: The value of ``ADMIN_PATH``.

    Returns:
        The completed process.

    """
    env = {**os.environ, "DJANGO_SETTINGS_MODULE": "gotta_bike_platform.settings", "ADMIN_PATH": admin_path}
    env["LOGFIRE_TOKEN"] = ""
    return subprocess.run([sys.executable, "-c", _REPORT], cwd=_ROOT, env=env, capture_output=True, text=True)  # noqa: S603


def _report(admin_path: str) -> dict:
    result = _start(admin_path)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout.split("REPORT")[1].splitlines()[0])


def test_a_moved_admin_leaves_nothing_at_the_old_address():
    assert _report(f"/{_MOVED}/") == {"login": f"/{_MOVED}/login/", "old": False, "old_login": False}


def test_it_stays_at_admin_when_nothing_is_set():
    assert _report("") == {"login": "/admin/login/", "old": True, "old_login": True}


def test_a_value_that_cannot_be_used_stops_the_start_without_repeating_it():
    result = _start("https://example.com/hidden")
    assert result.returncode != 0
    assert "ADMIN_PATH must be" in result.stderr
    assert "example.com/hidden" not in result.stderr + result.stdout


@pytest.mark.parametrize("value", ["", "  ", "/", "admin", "/admin/"])
def test_blank_and_admin_mean_the_default(value):
    assert clean_admin_path(value) == "admin"


@pytest.mark.parametrize("value", [_MOVED, f"/{_MOVED}", f"{_MOVED}/", f" /{_MOVED}/ \n"])
def test_spaces_and_slashes_around_it_are_ignored(value):
    assert clean_admin_path(value) == _MOVED


@pytest.mark.parametrize(
    "value",
    [
        "events",
        "short-one",
        "https://example.com/abcdefghij",
        "<path:everything>/abcdef",
        "a b c d e f g h i j",
        "../../../../etcetera",
    ],
)
def test_a_short_or_odd_value_is_refused_and_not_repeated(value):
    with pytest.raises(ImproperlyConfigured) as refused:
        clean_admin_path(value)
    assert value not in str(refused.value)
