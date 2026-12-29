"""The Discord access check on each Manage Squads card, and its Grant missing roles button."""

from __future__ import annotations

from datetime import date, timedelta
from itertools import count
from unittest.mock import patch

import pytest
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import GuildMember
from apps.events import squad_access
from apps.events.models import Event, Squad, SquadMember

SQUAD_ROLE, REGION_ROLE, CAPTAIN_ROLE, CHANNEL = "1001", "1002", "1003", "2001"
_discord_ids = count(900_000_001)


@pytest.fixture
def event(db) -> Event:
    today = date.today()
    return Event.objects.create(title="ZRL", start_date=today, end_date=today + timedelta(days=7), visible=True)


def _squad(event: Event, name: str = "Alpha", **extra) -> Squad:
    fields = {
        "team_discord_role": int(SQUAD_ROLE),
        "region_role": int(REGION_ROLE),
        "discord_captain_role": int(CAPTAIN_ROLE),
        "discord_channel_id": int(CHANNEL),
    }
    fields.update(extra)
    return Squad.objects.create(event=event, name=name, **fields)


def _rider(user_model, name: str, *roles: str):
    return user_model.objects.create_user(
        username=name,
        first_name=name.title(),
        last_name="Rider",
        discord_id=str(next(_discord_ids)),
        discord_roles={role: role for role in roles},
    )


def _join(squad: Squad, *users) -> None:
    for user in users:
        SquadMember.objects.create(squad=squad, user=user, status=SquadMember.Status.MEMBER)


def _leave_server(user) -> None:
    GuildMember.objects.create(discord_id=user.discord_id, username=user.username, date_left=timezone.now())


def _check(event: Event, public_channel_ids=frozenset(), departed=frozenset()):
    """Run the check on every squad of the event, the way the page does.

    Returns:
        Squad name -> its SquadAccess (or None).

    """
    squads = list(event.squads.prefetch_related("captains", "vice_captains"))
    members = {
        squad.pk: [
            {"user": sm.user, "departed": sm.user.pk in departed}
            for sm in squad.squad_members.select_related("user").filter(status=SquadMember.Status.MEMBER)
        ]
        for squad in squads
    }
    squad_access.annotate(
        squads,
        members,
        role_names={},
        public_channel_ids=None if public_channel_ids is None else set(public_channel_ids),
    )
    return {squad.name: squad.access for squad in squads}


def _rows(access) -> dict:
    return {row.label: row for row in access.rows}


@pytest.mark.django_db
def test_a_squad_where_everyone_has_their_roles_is_all_correct(event, user_model) -> None:
    squad = _squad(event)
    ana = _rider(user_model, "ana", SQUAD_ROLE, REGION_ROLE)
    cap = _rider(user_model, "cap", SQUAD_ROLE, REGION_ROLE, CAPTAIN_ROLE)
    _join(squad, ana, cap)
    squad.captains.add(cap)

    access = _check(event)["Alpha"]

    assert access.issues == 0
    assert access.grants == []
    rows = _rows(access)
    assert rows["Squad role"].summary == "2 of 2"
    assert rows["Region role"].ok is True
    assert rows["Captain role"].summary == "1 of 1"
    assert rows["Squad role, not on squad"].summary == "none"
    assert rows["Channel"].summary == "private"


@pytest.mark.django_db
def test_missing_roles_are_named_and_become_grants(event, user_model) -> None:
    squad = _squad(event)
    ana = _rider(user_model, "ana", REGION_ROLE)
    ben = _rider(user_model, "ben", SQUAD_ROLE, REGION_ROLE)
    _join(squad, ana, ben)
    squad.vice_captains.add(ben)

    access = _check(event)["Alpha"]

    rows = _rows(access)
    assert rows["Squad role"].ok is False
    assert rows["Squad role"].summary == "1 of 2"
    assert rows["Squad role"].names == "missing: Ana Rider"
    assert rows["Captain role"].names == "missing: Ben Rider"
    assert access.issues == 2
    assert {(g.user.username, g.role_id) for g in access.grants} == {("ana", SQUAD_ROLE), ("ben", CAPTAIN_ROLE)}


@pytest.mark.django_db
def test_someone_holding_the_squad_role_off_the_squad_is_flagged(event, user_model) -> None:
    squad = _squad(event)
    _join(squad, _rider(user_model, "ana", SQUAD_ROLE, REGION_ROLE))
    _rider(user_model, "cleo", SQUAD_ROLE)

    access = _check(event)["Alpha"]

    row = _rows(access)["Squad role, not on squad"]
    assert (row.ok, row.summary, row.names) == (False, "1", "Cleo Rider")
    assert access.issues == 1
    assert access.grants == []  # nothing is ever taken away


@pytest.mark.django_db
def test_a_role_two_squads_share_is_fine_on_either_roster(event, user_model) -> None:
    alpha = _squad(event, "Alpha")
    bravo = _squad(event, "Bravo", discord_channel_id=0)
    _join(alpha, _rider(user_model, "ana", SQUAD_ROLE, REGION_ROLE))
    _join(bravo, _rider(user_model, "bea", SQUAD_ROLE, REGION_ROLE))

    checks = _check(event)

    assert checks["Alpha"].issues == 0
    assert checks["Bravo"].issues == 0


@pytest.mark.django_db
def test_the_captain_role_on_someone_who_leads_nothing_is_flagged(event, user_model) -> None:
    squad = _squad(event)
    _join(squad, _rider(user_model, "ana", SQUAD_ROLE, REGION_ROLE))
    _rider(user_model, "dan", CAPTAIN_ROLE)

    row = _rows(_check(event)["Alpha"])["Captain role, not a leader"]

    assert (row.ok, row.names) == (False, "Dan Rider")


@pytest.mark.django_db
def test_another_squads_captain_is_flagged_on_a_captain_role_only_this_squad_uses(event, user_model) -> None:
    """Holding it lets them manage this squad, so captaining elsewhere is no excuse."""
    _squad(event, "Alpha")
    bravo = _squad(event, "Bravo", discord_captain_role=1099)
    bea = _rider(user_model, "bea", CAPTAIN_ROLE, "1099")
    bravo.captains.add(bea)

    checks = _check(event)

    assert _rows(checks["Alpha"])["Captain role, not a leader"].names == "Bea Rider"
    assert "Captain role, not a leader" not in _rows(checks["Bravo"])


@pytest.mark.django_db
def test_who_else_holds_a_shared_captain_role_is_not_the_cards_problem(event, user_model) -> None:
    _squad(event, "Alpha")
    _squad(event, "Bravo")
    _rider(user_model, "dan", CAPTAIN_ROLE)

    checks = _check(event)

    for name in ("Alpha", "Bravo"):
        assert "Captain role, not a leader" not in _rows(checks[name])
        assert checks[name].issues == 0


@pytest.mark.django_db
def test_a_captain_role_riders_get_too_is_one_problem_not_a_list_of_riders(event, user_model) -> None:
    squad = _squad(event, discord_captain_role=int(REGION_ROLE))
    _join(squad, *(_rider(user_model, name, SQUAD_ROLE, REGION_ROLE) for name in ("ana", "ben", "cat")))

    access = _check(event)["Alpha"]

    rows = _rows(access)
    assert rows["Captain role clash"].ok is False
    assert "Captain role, not a leader" not in rows
    assert access.issues == 1


@pytest.mark.django_db
def test_a_squads_own_captain_role_that_is_a_coordinator_role_is_one_problem(event, user_model) -> None:
    event.coordinator_role_ids = [CAPTAIN_ROLE]
    event.save()
    _squad(event)
    for name in ("ana", "ben"):
        _rider(user_model, name, CAPTAIN_ROLE)

    access = _check(event)["Alpha"]

    row = _rows(access)["Captain role clash"]
    assert (row.summary, row.names) == ("also a coordinator role", "anyone with it can manage every squad")
    assert access.issues == 1


@pytest.mark.django_db
def test_a_rider_who_left_discord_is_counted_apart_and_not_granted(event, user_model) -> None:
    squad = _squad(event)
    ana = _rider(user_model, "ana", SQUAD_ROLE, REGION_ROLE)
    gone = _rider(user_model, "gus")
    _join(squad, ana, gone)

    access = _check(event, departed={gone.pk})["Alpha"]

    rows = _rows(access)
    assert rows["Squad role"].summary == "1 of 1"
    assert rows["Left the Discord server"].names == "Gus Rider"
    assert access.issues == 1
    assert access.grants == []


@pytest.mark.django_db
def test_a_public_channel_is_an_issue_and_an_unknown_one_is_not(event, user_model) -> None:
    _squad(event)

    public = _rows(_check(event, public_channel_ids={CHANNEL})["Alpha"])["Channel"]
    unknown = _check(event, public_channel_ids=None)["Alpha"]

    assert (public.ok, public.summary) == (False, "whole server can see it")
    assert _rows(unknown)["Channel"].ok is None
    assert unknown.issues == 0


@pytest.mark.django_db
def test_a_squad_with_no_roles_or_channel_shows_no_box(event) -> None:
    _squad(event, team_discord_role=0, region_role=0, discord_captain_role=0, discord_channel_id=0)

    assert _check(event)["Alpha"] is None


@pytest.mark.django_db
def test_the_card_shows_the_box_and_the_grant_button(client, event, event_admin, user_model) -> None:
    squad = _squad(event, discord_channel_id=0)
    _join(squad, _rider(user_model, "ana", REGION_ROLE))
    client.force_login(event_admin)

    body = client.get(reverse("events:squad_manage", args=[event.pk])).content.decode()

    assert "Discord access" in body
    assert "1 to fix" in body
    assert "missing: Ana Rider" in body
    assert reverse("events:squad_grant_roles", args=[event.pk, squad.pk]) in body
    assert "Grant missing roles (1)" in body


@pytest.mark.django_db
def test_no_grant_button_when_everyone_has_their_roles(client, event, event_admin, user_model) -> None:
    squad = _squad(event, discord_channel_id=0)
    _join(squad, _rider(user_model, "ana", SQUAD_ROLE, REGION_ROLE))
    client.force_login(event_admin)

    body = client.get(reverse("events:squad_manage", args=[event.pk])).content.decode()

    assert "All correct" in body
    assert reverse("events:squad_grant_roles", args=[event.pk, squad.pk]) not in body


@pytest.mark.django_db
def test_grant_missing_gives_only_the_missing_roles(client, event, event_admin, user_model) -> None:
    squad = _squad(event)
    ana = _rider(user_model, "ana", REGION_ROLE)
    ben = _rider(user_model, "ben", SQUAD_ROLE, REGION_ROLE)
    gone = _rider(user_model, "gus")
    _join(squad, ana, ben, gone)
    squad.captains.add(ben)
    _leave_server(gone)
    _rider(user_model, "cleo", SQUAD_ROLE)  # an extra holder is left alone
    client.force_login(event_admin)

    with patch("apps.events.views.add_discord_role", return_value=True) as add:
        response = client.post(reverse("events:squad_grant_roles", args=[event.pk, squad.pk]), follow=True)

    assert {call.args for call in add.call_args_list} == {
        (ana.discord_id, SQUAD_ROLE),
        (ben.discord_id, CAPTAIN_ROLE),
    }
    ana.refresh_from_db()
    assert SQUAD_ROLE in ana.discord_roles
    assert response.redirect_chain[-1][0].endswith(f"#squad-{squad.pk}")
    assert "Gave 2 Discord roles on Alpha." in response.content.decode()


@pytest.mark.django_db
def test_grant_missing_says_when_discord_refuses(client, event, event_admin, user_model) -> None:
    squad = _squad(event)
    _join(squad, _rider(user_model, "ana", REGION_ROLE))
    client.force_login(event_admin)

    with patch("apps.events.views.add_discord_role", return_value=False):
        response = client.post(reverse("events:squad_grant_roles", args=[event.pk, squad.pk]), follow=True)

    assert "1 could not be given" in response.content.decode()


@pytest.mark.django_db
def test_only_someone_who_manages_the_squad_can_grant(client, event, team_member, user_model) -> None:
    squad = _squad(event)
    _join(squad, _rider(user_model, "ana", REGION_ROLE))
    client.force_login(team_member)

    with patch("apps.events.views.add_discord_role", return_value=True) as add:
        client.post(reverse("events:squad_grant_roles", args=[event.pk, squad.pk]))

    add.assert_not_called()


@pytest.mark.django_db
def test_a_captain_can_grant_on_their_own_squad(client, event, team_member, user_model) -> None:
    squad = _squad(event)
    _join(squad, _rider(user_model, "ana", REGION_ROLE))
    squad.captains.add(team_member)
    client.force_login(team_member)

    with patch("apps.events.views.add_discord_role", return_value=True) as add:
        client.post(reverse("events:squad_grant_roles", args=[event.pk, squad.pk]))

    # Ana's squad role, plus the captain role for the captain themself (no discord id: skipped).
    assert (squad.squad_members.get().user.discord_id, SQUAD_ROLE) in {call.args for call in add.call_args_list}
