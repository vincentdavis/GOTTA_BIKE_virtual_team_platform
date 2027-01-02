"""Adding a Directeur Sportif (DS) to a race: who can be one, finding them, and seeing them.

Only current team members can be one: a DS is given the squad's Discord role, and with it the
squad's private channels. The picker used to offer every account with Discord linked, so a guest
could be handed that role.

The results page also used to say "No DS assigned" for a race that had one, because its first
load built the race cards itself and left the DS out. The search skips people already added, so
a captain could neither see nor find the person.
"""

from datetime import date, timedelta
from unittest.mock import patch

import pytest
from constance.test import override_config
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import GuildMember
from apps.events import ds_service
from apps.events.models import AvailabilityGrid, AvailabilitySlotSelection, Event, SlotDS, Squad

pytestmark = pytest.mark.django_db

MEMBER_ROLE = 555


def _person(user_model, name, number, **extra):
    """Create an account with Discord linked and no permissions unless given.

    Returns:
        The user.

    """
    return user_model.objects.create(
        username=f"person_{number}",
        first_name=name,
        last_name="Example",
        discord_id=f"80000{number}",
        discord_username=f"{name.lower()}{number}",
        **extra,
    )


@pytest.fixture
def race(db):
    """Build a scheduled race on a squad that has a Discord role.

    Returns:
        The slot selection.

    """
    today = date.today()
    event = Event.objects.create(title="E", start_date=today, end_date=today + timedelta(days=7), visible=True)
    squad = Squad.objects.create(event=event, name="Squad A", gender="COED", team_discord_role=999)
    grid = AvailabilityGrid.objects.create(
        squad=squad,
        start_date=today,
        end_date=today + timedelta(days=6),
        start_time="18:00",
        end_time="20:00",
        slot_duration=30,
        grid_timezone="UTC",
        status=AvailabilityGrid.Status.PUBLISHED,
    )
    return AvailabilitySlotSelection.objects.create(
        grid=grid, name="Race 1", slot_date=today + timedelta(days=2), slot_time="19:00"
    )


def _url(name, race, *extra):
    grid = race.grid
    return reverse(f"events:{name}", args=[grid.squad.event_id, grid.squad_id, grid.pk, race.pk, *extra])


def _body(response) -> str:
    return b"".join(response.streaming_content).decode()


def _search(client, race, query) -> str:
    response = client.get(_url("slot_ds_search", race), {"q": query})
    assert response.status_code == 200
    return _body(response)


@override_config(PERM_TEAM_MEMBER_ROLES=f'["{MEMBER_ROLE}"]')
def test_search_offers_team_members_only(client, event_admin, user_model, race):
    client.force_login(event_admin)
    _person(user_model, "Robin", 1, discord_roles={str(MEMBER_ROLE): "Member"})
    _person(user_model, "Robyn", 2, permission_overrides={"team_member": True})
    _person(user_model, "Robert", 3)  # a guest
    _person(user_model, "Roberta", 4, discord_roles={"777": "Guest"})
    _person(
        user_model, "Robbie", 5, discord_roles={str(MEMBER_ROLE): "Member"}, permission_overrides={"team_member": False}
    )

    body = _search(client, race, "rob")

    assert "Robin Example" in body
    assert "Robyn Example" in body
    for name in ("Robert Example", "Roberta Example", "Robbie Example"):
        assert name not in body


def test_search_leaves_out_people_who_left_or_cannot_sign_in(client, event_admin, user_model, race):
    client.force_login(event_admin)
    member = {"permission_overrides": {"team_member": True}}
    left = _person(user_model, "Casey", 1, **member)
    GuildMember.objects.create(discord_id=left.discord_id, username="casey", date_left=timezone.now())
    _person(user_model, "Cassidy", 2, is_active=False, **member)
    here = _person(user_model, "Cass", 3, **member)
    GuildMember.objects.create(discord_id=here.discord_id, username="cass")
    user_model.objects.create(username="local", first_name="Casimir", last_name="Example", **member)  # no Discord

    body = _search(client, race, "cas")

    assert "Cass Example" in body
    for name in ("Casey", "Cassidy", "Casimir"):
        assert name not in body


def test_people_who_cannot_be_ds_do_not_use_up_the_eight_places(client, event_admin, user_model, race):
    client.force_login(event_admin)
    for number in range(10):
        _person(user_model, "Alex", number)
    _person(user_model, "Alexis", 99, permission_overrides={"team_member": True})

    assert "Alexis Example" in _search(client, race, "alex")


def test_search_stops_at_eight_and_skips_people_already_ds(client, event_admin, user_model, race):
    client.force_login(event_admin)
    people = [
        _person(user_model, "Alex", number, permission_overrides={"team_member": True}) for number in range(10, 20)
    ]
    SlotDS.objects.create(selection=race, user=people[0])

    body = _search(client, race, "alex")

    assert body.count("+ Alex Example") == ds_service.SEARCH_LIMIT
    assert _url("slot_ds_add", race, people[0].pk) not in body
    assert "More people match" in body


def test_search_finds_a_full_name(client, event_admin, user_model, race):
    client.force_login(event_admin)
    member = {"permission_overrides": {"team_member": True}}
    for number in range(10):
        _person(user_model, "Alex", number, **member)
    wanted = _person(user_model, "Alex", 99, **member)
    wanted.last_name = "Sample"
    wanted.save(update_fields=["last_name"])

    for query in ("alex sample", "Sample Alex", "alex99 sam"):
        body = _search(client, race, query)
        assert "+ Alex Sample" in body
        assert "Alex Example" not in body
        assert "More people match" not in body


def test_results_page_shows_the_ds_and_status_on_first_load(client, event_admin, user_model, race):
    client.force_login(event_admin)
    SlotDS.objects.create(selection=race, user=_person(user_model, "Robin", 1))
    race.status = AvailabilitySlotSelection.Status.CONFIRMED
    race.save(update_fields=["status"])
    grid = race.grid

    response = client.get(reverse("events:availability_results", args=[grid.squad.event_id, grid.squad_id, grid.pk]))
    card = response.content.decode().split(f'id="slot-selection-{race.pk}"', 1)[1].split("ds-results-", 1)[0]

    assert "Robin Example" in card
    assert "No DS assigned" not in card
    assert race.get_status_display() in card


def test_search_says_when_no_team_member_matches(client, event_admin, user_model, race):
    client.force_login(event_admin)
    _person(user_model, "Robert", 3)

    assert "No other team members match" in _search(client, race, "robert")


def test_adding_somebody_who_is_not_a_member_is_refused(client, event_admin, user_model, race):
    client.force_login(event_admin)
    guest = _person(user_model, "Robert", 3)

    with patch("apps.events.ds_service.add_discord_role", return_value=True) as add_role:
        response = client.post(_url("slot_ds_add", race, guest.pk))

    body = _body(response)
    assert response.status_code == 200
    assert f"ds-results-{race.pk}" in body
    assert "Robert Example isn't a current team member" in body
    assert not SlotDS.objects.exists()
    assert add_role.call_count == 0


def test_adding_somebody_who_left_discord_is_refused(client, event_admin, user_model, race):
    client.force_login(event_admin)
    left = _person(user_model, "Casey", 1, permission_overrides={"team_member": True})
    GuildMember.objects.create(discord_id=left.discord_id, username="casey", date_left=timezone.now())

    with patch("apps.events.ds_service.add_discord_role", return_value=True) as add_role:
        client.post(_url("slot_ds_add", race, left.pk))

    assert not SlotDS.objects.exists()
    assert add_role.call_count == 0


def test_a_ds_who_is_no_longer_a_member_can_still_be_removed(client, event_admin, user_model, race):
    client.force_login(event_admin)
    guest = _person(user_model, "Robert", 3, discord_roles={"999": "Squad A"})
    SlotDS.objects.create(selection=race, user=guest, role_was_assigned=True)

    with patch("apps.events.ds_service.remove_discord_role", return_value=True) as remove_role:
        response = client.post(_url("slot_ds_remove", race, guest.pk))

    assert response.status_code == 200
    assert not SlotDS.objects.exists()
    assert remove_role.call_count == 1
