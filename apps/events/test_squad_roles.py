"""Shared squad roles: one captain role for every squad, or one event set up on another's roles."""

from __future__ import annotations

from datetime import date, timedelta
from itertools import count
from unittest.mock import patch

import pytest
from django.urls import reverse

from apps.events import squad_access, squad_roles
from apps.events.models import Event, EventSignup, Squad, SquadMember
from apps.events.series_views import _leads_squad
from apps.events.views import _can_manage_squad_availability, _can_view_squad_manage

SQUAD_ROLE, CAPTAIN_ROLE, REGION_ROLE = 4001, 4002, 4003
_discord_ids = count(800_000_001)


def _event(title: str = "ZRL", *, ended: bool = False) -> Event:
    today = date.today()
    start = today - timedelta(days=30) if ended else today
    end = today - timedelta(days=1) if ended else today + timedelta(days=30)
    return Event.objects.create(title=title, start_date=start, end_date=end, visible=True)


def _user(user_model, name: str, *roles: int):
    return user_model.objects.create_user(
        username=name,
        first_name=name.title(),
        last_name="Rider",
        discord_id=str(next(_discord_ids)),
        discord_roles={str(role): str(role) for role in roles},
        permission_overrides={"team_member": True},
    )


def _ride(squad: Squad, *users) -> None:
    for user in users:
        EventSignup.objects.get_or_create(event=squad.event, user=user)
        SquadMember.objects.create(squad=squad, user=user, status=SquadMember.Status.MEMBER)


# --- who earns a role -------------------------------------------------------------


@pytest.mark.django_db
def test_a_shared_captain_role_is_earned_by_every_squads_captains(user_model) -> None:
    event = _event()
    alpha = Squad.objects.create(event=event, name="Alpha", discord_captain_role=CAPTAIN_ROLE)
    bravo = Squad.objects.create(event=event, name="Bravo", discord_captain_role=CAPTAIN_ROLE)
    ann, bob, cal = (_user(user_model, n) for n in ("ann", "bob", "cal"))
    alpha.captains.add(ann)
    bravo.vice_captains.add(bob)
    _ride(alpha, cal)  # riding is not captaining

    assert squad_roles.earners([CAPTAIN_ROLE], "captain")[str(CAPTAIN_ROLE)] == {ann.pk, bob.pk}


@pytest.mark.django_db
def test_an_ended_event_no_longer_earns_anyone_a_role(user_model) -> None:
    old = Squad.objects.create(event=_event("Last season", ended=True), name="Alpha", team_discord_role=SQUAD_ROLE)
    _ride(old, _user(user_model, "ann"))

    assert squad_roles.earners([SQUAD_ROLE], "squad") == {}


# --- managing a squad by holding its captain role ----------------------------------


@pytest.mark.django_db
def test_a_squads_own_captain_role_still_lets_its_holder_manage_it(user_model) -> None:
    event = _event()
    alpha = Squad.objects.create(event=event, name="Alpha", discord_captain_role=CAPTAIN_ROLE)
    holder = _user(user_model, "holder", CAPTAIN_ROLE)

    assert _can_manage_squad_availability(holder, alpha) is True
    assert _can_view_squad_manage(holder, event) is True


@pytest.mark.django_db
def test_a_shared_captain_role_manages_only_the_squads_you_captain(user_model) -> None:
    event = _event()
    alpha = Squad.objects.create(event=event, name="Alpha", discord_captain_role=CAPTAIN_ROLE)
    bravo = Squad.objects.create(event=event, name="Bravo", discord_captain_role=CAPTAIN_ROLE)
    ann = _user(user_model, "ann", CAPTAIN_ROLE)
    alpha.captains.add(ann)

    assert _can_manage_squad_availability(ann, alpha) is True
    assert _can_manage_squad_availability(ann, bravo) is False
    assert _leads_squad(ann, Squad.objects.prefetch_related("captains", "vice_captains").get(pk=bravo.pk)) is False


@pytest.mark.django_db
def test_holding_a_shared_captain_role_alone_opens_nothing(user_model) -> None:
    event = _event()
    Squad.objects.create(event=event, name="Alpha", discord_captain_role=CAPTAIN_ROLE)
    Squad.objects.create(event=event, name="Bravo", discord_captain_role=CAPTAIN_ROLE)
    holder = _user(user_model, "holder", CAPTAIN_ROLE)

    assert _can_view_squad_manage(holder, event) is False


# --- taking roles away --------------------------------------------------------------


@pytest.mark.django_db
def test_stepping_down_as_one_squads_captain_keeps_a_shared_role(client, event_admin, user_model) -> None:
    event = _event()
    alpha = Squad.objects.create(event=event, name="Alpha", discord_captain_role=CAPTAIN_ROLE)
    bravo = Squad.objects.create(event=event, name="Bravo", discord_captain_role=CAPTAIN_ROLE)
    ann = _user(user_model, "ann", CAPTAIN_ROLE)
    alpha.captains.add(ann)
    bravo.captains.add(ann)
    client.force_login(event_admin)

    with patch("apps.events.views.remove_discord_role", return_value=True) as remove:
        client.post(reverse("events:squad_set_captain", args=[event.pk, alpha.pk]), {"user_id": ann.pk, "role": "none"})

    remove.assert_not_called()
    assert not alpha.captains.filter(pk=ann.pk).exists()


@pytest.mark.django_db
def test_stepping_down_as_the_last_captaincy_removes_the_role(client, event_admin, user_model) -> None:
    event = _event()
    alpha = Squad.objects.create(event=event, name="Alpha", discord_captain_role=CAPTAIN_ROLE)
    Squad.objects.create(event=event, name="Bravo", discord_captain_role=CAPTAIN_ROLE)
    ann = _user(user_model, "ann", CAPTAIN_ROLE)
    alpha.captains.add(ann)
    client.force_login(event_admin)

    with patch("apps.events.views.remove_discord_role", return_value=True) as remove:
        client.post(reverse("events:squad_set_captain", args=[event.pk, alpha.pk]), {"user_id": ann.pk, "role": "none"})

    remove.assert_called_once_with(ann.discord_id, str(CAPTAIN_ROLE))


@pytest.mark.django_db
def test_leaving_the_new_events_squad_keeps_the_role_the_running_event_gives(client, event_admin, user_model) -> None:
    running = Squad.objects.create(event=_event("Running"), name="Alpha", team_discord_role=SQUAD_ROLE)
    upcoming = Squad.objects.create(event=_event("Next"), name="Alpha", team_discord_role=SQUAD_ROLE)
    ann = _user(user_model, "ann", SQUAD_ROLE)
    _ride(running, ann)
    _ride(upcoming, ann)
    signup = EventSignup.objects.get(event=upcoming.event, user=ann)
    client.force_login(event_admin)

    with patch("apps.events.views.remove_discord_role", return_value=True) as remove:
        client.post(
            reverse("events:squad_assign", args=[upcoming.event.pk]),
            {"signup_id": signup.pk, "squad_id": 0, "remove_squad_id": upcoming.pk},
        )

    remove.assert_not_called()
    assert not SquadMember.objects.filter(squad=upcoming, user=ann).exists()


@pytest.mark.django_db
def test_a_role_from_an_ended_event_does_not_hold_it_back(client, event_admin, user_model) -> None:
    old = Squad.objects.create(event=_event("Last", ended=True), name="Alpha", team_discord_role=SQUAD_ROLE)
    current = Squad.objects.create(event=_event("Now"), name="Alpha", team_discord_role=SQUAD_ROLE)
    ann = _user(user_model, "ann", SQUAD_ROLE)
    _ride(old, ann)
    _ride(current, ann)
    signup = EventSignup.objects.get(event=current.event, user=ann)
    client.force_login(event_admin)

    with patch("apps.events.views.remove_discord_role", return_value=True) as remove:
        client.post(
            reverse("events:squad_assign", args=[current.event.pk]),
            {"signup_id": signup.pk, "squad_id": 0, "remove_squad_id": current.pk},
        )

    remove.assert_called_once_with(ann.discord_id, str(SQUAD_ROLE))


@pytest.mark.django_db
def test_removing_a_captain_from_their_squad_takes_the_squad_role_too(client, event_admin, user_model) -> None:
    """Leading a squad earns its role, so the captaincy must go before the role is checked."""
    event = _event()
    alpha = Squad.objects.create(event=event, name="Alpha", team_discord_role=SQUAD_ROLE)
    ann = _user(user_model, "ann", SQUAD_ROLE)
    _ride(alpha, ann)
    alpha.captains.add(ann)
    signup = EventSignup.objects.get(event=event, user=ann)
    client.force_login(event_admin)

    with patch("apps.events.views.remove_discord_role", return_value=True) as remove:
        client.post(
            reverse("events:squad_assign", args=[event.pk]),
            {"signup_id": signup.pk, "squad_id": 0, "remove_squad_id": alpha.pk},
        )

    remove.assert_called_once_with(ann.discord_id, str(SQUAD_ROLE))


@pytest.mark.django_db
def test_removing_from_all_squads_drops_a_shared_captain_role_once_none_are_left(
    client, event_admin, user_model
) -> None:
    event = _event()
    alpha = Squad.objects.create(event=event, name="Alpha", discord_captain_role=CAPTAIN_ROLE)
    bravo = Squad.objects.create(event=event, name="Bravo", discord_captain_role=CAPTAIN_ROLE)
    ann = _user(user_model, "ann", CAPTAIN_ROLE)
    _ride(alpha, ann)
    SquadMember.objects.create(squad=bravo, user=ann, status=SquadMember.Status.MEMBER)
    alpha.captains.add(ann)
    bravo.captains.add(ann)
    signup = EventSignup.objects.get(event=event, user=ann)
    client.force_login(event_admin)

    with patch("apps.events.views.remove_discord_role", return_value=True) as remove:
        client.post(reverse("events:squad_assign", args=[event.pk]), {"signup_id": signup.pk, "squad_id": 0})

    assert [c.args for c in remove.call_args_list] == [(ann.discord_id, str(CAPTAIN_ROLE))]


# --- what the pages report ----------------------------------------------------------


@pytest.mark.django_db
def test_the_roles_page_does_not_flag_other_squads_captains(client, superuser, user_model) -> None:
    event = _event()
    alpha = Squad.objects.create(event=event, name="Alpha", discord_captain_role=CAPTAIN_ROLE)
    bravo = Squad.objects.create(event=event, name="Bravo", discord_captain_role=CAPTAIN_ROLE)
    ann = _user(user_model, "ann", CAPTAIN_ROLE)
    bob = _user(user_model, "bob", CAPTAIN_ROLE)
    stray = _user(user_model, "stray", CAPTAIN_ROLE)
    _ride(alpha, ann)
    _ride(bravo, bob)
    alpha.captains.add(ann)
    bravo.captains.add(bob)
    client.force_login(superuser)

    resp = client.get(reverse("events:discord_roles", args=[event.pk]))

    for row in resp.context["squad_audit"]:
        captain = next(c for c in row["cells"] if c["label"] == "Captain role")
        assert [u.pk for u in captain["extra"]] == [stray.pk]  # only the one who captains nothing
    # One column for the shared role, named for it rather than for a squad.
    assert [s.pk for s in resp.context["captain_role_squads"]] == [alpha.pk]
    by_user = {e["user"].pk: e["captain_role_status"][0] for e in resp.context["enriched_signups"]}
    assert by_user[ann.pk]["should_hold"] is True
    assert by_user[bob.pk]["should_hold"] is True


@pytest.mark.django_db
def test_the_roles_page_measures_the_captain_column_by_captaincy(client, superuser, user_model) -> None:
    event = _event()
    alpha = Squad.objects.create(event=event, name="Alpha", discord_captain_role=CAPTAIN_ROLE)
    rider = _user(user_model, "rider")
    _ride(alpha, rider)
    client.force_login(superuser)

    resp = client.get(reverse("events:discord_roles", args=[event.pk]))

    status = resp.context["enriched_signups"][0]["captain_role_status"][0]
    assert status["should_hold"] is False  # riding in Alpha does not make them its captain


@pytest.mark.django_db
def test_the_access_box_accepts_riders_of_another_running_event_on_the_same_role(user_model) -> None:
    running = Squad.objects.create(event=_event("Running"), name="Alpha", team_discord_role=SQUAD_ROLE)
    upcoming = Squad.objects.create(event=_event("Next"), name="Alpha", team_discord_role=SQUAD_ROLE)
    _ride(running, _user(user_model, "ann", SQUAD_ROLE))
    squads = list(Squad.objects.filter(pk=upcoming.pk).prefetch_related("captains", "vice_captains"))

    squad_access.annotate(squads, {}, role_names={}, public_channel_ids=set())

    row = next(r for r in squads[0].access.rows if r.label == "Squad role, not on squad")
    assert row.ok is True
