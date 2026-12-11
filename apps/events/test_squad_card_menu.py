"""The squad card's gear menu on Manage Squads: Edit, the invite link and Delete."""

from __future__ import annotations

import uuid
from datetime import date, timedelta

import pytest
from django.urls import reverse
from django.utils.html import escape

from apps.events.models import Event, Squad


@pytest.fixture
def event(db) -> Event:
    today = date.today()
    return Event.objects.create(title="ZRL", start_date=today, end_date=today + timedelta(days=7), visible=True)


def _card(client, event: Event, squad: Squad) -> str:
    """Fetch Manage Squads and cut out one squad's card, from its gear menu onwards.

    Returns:
        The page from this squad's gear button up to the next squad's.

    """
    body = client.get(reverse("events:squad_manage", args=[event.pk])).content.decode()
    start = body.index(f'aria-label="Options for squad {escape(squad.name)}"')
    end = body.find('aria-label="Options for squad ', start + 1)
    return body[start : end if end != -1 else len(body)]


@pytest.mark.django_db
def test_an_event_admin_gets_edit_invite_and_delete_in_the_gear_menu(client, event, event_admin) -> None:
    squad = Squad.objects.create(event=event, name="Alpha")
    client.force_login(event_admin)

    card = _card(client, event, squad)

    assert reverse("events:squad_edit", args=[event.pk, squad.pk]) in card
    assert "Create invite link" in card
    assert f'form="squad-invite-{squad.pk}"' in card
    assert f'form="squad-delete-{squad.pk}"' in card
    assert reverse("events:squad_delete", args=[event.pk, squad.pk]) in card
    # The old row of buttons and the invite link panel are gone.
    assert "btn-error btn-outline btn-sm" not in card
    assert "Squad Invite Link" not in card


@pytest.mark.django_db
def test_a_squad_with_a_link_offers_copy_and_reset(client, event, event_admin) -> None:
    squad = Squad.objects.create(event=event, name="Alpha", invite_token=uuid.uuid4())
    client.force_login(event_admin)

    card = _card(client, event, squad)

    invite = reverse("events:squad_invite", args=[squad.invite_token])
    assert f'data-invite-url="http://testserver{invite}"' in card
    assert "Copy invite link" in card
    assert "Reset invite link" in card
    assert "Create invite link" not in card
    # Resetting breaks the old link, so it asks first.
    assert "The current link will stop working." in card


@pytest.mark.django_db
def test_a_captain_gets_edit_and_the_link_but_not_delete(client, event, team_member) -> None:
    squad = Squad.objects.create(event=event, name="Alpha", invite_token=uuid.uuid4())
    squad.captains.add(team_member)
    client.force_login(team_member)

    card = _card(client, event, squad)

    assert reverse("events:squad_edit", args=[event.pk, squad.pk]) in card
    assert "Reset invite link" in card
    assert reverse("events:squad_delete", args=[event.pk, squad.pk]) not in card
    assert "Delete squad" not in card


@pytest.mark.django_db
def test_a_captain_sees_no_gear_on_a_squad_they_do_not_lead(client, event, team_member) -> None:
    mine = Squad.objects.create(event=event, name="Alpha")
    other = Squad.objects.create(event=event, name="Bravo", invite_token=uuid.uuid4())
    mine.captains.add(team_member)
    client.force_login(team_member)

    body = client.get(reverse("events:squad_manage", args=[event.pk])).content.decode()

    assert 'aria-label="Options for squad Alpha"' in body
    assert 'aria-label="Options for squad Bravo"' not in body
    assert reverse("events:squad_invite", args=[other.invite_token]) not in body


@pytest.mark.django_db
def test_a_quote_in_the_squad_name_cannot_break_the_confirm(client, event, event_admin) -> None:
    squad = Squad.objects.create(event=event, name="O'Brien's", invite_token=uuid.uuid4())
    client.force_login(event_admin)

    card = _card(client, event, squad)

    assert "Delete squad &quot;O\\u0027Brien\\u0027s&quot;?" in card
    assert "invite link for &quot;O\\u0027Brien\\u0027s&quot;?" in card
