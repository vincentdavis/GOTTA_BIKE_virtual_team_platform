"""Adding a Directeur Sportif (DS) to a race: who can be one, finding them, and seeing them.

Only current team members can be one: a DS is given the squad's Discord role, and with it the
squad's private channels. The picker used to offer every account with Discord linked, so a guest
could be handed that role.

The results page also used to say "No DS assigned" for a race that had one, because its first
load built the race cards itself and left the DS out. The search skips people already added, so
a captain could neither see nor find the person.

And a DS is meant to have the squad's role until their race is over: the Discord access checks
must not call it a mistake, and the race card says when somebody is without it.
"""

from datetime import date, timedelta
from unittest.mock import patch

import pytest
from constance.test import override_config
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import GuildMember
from apps.events import ds_service, squad_access, squad_roles
from apps.events.models import AvailabilityGrid, AvailabilitySlotSelection, Event, SlotDS, Squad, SquadMember
from apps.events.tasks import remove_expired_ds_roles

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


# ---- The squad role a DS holds ----

MEMBER = {"permission_overrides": {"team_member": True}}
SQUAD_ROLE = {"999": "Squad A"}
ADD_ROLE = "apps.events.ds_service.add_discord_role"
REMOVE_ROLE = "apps.events.ds_service.remove_discord_role"


def _later_race(race, days=4):
    return AvailabilitySlotSelection.objects.create(
        grid=race.grid, name="Race 2", slot_date=race.slot_date + timedelta(days=days), slot_time="19:00"
    )


def _finish(race, days_ago=2):
    race.slot_date = date.today() - timedelta(days=days_ago)
    race.save(update_fields=["slot_date"])


def _squad_role_row(squad):
    squad_access.annotate([squad], {squad.pk: []}, role_names={}, public_channel_ids=None)
    return next(row for row in squad.access.rows if row.label == "Squad role, not on squad")


def test_a_current_ds_is_not_flagged_for_holding_the_squad_role(user_model, race):
    squad = race.grid.squad
    helper = _person(user_model, "Robin", 1, discord_roles=SQUAD_ROLE, **MEMBER)
    assert _squad_role_row(squad).summary == "1"

    SlotDS.objects.create(selection=race, user=helper, role_was_assigned=True)
    assert _squad_role_row(squad).ok is True

    # The race is over: nobody has to act until the sweep has had its turn.
    _finish(race)
    assert _squad_role_row(squad).ok is True
    SlotDS.objects.update(role_removed_at=timezone.now())
    assert _squad_role_row(squad).summary == "1"


def test_a_race_is_current_until_it_is_over(user_model, race):
    SlotDS.objects.create(selection=race, user=_person(user_model, "Robin", 1))

    for hours_ago, current in ((1, True), (4, False)):
        start = timezone.now() - timedelta(hours=hours_ago)
        race.slot_date, race.slot_time = start.date(), start.strftime("%H:%M")
        race.save(update_fields=["slot_date", "slot_time"])
        assert bool(squad_roles.current_ds(["999"])) is current


def test_the_channel_access_list_labels_a_ds(client, superuser, user_model, race):
    client.force_login(superuser)
    squad = race.grid.squad
    squad.discord_channel_id = 2001
    squad.save(update_fields=["discord_channel_id"])
    for number, name in ((1, "Robin"), (2, "Casey")):
        person = _person(user_model, name, number)
        GuildMember.objects.create(
            discord_id=person.discord_id, username=name, display_name=name, roles=["999"], user=person
        )
    SlotDS.objects.create(selection=race, user=user_model.objects.get(first_name="Robin"))
    channel = {
        "name": "squad-a",
        "permission_overwrites": [
            {"id": "1", "type": 0, "allow": "0", "deny": "1024"},
            {"id": "999", "type": 0, "allow": "1024", "deny": "0"},
        ],
    }
    guild_roles = [{"id": "1", "name": "@everyone", "permissions": "0"}, {"id": "999", "name": "A", "permissions": "0"}]

    with (
        override_config(GUILD_ID=1),
        patch("apps.accounts.discord_service.get_channel", return_value=channel),
        patch("apps.accounts.discord_service.get_guild_roles", return_value=guild_roles),
    ):
        body = client.get(reverse("events:squad_channel_access", args=[squad.event_id, squad.pk])).content.decode()

    robin = body.split("<span>Robin</span>", 1)[1].split("</li>", 1)[0]
    casey = body.split("<span>Casey</span>", 1)[1].split("</li>", 1)[0]
    assert "DS for a race to come" in robin
    assert "DS for a race to come" not in casey


@pytest.mark.parametrize(
    ("roles", "over", "warned"), [({}, False, True), (SQUAD_ROLE, False, False), ({}, True, False)]
)
def test_the_race_card_warns_when_a_ds_lacks_the_role(client, event_admin, user_model, race, roles, over, warned):
    client.force_login(event_admin)
    helper = _person(user_model, "Robin", 1, discord_roles=roles, **MEMBER)
    SlotDS.objects.create(selection=race, user=helper)
    if over:
        _finish(race)
    grid = race.grid

    page = client.get(reverse("events:availability_results", args=[grid.squad.event_id, grid.squad_id, grid.pk]))

    assert (_url("slot_ds_give_role", race, helper.pk) in page.content.decode()) is warned


def test_adding_a_ds_says_when_discord_refuses_the_role(client, event_admin, user_model, race):
    client.force_login(event_admin)
    helper = _person(user_model, "Robin", 1, **MEMBER)

    with patch(ADD_ROLE, return_value=False):
        body = _body(client.post(_url("slot_ds_add", race, helper.pk)))

    assert "Discord didn't accept the role for Robin Example" in body
    assert _url("slot_ds_give_role", race, helper.pk) in body
    assert SlotDS.objects.get().role_was_assigned is False


def test_adding_a_ds_says_when_the_squad_has_no_role(client, event_admin, user_model, race):
    client.force_login(event_admin)
    Squad.objects.update(team_discord_role=0)
    helper = _person(user_model, "Robin", 1, **MEMBER)

    with patch(ADD_ROLE) as add_role:
        body = _body(client.post(_url("slot_ds_add", race, helper.pk)))

    assert "This squad has no Discord role to give" in body
    assert "Give role</button>" not in body
    assert add_role.call_count == 0


def test_give_role_gives_it_and_the_sweep_takes_it_back(client, event_admin, user_model, race):
    client.force_login(event_admin)
    helper = _person(user_model, "Robin", 1, **MEMBER)
    # Swept once, then the race was moved to a later day.
    SlotDS.objects.create(selection=race, user=helper, role_was_assigned=True, role_removed_at=timezone.now())

    with patch(ADD_ROLE, return_value=True) as add_role:
        body = _body(client.post(_url("slot_ds_give_role", race, helper.pk)))

    add_role.assert_called_once_with(helper.discord_id, "999")
    assert "has the squad's Discord role now" in body
    assert "Give role</button>" not in body

    _finish(race)
    with patch(REMOVE_ROLE, return_value=True) as remove_role:
        assert remove_expired_ds_roles.call()["removed"] == 1
    remove_role.assert_called_once_with(helper.discord_id, "999")


def test_give_role_says_when_discord_refuses(client, event_admin, user_model, race):
    client.force_login(event_admin)
    helper = _person(user_model, "Robin", 1, **MEMBER)
    SlotDS.objects.create(selection=race, user=helper)

    with patch(ADD_ROLE, return_value=False):
        body = _body(client.post(_url("slot_ds_give_role", race, helper.pk)))

    assert "Discord didn't accept the role for Robin Example" in body
    assert "Give role</button>" in body


@pytest.mark.parametrize(("member", "over", "said"), [(False, False, "current team member"), (True, True, "is over")])
def test_give_role_is_refused(client, event_admin, user_model, race, member, over, said):
    client.force_login(event_admin)
    helper = _person(user_model, "Robin", 1, permission_overrides={"team_member": member})
    SlotDS.objects.create(selection=race, user=helper)
    if over:
        _finish(race)

    with patch(ADD_ROLE, return_value=True) as add_role:
        body = _body(client.post(_url("slot_ds_give_role", race, helper.pk)))

    assert said in body
    assert add_role.call_count == 0


def test_give_role_needs_a_ds_and_somebody_who_manages_the_squad(client, event_admin, team_member, user_model, race):
    helper = _person(user_model, "Robin", 1, **MEMBER)
    url = _url("slot_ds_give_role", race, helper.pk)
    with patch(ADD_ROLE, return_value=True) as add_role:
        client.force_login(event_admin)
        assert client.post(url).status_code == 404
        SlotDS.objects.create(selection=race, user=helper)
        client.force_login(team_member)
        assert client.post(url).status_code == 403
    assert add_role.call_count == 0


def test_ds_of_two_races_keeps_the_role_until_the_second_is_over(client, event_admin, user_model, race):
    client.force_login(event_admin)
    helper = _person(user_model, "Robin", 1, **MEMBER)
    second = _later_race(race)
    with patch(ADD_ROLE, return_value=True):
        client.post(_url("slot_ds_add", race, helper.pk))
        client.post(_url("slot_ds_add", second, helper.pk))

    with patch(REMOVE_ROLE, return_value=True) as remove_role:
        _finish(race)
        remove_expired_ds_roles.call()
        assert remove_role.call_count == 0
        _finish(second, days_ago=1)
        remove_expired_ds_roles.call()
        assert remove_role.call_count == 1


def test_a_rider_who_leaves_the_squad_while_ds_keeps_the_role_until_the_race_is_over(user_model, race, event_admin):
    from apps.events.views import _unassign_role_unless_earned

    squad = race.grid.squad
    rider = _person(user_model, "Robin", 1, discord_roles=SQUAD_ROLE, **MEMBER)
    membership = SquadMember.objects.create(squad=squad, user=rider, status=SquadMember.Status.MEMBER)
    SlotDS.objects.create(selection=race, user=rider)  # held the role already, so not ours yet
    membership.delete()

    with (
        patch("apps.events.views.remove_discord_role", return_value=True) as from_leaving,
        patch(REMOVE_ROLE, return_value=True) as from_sweep,
    ):
        _unassign_role_unless_earned(rider, squad.team_discord_role, "squad", admin_user_id=event_admin.pk)
        assert from_leaving.call_count == 0
        _finish(race)
        remove_expired_ds_roles.call()
        assert from_sweep.call_count == 1


def test_the_sweep_leaves_a_role_another_squad_gives_them(user_model, race):
    squad = race.grid.squad
    rider = _person(user_model, "Robin", 1, discord_roles=SQUAD_ROLE, **MEMBER)
    SlotDS.objects.create(selection=race, user=rider, role_was_assigned=True)
    other = Squad.objects.create(event=squad.event, name="Squad B", team_discord_role=squad.team_discord_role)
    SquadMember.objects.create(squad=other, user=rider, status=SquadMember.Status.MEMBER)
    _finish(race)

    with patch(REMOVE_ROLE, return_value=True) as remove_role:
        remove_expired_ds_roles.call()

    assert remove_role.call_count == 0
