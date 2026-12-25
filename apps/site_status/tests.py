"""The status page: who may see it, what it says, and what it must never hide.

The one that matters most is ``test_a_healthy_copy_of_old_data_is_not_working``: the page exists
because that case once ran for ten days looking fine.
"""

from datetime import timedelta
from unittest.mock import patch

import pytest
from constance.test import override_config
from django.apps import apps as django_apps
from django.core.cache import cache
from django.db import DatabaseError
from django.urls import reverse
from django.utils import timezone

from apps.accounts.login_help import OAuthProblem
from apps.accounts.tasks import clear_expired_sessions
from apps.rider_data import services
from apps.rider_data.models import RiderProfile
from apps.site_status import checks, sign_ins
from apps.site_status.checks import State
from apps.site_status.models import SignInEvent, StatusNote
from apps.zwiftpower.models import ZPTeamRiders
from apps.zwiftracing.models import ZRRider

pytestmark = pytest.mark.django_db

Outcome = SignInEvent.Outcome
TASK_PATHS = {
    "sync_rider_profiles": "apps.rider_data.tasks.sync_rider_profiles",
    "update_team_riders": "apps.zwiftpower.tasks.update_team_riders",
    "sync_zr_riders": "apps.zwiftracing.tasks.sync_zr_riders",
    "sync_race_ready_roles": "apps.accounts.tasks.sync_race_ready_roles",
}


@pytest.fixture(autouse=True)
def _no_cached_checks():
    """Drop the minute-long cache, which would carry one test's numbers into the next."""
    cache.delete(checks.CACHE_KEY)
    yield
    cache.delete(checks.CACHE_KEY)


@pytest.fixture(autouse=True)
def zauth(monkeypatch):
    """Stand in for zauth, which is not set up until a test says what it answers.

    Returns:
        ``zauth(answer)``, with None for no answer.

    """
    monkeypatch.setattr(checks.zwift_client, "is_configured", lambda: False)

    def answers(answer):
        monkeypatch.setattr(checks.zwift_client, "is_configured", lambda: True)
        monkeypatch.setattr(checks.zwift_client, "get_service_status", lambda: answer)

    return answers


@pytest.fixture
def run():
    """Record a finished background task.

    Returns:
        ``run(task, result, hours_ago=1, status="SUCCESSFUL")``.

    """
    results = django_apps.get_model("django_tasks_database", "DBTaskResult")

    def make(task, result, *, hours_ago=1.0, status="SUCCESSFUL"):
        return results.objects.create(
            task_path=TASK_PATHS[task],
            status=status,
            finished_at=timezone.now() - timedelta(hours=hours_ago),
            args_kwargs={"args": [], "kwargs": {}},
            return_value=result,
            queue_name="default",
            backend_name="default",
            priority=0,
        )

    return make


def _profile(zwid=555, **ages) -> RiderProfile:
    """Create a profile whose sources were read the given number of hours ago.

    Returns:
        The profile.

    """
    now = timezone.now()
    return RiderProfile.objects.create(
        zwid=zwid,
        name=f"Rider {zwid}",
        sources={
            source: {"present": True, "fetched_at": (now - timedelta(hours=hours)).isoformat()}
            for source, hours in ages.items()
        },
        fetched_at=now,
        last_requested_at=now,
    )


def _signed_in(outcome, count=1, *, minutes_ago=5) -> None:
    at = timezone.now() - timedelta(minutes=minutes_ago)
    SignInEvent.objects.bulk_create([SignInEvent(outcome=outcome, at=at) for _ in range(count)])


def _check(name):
    return next(check for check in checks.site_checks() if check.name == name)


def _text(check) -> str:
    return " | ".join([*check.lines, *check.aside])


# --- Who may see it ----------------------------------------------------------


def test_the_page_needs_a_login(client):
    response = client.get(reverse("site_status:status"))

    assert response.status_code == 302
    assert "/accounts/login/" in response["Location"]


def test_the_address_works_without_a_trailing_slash(client, user):
    client.force_login(user)

    assert client.get("/status", follow=True).status_code == 200


def test_anybody_signed_in_can_open_it_not_only_team_members(client, user):
    client.force_login(user)

    body = client.get(reverse("site_status:status")).content.decode()

    assert "Signing in" in body
    assert "For admins" not in body


def test_an_empty_site_is_not_reported_as_broken(client, user):
    client.force_login(user)

    body = client.get(reverse("site_status:status")).content.decode()

    assert "Everything is working" in body
    assert "No data yet" in body


# --- Old data ----------------------------------------------------------------


def test_a_healthy_copy_of_old_data_is_not_working(run):
    """The copy ran an hour ago and succeeded; what it copied was ten days old."""
    _profile(zwiftpower=14, zwiftracing=240)
    run("sync_rider_profiles", {"fetched": 1, "changed": 0})
    run("sync_zr_riders", {"status": "complete", "processed": 5, "changed": 0})
    run("update_team_riders", {"created": 0, "updated": 5, "changed": 2, "left": 0})

    racing = _check("Zwift Racing")

    assert _check("Rider profiles").state == State.WORKING
    assert _check("ZwiftPower").state == State.WORKING
    assert racing.state == State.STOPPED
    assert "their numbers are from 10 days ago" in _text(racing)


@pytest.mark.parametrize(("hours", "state"), [(26, State.WORKING), (49, State.WORKING), (60, State.LATE)])
def test_a_normal_nights_lag_is_not_late(run, hours, state):
    """Zauth reads daily and we copy nightly, so two days old can be right on time."""
    _profile(zwiftracing=hours)
    run("sync_zr_riders", {"status": "complete", "processed": 5})

    assert _check("Zwift Racing").state == state


@pytest.mark.parametrize(
    ("hours", "state", "line"),
    [
        (5, State.WORKING, "Racing scores, weights and zFTP: numbers from 5 hours ago"),
        (60, State.LATE, "Racing scores, weights and zFTP may be out of date: their numbers are from 2 days ago"),
        (240, State.STOPPED, "their numbers are from 10 days ago, and normally arrive daily"),
    ],
)
def test_zwifts_own_numbers_are_judged_by_their_age(run, hours, state, line):
    """The other two sources and the copy itself are all fine, and must not cover for it."""
    _profile(zwift_api=hours, zwiftpower=5, zwiftracing=5)
    run("sync_rider_profiles", {"fetched": 1, "changed": 0})

    zwift = _check("Zwift")

    assert zwift.state == state
    assert line in _text(zwift)
    assert _check("ZwiftPower").state == State.WORKING


def test_the_zwift_line_counts_members_who_linked_their_account(linked, user):
    """An older verification, or a rider nobody here is, is not a linked member."""
    user.zwid, user.zwid_verified, user.zwid_verification_method = 556, True, "legacy"
    user.save()
    _profile(777, zwiftpower=5)

    zwift = _check("Zwift")

    assert zwift.lines == ["1 member with a linked Zwift account"]
    assert zwift.state == State.UNKNOWN  # nobody's Zwift numbers held yet


def test_one_fresh_rider_does_not_hide_the_rest():
    """Pressing Update moves one rider's time, and must not turn the page green."""
    _profile(1, zwiftracing=0.1)
    for zwid in (2, 3, 4):
        _profile(zwid, zwiftracing=240)

    assert _check("Zwift Racing").state == State.STOPPED


@override_config(ZWIFTPOWER_TEAM_ID=42)
def test_other_clubs_riders_do_not_decide_it():
    for zwid in (1, 2, 3):
        _profile(zwid, zwiftracing=900)
    ours = _profile(4, zwiftracing=10)
    RiderProfile.objects.filter(pk=ours.pk).update(club_id=42)

    assert _check("Zwift Racing").state == State.WORKING


@pytest.mark.parametrize(
    "result",
    [
        {"status": "failed", "error": "timeout"},
        {"status": "rate_limited", "retry_after": 600},
        {"status": "complete", "processed": 0},
    ],
)
def test_a_run_that_brought_nothing_back_is_not_a_check(run, result):
    """These finish without raising, so the task table calls every one of them successful."""
    run("sync_zr_riders", result, hours_ago=1)
    run("sync_zr_riders", {"status": "complete", "processed": 5}, hours_ago=20)

    racing = _check("Zwift Racing")

    assert racing.state == State.LATE
    assert "Roster checked 20 hours ago" in racing.aside


def test_a_club_read_in_pages_counts_once_the_last_page_is_in(run):
    run("sync_zr_riders", {"status": "paginating", "processed": 999, "changed": 7}, hours_ago=1)
    run("sync_zr_riders", {"status": "complete", "processed": 5, "changed": 1}, hours_ago=3)

    racing = _check("Zwift Racing")

    assert "Roster checked 3 hours ago" in racing.aside
    assert "8 changes to rider numbers in the last 24 hours" in racing.lines


def test_the_change_count_covers_a_day_and_is_absent_when_unknown(run):
    run("update_team_riders", {"created": 0, "updated": 5, "left": 0}, hours_ago=2)
    assert "changes" not in _text(_check("ZwiftPower"))

    cache.delete(checks.CACHE_KEY)
    run("update_team_riders", {"changed": 3}, hours_ago=1)
    run("update_team_riders", {"changed": 100}, hours_ago=30)
    assert "3 changes to rider numbers" in _text(_check("ZwiftPower"))


# --- What zauth says about itself --------------------------------------------


def _zauth_says(*, arrived=0.1, waiting=0, oldest=None, failed=(0, 0), succeeded=80) -> dict:
    """Build zauth's answer; ``arrived`` and ``oldest`` are in hours ago.

    Returns:
        The answer.

    """

    def at(hours):
        return None if hours is None else (timezone.now() - timedelta(hours=hours)).isoformat()

    return {
        "rides": {
            "stored_24h": 212,
            "last_received_at": at(arrived),
            "waiting": waiting,
            "oldest_waiting_at": at(oldest),
        },
        "tasks": {"failed_7d": failed[0], "failed_1h": failed[1], "succeeded_1h": succeeded},
    }


def test_every_member_sees_the_rides_and_the_failed_tasks(client, user, zauth):
    """Vincent's call, 2026-12-24: neither is only for admins."""
    zauth(_zauth_says(waiting=3, oldest=0.5, failed=(5, 0)))
    client.force_login(user)

    body = client.get(reverse("site_status:status")).content.decode()

    assert "212 rides stored in the last 24 hours" in body
    assert "3 waiting to be fetched, the oldest for 30 minutes" in body
    assert "Last one arrived 6 minutes ago" in body
    assert "5 background tasks failed in the last 7 days" in body
    assert "Everything is working" in body


@pytest.mark.parametrize(
    ("answer", "state"),
    [
        ({}, State.WORKING),
        ({"waiting": 1, "oldest": 1.9}, State.WORKING),
        ({"waiting": 1, "oldest": 2.1}, State.LATE),
        ({"arrived": 13}, State.LATE),
        ({"arrived": 37}, State.STOPPED),
        # A ride that waits must not make a stop look like a delay.
        ({"arrived": 37, "waiting": 1, "oldest": 2.1}, State.STOPPED),
        ({"arrived": None}, State.UNKNOWN),
        ({"arrived": None, "waiting": 1, "oldest": 2.1}, State.LATE),
    ],
)
def test_when_rides_are_called_late(zauth, answer, state):
    zauth(_zauth_says(**answer))

    assert _check("Rides").state == state


@pytest.mark.parametrize(
    ("failed", "succeeded", "state"),
    [
        ((400, 2), 0, State.WORKING),
        ((400, 3), 0, State.FAILING),
        ((400, 3), 20, State.WORKING),
        ((400, 21), 20, State.FAILING),
    ],
)
def test_when_zauths_work_is_called_failing(zauth, failed, succeeded, state):
    """By the last hour: an outage that is over still shows in the week's count."""
    zauth(_zauth_says(failed=failed, succeeded=succeeded))

    assert _check("Zwift data service").state == state


def test_a_zauth_that_does_not_answer_is_said_to_fail(client, user, zauth):
    zauth(None)
    client.force_login(user)

    body = client.get(reverse("site_status:status")).content.decode()

    assert "Zwift data service is failing" in body
    assert "It did not answer just now" in body
    assert all(check.name != "Rides" for check in checks.site_checks())


def test_zauth_is_left_out_where_none_is_set_up():
    assert not {"Rides", "Zwift data service"} & {check.name for check in checks.site_checks()}


# --- The counts themselves ---------------------------------------------------


def test_the_zwiftpower_club_counts():
    ZPTeamRiders.objects.create(zwid=1, name="Stays")
    ZPTeamRiders.objects.create(zwid=2, name="Joined")
    ZPTeamRiders.objects.create(zwid=3, name="Left", date_left=timezone.now())
    ZPTeamRiders.objects.create(zwid=4, name="Left long ago", date_left=timezone.now() - timedelta(days=30))
    ZPTeamRiders.objects.filter(zwid=1).update(date_created=timezone.now() - timedelta(days=90))

    assert "2 riders in the club, 1 joined and 1 left this week" in _check("ZwiftPower").lines


def test_storing_the_same_profile_twice_is_not_a_change():
    document = {"zwid": 555, "power": {"ftp": 250.5}, "category": {"racing": "Gold"}, "sources": {}}

    assert services.store_profiles([document])["changed"] == 0  # new, not changed
    assert services.store_profiles([{**document, "sources": {"x": {}}}])["changed"] == 0
    result = services.store_profiles([{**document, "category": {"racing": "Platinum"}}])

    assert (result["updated"], result["changed"]) == (1, 1)


def test_the_zwift_racing_sync_counts_real_changes():
    from apps.zwiftracing.tasks import sync_zr_riders

    # More decimals than the column keeps: comparing against the fetched value would call it new.
    rider = {"riderId": 9, "name": "R", "race": {"current": {"rating": 1500.123456}}}
    with patch("apps.zwiftracing.tasks.get_club", return_value=(200, {"riders": [rider]})):
        sync_zr_riders.func()
        assert sync_zr_riders.func()["changed"] == 0
        rider["race"]["current"]["rating"] = 1600
        assert sync_zr_riders.func()["changed"] == 1
    assert ZRRider.objects.count() == 1


@patch("apps.zwiftpower.tasks.ZPClient")
def test_the_zwiftpower_sync_counts_real_changes(zp_client):
    from apps.zwiftpower.tasks import update_team_riders

    rider = {"zwid": 9, "name": "R", "ftp": ["250", 0], "w": ["70.0", 0], "distance": 10}
    zp_client.return_value.__enter__.return_value.fetch_team_riders.side_effect = lambda: [rider]

    update_team_riders.func()
    rider["distance"] = 20  # moves with every ride, and is not where they stand
    assert update_team_riders.func()["changed"] == 0
    rider["ftp"] = ["260", 0]
    assert update_team_riders.func()["changed"] == 1


def test_roles_are_left_out_until_one_is_set_up(run):
    assert all(check.name != "Discord roles" for check in checks.site_checks())

    cache.delete(checks.CACHE_KEY)
    run("sync_race_ready_roles", {"status": "completed", "added": 4, "removed": 2})
    with override_config(RACE_READY_ROLE_ID=1):
        assert "4 roles added and 2 removed in the last 24 hours" in _check("Discord roles").lines


# --- Signing in --------------------------------------------------------------


def test_people_turned_away_do_not_make_sign_in_look_broken():
    _signed_in(Outcome.SUCCESS)
    _signed_in(Outcome.NOT_MEMBER, 8)
    _signed_in(Outcome.EMAIL_UNVERIFIED, 1, minutes_ago=120)

    check = _check("Signing in")

    assert check.state == State.WORKING
    assert "Last hour: 1 signed in, 0 failed, 8 turned away (8 not in our Discord)" in check.lines
    assert (
        "Last 24 hours: 1 signed in, 0 failed, 9 turned away (8 not in our Discord, 1 unverified email)" in check.lines
    )


@pytest.mark.parametrize(
    ("failed", "succeeded", "state"),
    [(2, 0, State.WORKING), (3, 0, State.FAILING), (3, 20, State.WORKING), (21, 20, State.FAILING)],
)
def test_when_sign_in_is_called_failing(failed, succeeded, state):
    _signed_in(Outcome.FAILED, failed)
    _signed_in(Outcome.SUCCESS, succeeded)

    assert _check("Signing in").state == state


def test_a_failed_write_never_costs_somebody_their_sign_in():
    with patch.object(SignInEvent.objects, "create", side_effect=DatabaseError):
        sign_ins.record_success()


def test_a_cancel_or_a_stray_visit_is_not_a_failure(rf):
    callback = "/accounts/discord/login/callback/"
    sign_ins.record_oauth_problem(rf.get(callback, {"state": "s"}), OAuthProblem.CANCELLED)
    sign_ins.record_oauth_problem(rf.get(callback), OAuthProblem.ERROR)
    assert not SignInEvent.objects.exists()

    sign_ins.record_oauth_problem(rf.get(callback, {"state": "s"}), OAuthProblem.ERROR)
    assert SignInEvent.objects.get().outcome == Outcome.FAILED


def test_old_sign_ins_are_swept():
    _signed_in(Outcome.SUCCESS, minutes_ago=60 * 24 * 40)
    _signed_in(Outcome.SUCCESS)

    with override_config(SIGN_IN_EVENT_MAX_DAYS=0):
        assert clear_expired_sessions.func()["sign_in_events"] == 0
    assert clear_expired_sessions.func()["sign_in_events"] == 1
    assert SignInEvent.objects.count() == 1


def test_the_help_page_says_whether_it_is_just_them_and_no_numbers(client):
    help_url = reverse("login_help")
    assert "Sign-in is" not in client.get(help_url).content.decode()

    _signed_in(Outcome.SUCCESS, 2)
    assert "working normally for other people" in client.get(help_url).content.decode()

    _signed_in(Outcome.FAILED, 17)
    body = client.get(help_url).content.decode()
    assert "failing for several people" in body
    assert "17" not in body.split("failing for several people")[1].split("Try again</a>")[0]


# --- The admins' note --------------------------------------------------------


def test_admins_post_replace_and_remove_the_note(client, app_admin):
    client.force_login(app_admin)
    url = reverse("site_status:save_note")

    client.post(url, {"text": "Catching up after a fault"})
    client.post(url, {"text": "  Nearly <b>done</b>  "})
    assert StatusNote.objects.get().text == "Nearly <b>done</b>"
    body = client.get(reverse("site_status:status")).content.decode()
    assert "Note from the admins, just now:" in body
    assert "Nearly &lt;b&gt;done&lt;/b&gt;" in body
    assert "<b>done</b>" not in body

    client.post(url, {"text": "x" * 301})
    assert StatusNote.objects.get().text == "Nearly <b>done</b>"
    client.post(url, {"text": ""})
    assert not StatusNote.objects.exists()


def test_a_member_cannot_post_the_note(client, team_member):
    client.force_login(team_member)

    assert client.post(reverse("site_status:save_note"), {"text": "hi"}).status_code == 403
    assert not StatusNote.objects.exists()


def test_admins_see_failed_tasks(client, app_admin, run):
    run("sync_zr_riders", None, status="FAILED")
    run("sync_zr_riders", None, status="FAILED", hours_ago=30)
    client.force_login(app_admin)

    assert "1 background task failed" in " ".join(client.get(reverse("site_status:status")).content.decode().split())


# --- The viewer's own data ---------------------------------------------------


@pytest.fixture
def linked(team_member):
    """Give the member a verified Zwift account.

    Returns:
        The member.

    """
    team_member.zwid = 555
    team_member.zwid_verified = True
    team_member.zwid_verification_method = "zauth"
    team_member.save()
    return team_member


def test_a_member_sees_their_own_times(client, linked):
    _profile(555, zwift_api=2, zwiftracing=240)
    client.force_login(linked)

    body = client.get(reverse("site_status:your_data")).content.decode()

    assert "2 hours ago" in body
    assert "10 days ago" in body
    assert "No data" in body  # ZwiftPower, which holds nothing for them


def test_without_a_zwift_link_there_is_a_way_to_make_one(client, user):
    client.force_login(user)

    body = client.get(reverse("site_status:status")).content.decode()

    assert "Connect your Zwift account" in body
    assert "Update mine" not in body


def test_update_mine_asks_for_the_viewer_and_then_stops_checking(client, linked):
    _profile(555, zwiftracing=240)
    client.force_login(linked)
    url = reverse("site_status:your_data")
    outcome = {"reached": True, "statuses": {}, "queued": ["zwiftracing"]}

    with patch("apps.site_status.views.request_profile_refresh", return_value=outcome) as refresh:
        body = client.post(url).content.decode()

    refresh.assert_called_once_with(555)
    assert "Checking ZwiftRacing for new data" in body
    assert f"{url}?check=1" in body
    assert f"{url}?check=2" in client.get(url, {"check": 1}).content.decode()
    last = client.get(url, {"check": 3}).content.decode()
    assert "?check=" not in last
    assert "Finished checking" in last


def test_update_mine_is_refused_without_a_verified_account(client, user):
    client.force_login(user)

    with patch("apps.site_status.views.request_profile_refresh") as refresh:
        body = client.post(reverse("site_status:your_data")).content.decode()

    refresh.assert_not_called()
    assert "Connect your Zwift account first" in body
    assert "?check=" not in body
