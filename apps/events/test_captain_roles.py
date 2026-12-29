"""People holding a captain role while captaining nothing, and the banner that asks about them."""

from __future__ import annotations

import json
from datetime import date, timedelta
from itertools import count
from unittest.mock import patch

import pytest
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import GuildMember
from apps.events import captain_roles
from apps.events.models import Event, EventSignup, KeptCaptainRole, Squad, SquadMember
from apps.events.views import _can_manage_event_squads
from apps.team.models import DiscordRole

GENERAL, WEST, EAST, REGION = 5001, 5002, 5003, 5004
_discord_ids = count(700_000_001)


def _event(title: str = "ZRL", **extra) -> Event:
    today = date.today()
    return Event.objects.create(
        title=title, start_date=today, end_date=today + timedelta(days=30), visible=True, **extra
    )


@pytest.fixture
def event(db) -> Event:
    """Build an event whose squads use a general captain role and a regional one.

    Returns:
        The event. Alpha and Bravo use the general role, Cedar and Dune the western one.

    """
    for role_id, name in ((GENERAL, "Captain"), (WEST, "West Captains"), (REGION, "West")):
        DiscordRole.objects.create(role_id=str(role_id), name=name, position=1)
    event = _event()
    for name, role in (("Alpha", GENERAL), ("Bravo", GENERAL), ("Cedar", WEST), ("Dune", WEST)):
        Squad.objects.create(event=event, name=name, discord_captain_role=role)
    return event


def _user(user_model, name: str, *roles: int):
    return user_model.objects.create_user(
        username=name,
        first_name=name.title(),
        last_name="Rider",
        discord_id=str(next(_discord_ids)),
        discord_roles={str(role): str(role) for role in roles},
        permission_overrides={"team_member": True},
    )


def _review(event: Event) -> captain_roles.Review:
    return captain_roles.review(event, event.squads.prefetch_related("captains", "vice_captains").order_by("name"))


def _names(holders) -> list[str]:
    return [holder.user.first_name for holder in holders]


def _answer(client, event: Event, user, action: str, **extra):
    return client.post(reverse("events:captain_role_review", args=[event.pk, user.pk]), {"action": action}, **extra)


# --- who is asked about -------------------------------------------------------------


@pytest.mark.django_db
def test_a_captain_may_hold_the_captain_role_their_own_squad_does_not_use(event, user_model) -> None:
    """The bug: a western captain holding the general role was listed on every general squad."""
    cat, val = _user(user_model, "cat", GENERAL, WEST), _user(user_model, "val", GENERAL)
    event.squads.get(name="Cedar").captains.add(cat)
    event.squads.get(name="Dune").vice_captains.add(val)
    _user(user_model, "stray", GENERAL)

    assert _names(_review(event).strays) == ["Stray"]


@pytest.mark.django_db
def test_someone_with_two_captain_roles_is_listed_once_with_both(event, user_model) -> None:
    _user(user_model, "stray", GENERAL, WEST)

    (holder,) = _review(event).strays

    assert [role.name for role in holder.roles] == ["Captain", "West Captains"]


@pytest.mark.django_db
def test_a_captain_in_another_running_event_on_the_same_role_is_left_out(event, user_model) -> None:
    other = Squad.objects.create(event=_event("Ladder"), name="Echo", discord_captain_role=GENERAL)
    other.captains.add(_user(user_model, "eve", GENERAL))

    assert _review(event).strays == []


@pytest.mark.django_db
def test_someone_who_left_the_server_is_left_out(event, user_model) -> None:
    gus = _user(user_model, "gus", GENERAL)
    GuildMember.objects.create(discord_id=gus.discord_id, username="gus", date_left=timezone.now())

    assert _review(event).strays == []


@pytest.mark.django_db
@pytest.mark.parametrize("field", ["region_role", "team_discord_role"])
def test_a_captain_role_riders_get_too_is_reported_and_never_offered_for_removal(event, user_model, field) -> None:
    Squad.objects.create(event=event, name="Echo", discord_captain_role=REGION)
    Squad.objects.filter(event=event, name="Alpha").update(**{field: REGION})
    _user(user_model, "rider", REGION)

    review = _review(event)

    assert review.strays == []
    (clash,) = review.clashes
    assert (clash.role.name, [squad.name for squad in clash.squads], clash.opens) == ("West", ["Echo"], "squad")


@pytest.mark.django_db
def test_a_timezone_role_used_as_a_captain_role_is_a_clash_too(event, user_model) -> None:
    Squad.objects.create(event=event, name="Echo", discord_captain_role=REGION)
    event.timezone_options, event.timezone_role_map = ["West"], {"West": str(REGION)}
    event.save()
    _user(user_model, "rider", REGION)

    review = _review(event)

    assert review.strays == []
    assert [clash.role.id for clash in review.clashes] == [str(REGION)]


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("setup", "also"),
    [
        ({"coordinator_role_ids": [str(GENERAL)]}, "a coordinator role"),
        ({"head_captain_role_id": GENERAL}, "the head captain role"),
    ],
)
def test_a_captain_role_that_opens_every_squad_is_reported_not_hidden(event, user_model, setup, also) -> None:
    """Its holders are staff, so none is offered for removal, but an admin has to be told why."""
    Event.objects.filter(pk=event.pk).update(**setup)
    event.refresh_from_db()
    holder = _user(user_model, "holder", GENERAL)

    review = _review(event)

    assert _can_manage_event_squads(holder, event) is True  # what the warning says
    assert review.strays == []
    (clash,) = review.clashes
    assert ([squad.name for squad in clash.squads], clash.opens, clash.also) == (["Alpha", "Bravo"], "event", also)
    assert review.opening == [clash]


@pytest.mark.django_db
def test_another_events_coordinator_role_is_no_clash_here(event, user_model) -> None:
    _event("Ladder", coordinator_role_ids=[str(GENERAL)], head_captain_role_id=WEST)
    _user(user_model, "stray", GENERAL)

    review = _review(event)

    assert review.clashes == []
    assert _names(review.strays) == ["Stray"]


@pytest.mark.django_db
def test_a_shared_role_riders_get_too_opens_nothing(event) -> None:
    Squad.objects.filter(event=event, name="Cedar").update(region_role=GENERAL)

    review = _review(event)

    assert [(clash.also, clash.opens) for clash in review.clashes] == [("given to riders", "")]
    assert review.opening == []


@pytest.mark.django_db
def test_a_role_with_two_other_jobs_names_both(event) -> None:
    Squad.objects.filter(event=event, name="Cedar").update(region_role=GENERAL)
    Event.objects.filter(pk=event.pk).update(coordinator_role_ids=[str(GENERAL)])
    event.refresh_from_db()

    (clash,) = _review(event).clashes

    assert (clash.also, clash.opens) == ("a coordinator role and given to riders", "event")


@pytest.mark.django_db
def test_squads_nobody_leads_are_named(event, user_model) -> None:
    event.squads.get(name="Alpha").captains.add(_user(user_model, "ann"))
    event.squads.get(name="Cedar").vice_captains.add(_user(user_model, "cat"))

    assert [squad.name for squad in _review(event).leaderless] == ["Bravo", "Dune"]


@pytest.mark.django_db
def test_the_squad_they_ride_for_is_named_with_whether_it_has_a_captain(client, event, superuser, user_model) -> None:
    stray = _user(user_model, "stray", GENERAL)
    SquadMember.objects.create(squad=event.squads.get(name="Dune"), user=stray, status=SquadMember.Status.MEMBER)
    client.force_login(superuser)

    body = client.get(reverse("events:squad_manage", args=[event.pk])).content.decode()

    assert [squad.name for squad in _review(event).strays[0].rides_for] == ["Dune"]
    assert ">Dune</a> (no captain set)" in body


# --- the banner ---------------------------------------------------------------------


@pytest.mark.django_db
def test_the_banner_names_the_person_once_and_the_cards_do_not(client, event, superuser, user_model) -> None:
    _user(user_model, "stray", GENERAL)
    client.force_login(superuser)

    body = client.get(reverse("events:squad_manage", args=[event.pk])).content.decode()

    assert "1 person has a captain role but captains no squad" in body
    assert "4 squads have no captain set" in body
    assert body.count('<span class="font-medium">Stray Rider</span>') == 1
    assert "Captain role, not a leader" not in body


@pytest.mark.django_db
def test_the_banner_explains_a_captain_role_that_is_a_coordinator_role(client, event, superuser, user_model) -> None:
    Event.objects.filter(pk=event.pk).update(coordinator_role_ids=[str(GENERAL)])
    _user(user_model, "holder", GENERAL)
    client.force_login(superuser)

    body = " ".join(client.get(reverse("events:squad_manage", args=[event.pk])).content.decode().split())

    assert "1 captain role lets people manage squads they don't captain" in body
    assert "It is also a coordinator role, so" in body
    assert "everyone who holds it can manage every squad in this event" in body
    assert reverse("events:event_role_setup", args=[event.pk]) in body
    assert "Squads with no captain:" in body  # the ones to set before unticking it
    assert "Holder Rider" not in body


@pytest.mark.django_db
def test_no_banner_when_there_is_nobody_to_ask_about(client, event, superuser) -> None:
    client.force_login(superuser)

    body = client.get(reverse("events:squad_manage", args=[event.pk])).content.decode()

    assert "captains no squad" not in body
    assert "squads have no captain set" not in body


@pytest.mark.django_db
def test_a_captain_does_not_see_the_banner(client, event, user_model) -> None:
    ann = _user(user_model, "ann", GENERAL)
    event.squads.get(name="Alpha").captains.add(ann)
    _user(user_model, "stray", GENERAL)
    client.force_login(ann)

    response = client.get(reverse("events:squad_manage", args=[event.pk]))

    assert response.status_code == 200
    assert "Stray Rider" not in response.content.decode()


# --- answering it -------------------------------------------------------------------


@pytest.mark.django_db
def test_keep_stops_asking_and_undo_asks_again(client, event, superuser, user_model) -> None:
    stray = _user(user_model, "stray", GENERAL, WEST)
    client.force_login(superuser)

    with patch("apps.events.views.remove_discord_role") as remove:
        _answer(client, event, stray, "keep")
        review = _review(event)
        assert (_names(review.strays), _names(review.kept)) == ([], ["Stray"])
        assert set(KeptCaptainRole.objects.values_list("role_id", "kept_by")) == {
            (GENERAL, superuser.pk),
            (WEST, superuser.pk),
        }

        _answer(client, event, stray, "unkeep")

    assert _names(_review(event).strays) == ["Stray"]
    remove.assert_not_called()


@pytest.mark.django_db
def test_keep_covers_only_the_role_they_held_then(client, event, superuser, user_model) -> None:
    stray = _user(user_model, "stray", GENERAL)
    client.force_login(superuser)
    _answer(client, event, stray, "keep")
    stray.discord_roles = {str(GENERAL): "x", str(WEST): "x"}
    stray.save()

    review = _review(event)

    assert [role.name for role in review.strays[0].roles] == ["West Captains"]
    assert [role.name for role in review.kept[0].roles] == ["Captain"]


@pytest.mark.django_db
def test_remove_takes_only_the_listed_captain_roles(client, event, superuser, user_model) -> None:
    stray = _user(user_model, "stray", GENERAL, WEST, REGION)
    client.force_login(superuser)

    with patch("apps.events.views.remove_discord_role", return_value=True) as remove:
        response = _answer(client, event, stray, "remove", follow=True)

    assert {call.args for call in remove.call_args_list} == {
        (stray.discord_id, str(GENERAL)),
        (stray.discord_id, str(WEST)),
    }
    stray.refresh_from_db()
    assert set(stray.discord_roles) == {str(REGION)}
    assert "Removed the captain roles from Stray Rider." in response.content.decode()


@pytest.mark.django_db
def test_remove_leaves_someone_made_a_captain_since_the_page_opened(client, event, superuser, user_model) -> None:
    ann = _user(user_model, "ann", GENERAL)
    event.squads.get(name="Dune").captains.add(ann)
    client.force_login(superuser)

    with patch("apps.events.views.remove_discord_role") as remove:
        response = _answer(client, event, ann, "remove", follow=True)

    remove.assert_not_called()
    assert "already dealt with" in response.content.decode()


@pytest.mark.django_db
def test_a_refusal_from_discord_keeps_them_listed(client, event, superuser, user_model) -> None:
    stray = _user(user_model, "stray", GENERAL)
    client.force_login(superuser)

    with patch("apps.events.views.remove_discord_role", return_value=False):
        response = _answer(client, event, stray, "remove", follow=True)

    assert "Discord did not remove the captain role from Stray Rider." in response.content.decode()
    assert _names(_review(event).strays) == ["Stray"]


@pytest.mark.django_db
def test_the_redrawn_banner_stays_open_and_moves_on_to_the_next_person(client, event, superuser, user_model) -> None:
    for name in ("ada", "bob", "cid"):
        _user(user_model, name, GENERAL)
    client.force_login(superuser)

    response = _answer(client, event, user_model.objects.get(username="bob"), "keep", headers={"hx-request": "true"})

    body = response.content.decode()
    assert "2 people have a captain role but captain no squad" in body
    assert [holder.user.first_name for holder in response.context["captain_review"].strays if holder.focused] == ["Cid"]
    assert body.count("autofocus") == 1
    assert "<html" not in body
    assert json.loads(response["HX-Trigger"])["showToast"][0]["message"] == "Bob Rider keeps the captain role."


@pytest.mark.django_db
def test_only_someone_who_manages_the_events_roles_can_answer(client, event, user_model) -> None:
    ann, stray = _user(user_model, "ann", GENERAL), _user(user_model, "stray", GENERAL)
    event.squads.get(name="Alpha").captains.add(ann)
    client.force_login(ann)

    with patch("apps.events.views.remove_discord_role") as remove:
        assert _answer(client, event, stray, "remove").status_code == 403
        assert _answer(client, event, stray, "keep").status_code == 403

    remove.assert_not_called()
    assert not KeptCaptainRole.objects.exists()


@pytest.mark.django_db
def test_an_unknown_action_does_nothing(client, event, superuser, user_model) -> None:
    client.force_login(superuser)

    assert _answer(client, event, _user(user_model, "stray", GENERAL), "ban").status_code == 400


# --- the Discord Roles page ---------------------------------------------------------


@pytest.mark.django_db
def test_the_roles_page_follows_the_same_rule(client, event, superuser, user_model) -> None:
    cat, kept, stray = (_user(user_model, name, GENERAL) for name in ("cat", "kept", "stray"))
    cedar = event.squads.get(name="Cedar")
    cedar.captains.add(cat)
    KeptCaptainRole.objects.create(event=event, user=kept, role_id=GENERAL)
    for user in (cat, kept, stray):
        EventSignup.objects.create(event=event, user=user)
        SquadMember.objects.create(squad=cedar, user=user, status=SquadMember.Status.MEMBER)
    client.force_login(superuser)

    response = client.get(reverse("events:discord_roles", args=[event.pk]))

    alpha = next(row for row in response.context["squad_audit"] if row["squad"].name == "Alpha")
    captain = next(cell for cell in alpha["cells"] if cell["label"] == "Captain role")
    assert [user.pk for user in captain["extra"]] == [stray.pk]
    general = {entry["user"].pk: entry["captain_role_status"][0] for entry in response.context["enriched_signups"]}
    assert [general[user.pk]["flagged"] for user in (cat, kept, stray)] == [False, False, True]
    # Cat's squad uses the western role, so not having the general one would be no gap.
    assert general[cat.pk]["should_hold"] is False
    assert response.content.decode().count("Has the captain role but should not") == 1
