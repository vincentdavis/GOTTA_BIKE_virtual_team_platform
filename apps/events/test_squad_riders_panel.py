"""A squad's Riders section on Manage Squads, fetched the first time it is opened.

Every rider's card and a full add-rider list per squad used to be built with the page, behind
sections that start closed: five sixths of its size, and most of the time it took.
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from apps.events.models import Event, EventSignup, Squad, SquadMember


@pytest.fixture
def event(db) -> Event:
    today = date.today()
    return Event.objects.create(title="Ladder", start_date=today, end_date=today + timedelta(days=7), visible=True)


def _rider(user_model, event, name: str, squad: Squad | None = None, **extra):
    user = user_model.objects.create_user(username=name, first_name=name.title(), last_name="Rider", **extra)
    EventSignup.objects.create(event=event, user=user)
    if squad is not None:
        SquadMember.objects.create(squad=squad, user=user, status=SquadMember.Status.MEMBER)
    return user


def _manage(client, event, query: str = "") -> str:
    return client.get(reverse("events:squad_manage", args=[event.pk]) + query).content.decode()


def _section(body: str, squad: Squad) -> str:
    """Cut one squad's Riders section out of the page.

    Returns:
        The section, from its ``<details`` to the card's footer.

    """
    start = body.rindex("<details", 0, body.index(f'id="squad-count-{squad.pk}"'))
    return body[start : body.index("Created ", start)]


@pytest.mark.django_db
def test_the_page_leaves_the_riders_to_be_fetched(client, event, event_admin, user_model):
    squad = Squad.objects.create(event=event, name="Aster")
    _rider(user_model, event, "ana", squad)
    _rider(user_model, event, "bea")
    client.force_login(event_admin)

    body = _manage(client, event)
    section = _section(body, squad)

    assert "Ana Rider" not in body
    assert "Bea Rider" not in body
    assert '<option value="">+ Add rider' not in body
    assert "1 member</span>" in section  # the count needs no click
    assert f'hx-get="{reverse("events:squad_riders_panel", args=[event.pk, squad.pk])}"' in section
    assert 'hx-trigger="toggle once"' in section
    assert "data-lazy-panel" in section
    assert f'href="?riders={squad.pk}#squad-{squad.pk}"' in section  # the way in without JS
    assert " open" not in section[: section.index(">")]


@pytest.mark.django_db
def test_opening_the_section_brings_that_squads_riders_alone(client, event, event_admin, user_model, open_riders):
    aster = Squad.objects.create(event=event, name="Aster")
    birch = Squad.objects.create(event=event, name="Birch")
    _rider(user_model, event, "ana", aster)
    _rider(user_model, event, "bea", birch)
    _rider(user_model, event, "cleo")
    client.force_login(event_admin)

    response = open_riders(client, aster)

    body = response.content.decode()
    members = body[: body.index("data-rider-picker")]
    assert response.status_code == 200
    assert "<html" not in body
    assert f'id="squad-panel-{aster.pk}"' in body
    assert "Ana Rider" in members
    assert "Bea Rider" not in members
    assert [label for label, _ in response.context["available_groups"]] == ["Needs a squad", "Birch"]


@pytest.mark.django_db
def test_someone_only_waiting_to_join_a_squad_still_needs_one(client, event, event_admin, user_model, open_riders):
    aster = Squad.objects.create(event=event, name="Aster")
    birch = Squad.objects.create(event=event, name="Birch")
    pending = _rider(user_model, event, "ana")
    SquadMember.objects.create(squad=birch, user=pending, status=SquadMember.Status.PENDING)
    client.force_login(event_admin)

    groups = dict(open_riders(client, aster).context["available_groups"])

    assert [signup.user_id for signup in groups["Needs a squad"]] == [pending.pk]


@pytest.mark.django_db
def test_the_page_builds_one_squads_riders_in_place_when_asked(client, event, event_admin, user_model):
    """The placeholder's link: for a browser without JS, and to try again after a failure."""
    aster = Squad.objects.create(event=event, name="Aster")
    birch = Squad.objects.create(event=event, name="Birch")
    _rider(user_model, event, "ana", aster)
    _rider(user_model, event, "bea", birch)
    client.force_login(event_admin)

    body = _manage(client, event, f"?riders={aster.pk}")
    section = _section(body, aster)

    assert " open" in section[: section.index(">")]
    assert 'hx-trigger="toggle once"' not in section
    assert "Ana Rider" in section
    assert body.count(f'id="squad-count-{aster.pk}"') == 1  # no second copy of what the fetch sends along
    assert body.count(f'id="squad-stats-{aster.pk}"') == 1
    assert 'hx-trigger="toggle once"' in _section(body, birch)


@pytest.mark.django_db
@pytest.mark.parametrize("query", ["?riders=", "?riders=abc", "?riders=999999"])
def test_a_squad_that_is_not_there_opens_nothing(client, event, event_admin, query):
    squad = Squad.objects.create(event=event, name="Aster")
    client.force_login(event_admin)

    assert 'hx-trigger="toggle once"' in _section(_manage(client, event, query), squad)


@pytest.mark.django_db
def test_the_section_is_never_a_page_of_its_own(client, event, event_admin):
    squad = Squad.objects.create(event=event, name="Aster")
    client.force_login(event_admin)

    response = client.get(reverse("events:squad_riders_panel", args=[event.pk, squad.pk]))

    manage = reverse("events:squad_manage", args=[event.pk])
    assert response.status_code == 302
    assert response["Location"] == f"{manage}?riders={squad.pk}#squad-{squad.pk}"


@pytest.mark.django_db
def test_only_people_who_can_open_the_page_can_fetch_the_riders(client, event, team_member, user_model, open_riders):
    squad = Squad.objects.create(event=event, name="Aster")
    _rider(user_model, event, "ana", squad)
    client.force_login(team_member)

    response = open_riders(client, squad)

    assert response.status_code == 403
    assert "Ana Rider" not in response.content.decode()


@pytest.mark.django_db
def test_a_captain_sees_another_squads_riders_without_the_controls(client, event, user_model, open_riders):
    """As on the page itself: a captain sees every squad, and changes only their own."""
    own = Squad.objects.create(event=event, name="Aster")
    other = Squad.objects.create(event=event, name="Birch")
    captain = _rider(user_model, event, "cap", own, permission_overrides={"team_member": True})
    own.captains.add(captain)
    _rider(user_model, event, "bea", other)
    client.force_login(captain)

    assert "+ Add rider" in open_riders(client, own).content.decode()
    body = open_riders(client, other).content.decode()
    assert "Bea Rider" in body
    assert "+ Add rider" not in body
    assert reverse("events:squad_set_captain", args=[event.pk, other.pk]) not in body


@pytest.mark.django_db
def test_a_squad_of_another_event_is_not_found(client, event, event_admin):
    other = Event.objects.create(title="Other", start_date=event.start_date, end_date=event.end_date, visible=True)
    squad = Squad.objects.create(event=other, name="Aster")
    client.force_login(event_admin)

    response = client.get(
        reverse("events:squad_riders_panel", args=[event.pk, squad.pk]),
        headers={"HX-Request": "true", "HX-Target": f"squad-panel-{squad.pk}"},
    )

    assert response.status_code == 404


@pytest.mark.django_db
def test_the_page_does_no_more_work_for_more_signups(client, event, event_admin, user_model, open_riders):
    squad = Squad.objects.create(event=event, name="Aster")
    _rider(user_model, event, "ana", squad)
    client.force_login(event_admin)
    _manage(client, event)
    open_riders(client, squad)

    def cost() -> tuple[int, int, int]:
        with CaptureQueriesContext(connection) as page:
            size = len(_manage(client, event))
        with CaptureQueriesContext(connection) as panel:
            open_riders(client, squad)
        return len(page), len(panel), size

    before = cost()
    for number in range(8):
        _rider(user_model, event, f"extra{number}")

    page, panel, size = cost()
    assert (page, panel) == before[:2]
    assert abs(size - before[2]) < 200  # signups add nothing to the page (tokens vary a little)
