"""The signup form keeps its dialog, and the rider's answers, when something is missing.

It used to post the whole page: a gap closed the dialog, threw away everything typed and named
one gap at a time. It is sent with htmx now, and a refusal answers with the form itself.
"""

import html
import re
from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from apps.events.models import Event, EventSignup, SignupQuestion

HTMX = {"HX-Request": "true"}


def _event(**overrides) -> Event:
    """Create an event open for signup that asks for a timezone.

    Args:
        **overrides: Event fields to change.

    Returns:
        The event.

    """
    today = timezone.localdate()
    fields = {
        "title": "Winter League",
        "start_date": today,
        "end_date": today + timedelta(days=30),
        "visible": True,
        "signups_open": True,
        "timezone_options": ["Americas", "EMEA"],
        "timezone_required": True,
    }
    return Event.objects.create(**{**fields, **overrides})


def _question(event: Event, label: str, kind: str, *, options=(), required: bool = True) -> SignupQuestion:
    """Add a signup question.

    Args:
        event: The event.
        label: The question.
        kind: Its type.
        options: Its choices.
        required: Whether it has to be answered.

    Returns:
        The question.

    """
    return SignupQuestion.objects.create(
        event=event,
        label=label,
        question_type=kind,
        options=list(options),
        required=required,
        order=event.signup_questions.count(),
    )


def _marked(body: str) -> list[str]:
    """List the fields marked as needing attention, in page order.

    Args:
        body: The form's HTML.

    Returns:
        Their POST names.

    """
    return re.findall(r'id="signup-field-([^"]+)" data-signup-field[^>]*\bdata-problem\b', body)


@pytest.fixture
def rider(client, team_member, complete_profile):
    """Sign in a rider who may sign up.

    Args:
        client: The test client.
        team_member: A team member.
        complete_profile: Fills in their profile.

    Returns:
        The rider.

    """
    complete_profile(team_member)
    client.force_login(team_member)
    return team_member


@pytest.mark.django_db
def test_every_gap_is_marked_at_once_and_the_answers_are_kept(client, rider):
    """One press of Sign Up names everything missing, and nothing has to be typed twice."""
    event = _event()
    power = _question(event, "Primary **power** source", "single", options=["Smart trainer", "Pedals"])
    goal = _question(event, "Goal", "text")
    nights = _question(event, "Nights", "multi", options=["Tue", "Wed"])
    agree = _question(event, "Agree", "boolean")
    _question(event, "Anything else", "text", required=False)

    response = client.post(
        reverse("events:event_signup", args=[event.pk]),
        {"signup_timezone": "EMEA", f"custom_q_{goal.pk}": "Have <fun>", "notes": "Away in March"},
        headers=HTMX,
    )
    body = response.content.decode()

    assert response.status_code == 200
    assert not EventSignup.objects.exists()
    assert "<html" not in body  # the form alone, to go back into the open dialog
    assert _marked(body) == [f"custom_q_{q.pk}" for q in (power, nights, agree)]
    assert "3 answers still needed" in body
    assert ">Primary power source</a>" in body  # the list names it in plain text, not Markdown
    for what_to_do in ("Choose one", "Choose at least one", "Tick the box to continue"):
        assert what_to_do in body
    assert 'value="EMEA" class="checkbox checkbox-sm" checked' in body
    assert 'value="Have &lt;fun&gt;"' in body
    assert ">Away in March</textarea>" in body
    assert "csrfmiddlewaretoken" in body


@pytest.mark.django_db
def test_the_events_own_choices_are_marked_too(client, rider):
    """Timezone and squad gender are checked with the questions, not before them."""
    event = _event(squad_gender_required=True, squad_gender_options=["Mixed", "Women"])
    goal = _question(event, "Goal", "text")

    body = client.post(reverse("events:event_signup", args=[event.pk]), headers=HTMX).content.decode()

    assert _marked(body) == ["signup_timezone", "signup_squad_gender", f"custom_q_{goal.pk}"]


@pytest.mark.django_db
def test_a_choice_the_event_dropped_while_the_form_was_open(client, rider):
    """It is taken off the form and the group is marked, whether or not it is required."""
    event = _event(timezone_required=False)

    body = client.post(
        reverse("events:event_signup", args=[event.pk]), {"signup_timezone": ["EMEA", "APAC"]}, headers=HTMX
    ).content.decode()

    assert _marked(body) == ["signup_timezone"]
    assert "These choices have changed" in body
    assert "APAC" not in body
    assert not EventSignup.objects.exists()


@pytest.mark.django_db
def test_each_problem_is_tied_to_its_control(client, rider):
    """A screen reader hears what to do on reaching the control, and the list links to it."""
    event = _event()
    power = _question(event, "Power", "single", options=["Pedals"])

    body = client.post(reverse("events:event_signup", args=[event.pk]), headers=HTMX).content.decode()

    select = re.search(rf'<select id="custom_q_{power.pk}"[^>]*>', body).group()
    assert 'aria-invalid="true"' in select
    assert f'aria-describedby="signup-problem-custom_q_{power.pk}"' in select
    assert f'id="signup-problem-custom_q_{power.pk}"' in body
    group = re.search(r'<div id="signup-field-signup_timezone"[^>]*>', body).group()
    assert 'aria-describedby="signup-problem-signup_timezone"' in group
    for name in ("signup_timezone", f"custom_q_{power.pk}"):
        assert f'data-signup-jump="signup-field-{name}"' in body


@pytest.mark.django_db
def test_a_complete_form_signs_up_and_reloads_the_event(client, rider):
    """Htmx is told to load the event page, where the confirmation shows."""
    event = _event()
    goal = _question(event, "Goal", "text")

    response = client.post(
        reverse("events:event_signup", args=[event.pk]),
        {"signup_timezone": "EMEA", f"custom_q_{goal.pk}": "Fun", "notes": " Hi "},
        headers=HTMX,
    )

    event_page = reverse("events:event_detail", args=[event.pk])
    assert response.headers["HX-Redirect"] == event_page
    signup = EventSignup.objects.get(event=event, user=rider)
    assert (signup.signup_timezone, signup.notes) == (["EMEA"], "Hi")
    assert signup.custom_answers == {str(goal.pk): "Fun"}
    assert "You have signed up for this event!" in client.get(event_page).content.decode()


@pytest.mark.django_db
def test_signups_closing_while_the_form_is_open(client, rider):
    """The dialog says so and keeps what was typed; unanswered questions are not the point."""
    event = _event(signups_open=False)
    _question(event, "Goal", "text")

    body = client.post(
        reverse("events:event_signup", args=[event.pk]), {"notes": "Away in March"}, headers=HTMX
    ).content.decode()

    assert "Signups are not open for this event." in body
    assert "Away in March" in body
    assert _marked(body) == []


@pytest.mark.django_db
def test_a_second_signup_points_to_the_first(client, rider):
    """Signed up in another tab: link to that signup rather than lose the dialog."""
    event = _event()
    EventSignup.objects.create(event=event, user=rider)

    response = client.post(reverse("events:event_signup", args=[event.pk]), {"signup_timezone": "EMEA"}, headers=HTMX)
    body = response.content.decode()

    assert "You are already signed up for this event." in body
    assert f'href="{reverse("events:event_detail", args=[event.pk])}?signup=1"' in body
    assert f'hx-post="{reverse("events:event_signup", args=[event.pk])}"' in body


@pytest.mark.django_db
def test_a_requirement_no_longer_met_links_to_the_fix(client, rider):
    """The page's own "Press Sign up" makes no sense inside the dialog, so it links instead."""
    event = _event(require_race_verified_signup=True)

    body = html.unescape(client.post(reverse("events:event_signup", args=[event.pk]), headers=HTMX).content.decode())

    assert "this event requires Race Verified status." in body
    assert "Press Sign up" not in body
    assert f'href="{reverse("events:event_detail", args=[event.pk])}?signup=1"' in body


@pytest.mark.django_db
def test_editing_keeps_the_changes_and_leaves_the_signup_alone(client, rider):
    """A refused edit shows what was just sent, not what is saved, and saves none of it."""
    event = _event()
    goal = _question(event, "Goal", "text")
    power = _question(event, "Power", "single", options=["Pedals", "Trainer"])
    signup = EventSignup.objects.create(
        event=event,
        user=rider,
        signup_timezone=["EMEA"],
        notes="Old note",
        custom_answers={str(goal.pk): "Win", str(power.pk): "Hub"},
    )

    body = client.post(
        reverse("events:event_signup_edit", args=[event.pk]),
        {"signup_timezone": "Americas", f"custom_q_{power.pk}": "Pedals", "notes": "New note"},
        headers=HTMX,
    ).content.decode()

    assert _marked(body) == [f"custom_q_{goal.pk}"]
    assert "1 answer still needed" in body
    assert "New note" in body
    assert "Old note" not in body
    assert 'value="Americas" class="checkbox checkbox-sm" checked' in body
    assert '<option value="Pedals" selected>' in body
    assert '<option value="Hub">' in body  # saved, since dropped by the organisers, still theirs to pick
    assert "Save Changes" in body
    signup.refresh_from_db()
    assert (signup.signup_timezone, signup.notes) == (["EMEA"], "Old note")
    assert signup.custom_answers == {str(goal.pk): "Win", str(power.pk): "Hub"}


@pytest.mark.django_db
def test_a_saved_edit_reloads_the_event(client, rider):
    """As signing up does."""
    event = _event()
    signup = EventSignup.objects.create(event=event, user=rider, signup_timezone=["EMEA"])

    response = client.post(
        reverse("events:event_signup_edit", args=[event.pk]), {"signup_timezone": "Americas"}, headers=HTMX
    )

    assert response.headers["HX-Redirect"] == reverse("events:event_detail", args=[event.pk])
    signup.refresh_from_db()
    assert signup.signup_timezone == ["Americas"]


@pytest.mark.django_db
def test_without_htmx_the_message_names_every_gap(client, rider):
    """A plain POST still works: back to the event page, told everything that is missing."""
    event = _event()
    _question(event, "Goal", "text")
    _question(event, "Agree", "boolean")

    response = client.post(reverse("events:event_signup", args=[event.pk]), follow=True)

    assert response.redirect_chain == [(reverse("events:event_detail", args=[event.pk]), 302)]
    assert [str(m) for m in response.context["messages"]] == [
        'Please select at least one timezone. Please answer "Goal". Please confirm "Agree".'
    ]


@pytest.mark.django_db
def test_the_event_page_offers_the_form_with_nothing_marked(client, rider):
    """The same form, blank, and the script that looks after it."""
    event = _event()
    goal = _question(event, "Goal", "text")

    body = client.get(reverse("events:event_detail", args=[event.pk])).content.decode()

    dialog = body[body.index('<dialog id="signup_modal"') :]
    dialog = dialog[: dialog.index("</dialog>")]
    assert f'id="signup-field-custom_q_{goal.pk}"' in dialog
    assert _marked(dialog) == []
    assert "still needed" not in dialog
    assert "data-signup-summary" not in dialog
    assert "htmx:afterSettle" in body


@pytest.mark.django_db
def test_signing_up_again_fills_in_the_questions_answered_before(client, rider):
    """After withdrawing, as the page has always done; the rest of the form starts blank."""
    event = _event()
    goal = _question(event, "Goal", "text")
    EventSignup.objects.create(
        event=event,
        user=rider,
        status=EventSignup.Status.WITHDRAWN,
        signup_timezone=["EMEA"],
        custom_answers={str(goal.pk): "Win"},
    )

    form = client.get(reverse("events:event_detail", args=[event.pk])).context["signup_form"]

    assert not form["editing"]
    assert form["questions"][0]["text_value"] == "Win"
    assert form["choices"][0]["chosen"] == []
