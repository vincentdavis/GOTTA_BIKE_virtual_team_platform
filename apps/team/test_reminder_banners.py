"""The verification reminders: closing one for the day, and saying a verification has expired.

Both sit above every page, so what matters is when they stay away and when they come back:
closing hides one banner until the rider's own next day, but never something it had not said
yet. And the rider's reminder no longer leaves at the moment their verification lapses.
"""

from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
from django.contrib.sessions.backends.db import SessionStore
from django.core.cache import cache
from django.test import RequestFactory
from django.urls import reverse
from django.utils import timezone

from apps.events.models import Event, Squad, SquadMember
from apps.team.context_processors import expiring_verifications
from apps.team.models import RaceReadyRecord
from apps.team.reminder_banners import OWN_BANNER, SQUAD_BANNER, hide_until_tomorrow, is_hidden

OWN = 'id="verification-reminder"'
SQUAD = 'id="squad-reminder"'


@pytest.fixture(autouse=True)
def _clear_cache():
    """Start from an empty cache: per-user keys collide when rolled-back row ids are reused."""
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def rider(user_model):
    """Build a member with no ZwiftPower category, who needs light weight and height.

    Returns:
        The rider.

    """
    return user_model.objects.create_user(
        username="rider", email="rider@example.test", permission_overrides={"team_member": True}
    )


@pytest.fixture
def squad(rider) -> Squad:
    """Build a squad the rider captains, opted in to the squad reminder.

    Returns:
        The squad.

    """
    today = timezone.localdate()
    event = Event.objects.create(title="Ladder", start_date=today, end_date=today + timedelta(days=30), visible=True)
    squad = Squad.objects.create(event=event, name="One", notify_captain_expiring_verification=True)
    squad.captains.add(rider)
    return squad


def _add_unverified_member(user_model, squad, name: str) -> None:
    """Add a squad member with nothing verified, who is therefore one to remind."""
    member = user_model.objects.create_user(username=name, email=f"{name}@example.test")
    SquadMember.objects.create(squad=squad, user=member, status=SquadMember.Status.MEMBER)


def _page(client) -> str:
    """Open a page, reading the banners afresh rather than from the few-minute cache.

    Returns:
        The page.

    """
    cache.clear()
    return client.get(reverse("accounts:profile")).content.decode()


def _hide(client, banner: str):
    return client.post(reverse("team:hide_reminder", args=[banner]), HTTP_HX_REQUEST="true")


def _reminder(user):
    request = RequestFactory().get("/")
    request.user = user
    cache.clear()
    return expiring_verifications(request)["expiring_verifications"]


# --- Closing one for the day -----------------------------------------------------------------


@pytest.mark.django_db
def test_closing_one_reminder_leaves_the_other(client, user_model, rider, squad, verification_factory):
    verification_factory(rider, "weight_light", days_ago=25)  # 5 days left
    _add_unverified_member(user_model, squad, "ana")
    client.force_login(rider)
    page = _page(client)
    assert OWN in page
    assert SQUAD in page

    response = _hide(client, OWN_BANNER)

    assert response.status_code == 200
    assert "Reminder hidden until tomorrow" in response.content.decode()
    page = _page(client)
    assert OWN not in page
    assert SQUAD in page

    _hide(client, SQUAD_BANNER)
    assert SQUAD not in _page(client)


@pytest.mark.django_db
def test_a_second_verification_starting_to_expire_brings_it_back(client, rider, verification_factory):
    verification_factory(rider, "weight_light", days_ago=25)
    client.force_login(rider)
    _hide(client, OWN_BANNER)
    assert OWN not in _page(client)

    verification_factory(rider, "power", days_ago=358)  # 7 days left

    assert OWN in _page(client)


@pytest.mark.django_db
def test_an_expiring_one_that_has_now_expired_brings_it_back(client, rider, verification_factory):
    record = verification_factory(rider, "weight_light", days_ago=30)  # expires today
    client.force_login(rider)
    _hide(client, OWN_BANNER)
    assert OWN not in _page(client)

    RaceReadyRecord.objects.filter(pk=record.pk).update(record_date=timezone.localdate() - timedelta(days=31))

    assert "has expired" in _page(client)


@pytest.mark.django_db
def test_another_squad_mate_to_remind_brings_the_squad_one_back(client, user_model, rider, squad):
    _add_unverified_member(user_model, squad, "ana")
    client.force_login(rider)
    _hide(client, SQUAD_BANNER)
    assert SQUAD not in _page(client)

    _add_unverified_member(user_model, squad, "ben")

    assert SQUAD in _page(client)


@pytest.mark.django_db
def test_one_squad_mate_fewer_does_not_bring_it_back(client, user_model, rider, squad):
    _add_unverified_member(user_model, squad, "ana")
    _add_unverified_member(user_model, squad, "ben")
    client.force_login(rider)
    _hide(client, SQUAD_BANNER)

    SquadMember.objects.filter(user__username="ben").delete()

    assert SQUAD not in _page(client)


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("zone", "comes_back"),
    [
        ("America/Denver", datetime(2027, 1, 13, 7, 0, tzinfo=UTC)),
        ("Pacific/Auckland", datetime(2027, 1, 12, 11, 0, tzinfo=UTC)),
        ("", datetime(2027, 1, 13, 0, 0, tzinfo=UTC)),
        ("Not/AZone", datetime(2027, 1, 13, 0, 0, tzinfo=UTC)),
    ],
)
def test_it_comes_back_at_the_riders_own_midnight(rider, zone, comes_back):
    rider.timezone = zone
    request = RequestFactory().get("/")
    request.user = rider
    request.session = SessionStore()
    with patch("django.utils.timezone.now", return_value=datetime(2027, 1, 12, 10, 30, tzinfo=UTC)):
        hide_until_tomorrow(request, OWN_BANNER, ["weight_light"])
        assert is_hidden(request, OWN_BANNER, ["weight_light"])
    with patch("django.utils.timezone.now", return_value=comes_back - timedelta(minutes=1)):
        assert is_hidden(request, OWN_BANNER, ["weight_light"])
    with patch("django.utils.timezone.now", return_value=comes_back):
        assert not is_hidden(request, OWN_BANNER, ["weight_light"])


@pytest.mark.django_db
def test_hiding_needs_a_login_a_post_and_a_real_banner(client, rider):
    assert _hide(client, OWN_BANNER).status_code == 302  # to the login page
    client.force_login(rider)
    assert client.get(reverse("team:hide_reminder", args=[OWN_BANNER])).status_code == 405
    assert _hide(client, "announcement").status_code == 404
    assert _hide(client, OWN_BANNER).status_code == 200  # nothing showing, nothing to hide


@pytest.mark.django_db
def test_a_member_of_no_team_can_close_their_own_reminder(client, user, verification_factory):
    """The rider's own reminder shows to anyone signed in, so closing it asks no more."""
    verification_factory(user, "weight_light", days_ago=25)
    client.force_login(user)
    assert OWN in client.get(reverse("accounts:profile")).content.decode()

    _hide(client, OWN_BANNER)

    assert OWN not in _page(client)


@pytest.mark.django_db
def test_the_verification_page_leaves_the_riders_own_reminder_off(
    client, user_model, rider, squad, verification_factory
):
    """It is where the reminder leads; the squad one is about other people, so it stays."""
    verification_factory(rider, "weight_light", days_ago=25)
    _add_unverified_member(user_model, squad, "ana")
    client.force_login(rider)

    page = client.get(reverse("accounts:verification")).content.decode()

    assert OWN not in page
    assert SQUAD in page


# --- After it expires ------------------------------------------------------------------------


@pytest.mark.django_db
def test_a_needed_verification_that_has_expired_says_so(client, rider, verification_factory):
    verification_factory(rider, "weight_light", days_ago=32)
    client.force_login(rider)

    page = _page(client)

    assert OWN in page
    assert "has expired" in page
    assert _reminder(rider)["soonest_type"] == "Light weight"


@pytest.mark.django_db
def test_an_expired_one_leads_over_one_that_is_only_expiring(rider, verification_factory):
    verification_factory(rider, "weight_light", days_ago=32)
    verification_factory(rider, "power", days_ago=364)  # 1 day left

    reminder = _reminder(rider)

    assert reminder["expired"] is True
    assert reminder["soonest_type"] == "Light weight"
    assert reminder["count"] == 2


@pytest.mark.django_db
@pytest.mark.parametrize(("days_since", "shown"), [(1, True), (30, True), (31, False)])
def test_it_stops_saying_so_after_a_month(rider, verification_factory, days_since, shown):
    verification_factory(rider, "weight_light", days_ago=30 + days_since)

    assert (_reminder(rider) is not None) is shown


@pytest.mark.django_db
def test_a_never_held_verification_is_not_expired(rider, verification_factory):
    verification_factory(rider, "height", days_ago=400)  # height never expires; weight never held

    assert _reminder(rider) is None


@pytest.mark.django_db
def test_where_either_weight_counts_only_losing_both_is_an_expiry(user, verification_factory, zp_team_rider_factory):
    user.zwid = 4242
    user.gender = "male"
    user.save(update_fields=["zwid", "gender"])
    zp_team_rider_factory(zwid=4242, div=40)
    light = verification_factory(user, "weight_light", days_ago=5)  # 25 days left
    verification_factory(user, "weight_full", days_ago=125)  # expired 5 days ago
    assert _reminder(user) is None

    light.record_date = timezone.localdate() - timedelta(days=33)
    light.save()

    reminder = _reminder(user)
    assert reminder["soonest_type"] == "Weight"
    assert reminder["count"] == 1


@pytest.mark.django_db
def test_a_renewal_awaiting_review_answers_an_expired_one_only_if_it_would_cover_today(rider, verification_factory):
    verification_factory(rider, "weight_light", days_ago=40)
    stale = verification_factory(
        rider, "weight_light", days_ago=33, status=RaceReadyRecord.Status.PENDING
    )  # newer than the expired one, and expired itself
    assert _reminder(rider)["expired"] is True

    stale.record_date = timezone.localdate()
    stale.save()

    assert _reminder(rider) is None


@pytest.mark.django_db
@pytest.mark.parametrize(("days_ago", "words"), [(30, "expires today"), (29, "expires in 1 day"), (25, "in 5 days")])
def test_the_line_counts_the_days_in_words(client, rider, verification_factory, days_ago, words):
    verification_factory(rider, "weight_light", days_ago=days_ago)
    client.force_login(rider)

    page = _page(client)

    assert words in page
    assert "expires in 1 days" not in page
