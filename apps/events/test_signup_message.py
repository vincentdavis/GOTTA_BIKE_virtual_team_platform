"""The Discord message about a signup: what it carries, when it is posted, and who chooses."""

from datetime import date, timedelta
from unittest.mock import patch

import pytest
from django.urls import reverse

from apps.accounts.discord_service import ChannelPostResult
from apps.events import signup_message
from apps.events.models import Event, EventSignup, SignupQuestion
from apps.events.signup_questions import active_questions
from apps.events.tasks import post_signup_notification

SEND = "apps.events.tasks.send_discord_channel_message"
POST = "apps.events.signup_message_views.post_discord_channel_message"
PUBLIC = "apps.events.signup_message_views._cached_public_channel_ids"
HEAD_CAPTAIN = 777


@pytest.fixture
def event(db) -> Event:
    """Build an event that posts its signups to a channel.

    Returns:
        The event.

    """
    today = date.today()
    return Event.objects.create(
        title="Ladder",
        start_date=today,
        end_date=today + timedelta(days=30),
        visible=True,
        signups_open=True,
        signup_notification_channel_id=1234567890,
        head_captain_role_id=HEAD_CAPTAIN,
        timezone_options=["EMEA", "Americas"],
        require_complete_profile_signup=False,
    )


@pytest.fixture
def questions(event) -> list[SignupQuestion]:
    """Give the event one question of each kind this file needs.

    Returns:
        A yes/no question, a text one and a multiple-choice one.

    """
    make = SignupQuestion.objects.create
    return [
        make(event=event, label="Will you **captain**?", question_type="boolean", order=0),
        make(event=event, label="Favourite route", question_type="text", order=1),
        make(event=event, label="Which nights", question_type="multi", options=["Mon", "Tue", "Wed"], order=2),
    ]


@pytest.fixture
def rider(team_member):
    """Name the rider these tests sign up.

    Returns:
        The rider.

    """
    team_member.first_name, team_member.last_name = "Aria", "Tester"
    team_member.gender = "female"
    team_member.save()
    return team_member


def _choose(event: Event, *keys: str) -> None:
    event.signup_message_fields = list(keys)
    event.save(update_fields=["signup_message_fields"])


def _posted(signup: EventSignup, **kwargs) -> str:
    """Post a signup's message and return its text.

    Returns:
        What was sent to Discord.

    """
    with patch(SEND, return_value=True) as send:
        post_signup_notification(signup_id=signup.pk, profile_url="https://x.test/user/profile/9/", **kwargs)
    assert send.call_args.kwargs["allowed_user_ids"] == []
    return send.call_args.args[1]


def _head_captain(user_model):
    return user_model.objects.create_user(
        username="cap",
        email="cap@example.test",
        permission_overrides={"team_member": True},
        discord_roles={str(HEAD_CAPTAIN): "Head Captain"},
    )


# --- what the message carries ----------------------------------------------------------------------


def test_until_somebody_chooses_it_carries_the_usual_fields(
    event, questions, rider, zp_team_rider_factory, rider_profile_factory
) -> None:
    rider.zwid = 444001
    rider.save(update_fields=["zwid"])
    zp_team_rider_factory(zwid=444001, div=20)
    rider_profile_factory(zwid=444001, velo=1580.4, category_racing="Gold")
    signup = EventSignup.objects.create(event=event, user=rider, signup_timezone=["EMEA"], notes="Away in May")

    assert _posted(signup).splitlines() == [
        "📝 **New signup — Ladder**",
        "Rider: [Aria Tester](https://x.test/user/profile/9/)",
        "**Timezone:** EMEA",
        "**ZwiftPower:** Category B",
        "**vELO 1:** Rating 1580 · Category Gold",
    ]


def test_it_carries_the_fields_that_were_chosen_and_leaves_out_empty_ones(event, questions, rider) -> None:
    captain, route, nights = questions
    _choose(event, "profile_link", "gender", "notes", "zwid", "ftp", f"q{captain.pk}", f"q{nights.pk}")
    signup = EventSignup.objects.create(
        event=event,
        user=rider,
        signup_timezone=["EMEA"],
        notes="Away\nin May",
        custom_answers={str(captain.pk): True, str(route.pk): "Sand", str(nights.pk): ["Mon", "Wed"]},
    )

    assert _posted(signup).splitlines() == [
        "📝 **New signup — Ladder**",
        "Rider: [Aria Tester](https://x.test/user/profile/9/) · [View profile](https://x.test/user/profile/9/)",
        "**Gender:** Female",
        "**Notes:** Away in May",
        "**Will you captain?** Yes",
        "**Which nights:** Mon, Wed",
    ]


def test_all_questions_covers_one_added_later_and_an_unticked_box_reads_no(event, questions, rider) -> None:
    _choose(event, "all_questions")
    SignupQuestion.objects.create(event=event, label="Own a trainer", question_type="boolean", order=9)
    text = _posted(EventSignup.objects.create(event=event, user=rider))
    assert "**Will you captain?** No" in text
    assert "**Own a trainer:** No" in text
    assert "Favourite route" not in text  # not answered, and not a yes/no question


def test_what_a_rider_typed_cannot_ping_or_format(event, questions, rider) -> None:
    route = questions[1]
    _choose(event, f"q{route.pk}")
    answer = "@everyone **look** [here](https://evil.test)" + "x" * 500
    text = _posted(EventSignup.objects.create(event=event, user=rider, custom_answers={str(route.pk): answer}))
    line = text.splitlines()[-1]
    assert r"\*\*look\*\* \[here\](https://evil.test)" in line
    assert line.endswith("…")
    assert len(line) < 260


def test_a_message_too_long_for_discord_is_cut_short(event, rider) -> None:
    labels = [f"Question number {n}" for n in range(20)]
    made = [
        SignupQuestion.objects.create(event=event, label=label, question_type="text", order=n)
        for n, label in enumerate(labels)
    ]
    _choose(event, "all_questions")
    signup = EventSignup.objects.create(
        event=event, user=rider, custom_answers={str(question.pk): "word " * 60 for question in made}
    )
    text = _posted(signup)
    assert len(text) < 2000
    assert text.startswith("📝 **New signup — Ladder**")
    assert text.splitlines()[-1].endswith("more lines that didn't fit.")


def test_email_is_never_offered(event, questions) -> None:
    event.signup_export_emails = True
    event.save(update_fields=["signup_export_emails"])
    offered = {column.key for group in signup_message.field_groups(event, questions) for column in group.columns}
    assert not offered & {"email", "name", "squads", "event_role", "signed_up"}
    assert signup_message.valid_keys(event, questions, ["email", "gender", "nonsense"]) == ["gender"]


def test_the_example_rider_has_something_in_every_field(event, questions) -> None:
    event.squad_gender_required = True
    entry = signup_message.example_entry(event, questions)
    for group in signup_message.field_groups(event, questions):
        for column in group.columns:
            if column.key == signup_message.PROFILE_LINK:
                continue
            message = signup_message.build_message(event, questions, entry, keys=[column.key])
            assert len(message.lines) == 1, f"{column.key} shows nothing in the preview"


# --- when it is posted ----------------------------------------------------------------------------


def test_changing_an_answer_the_message_shows_posts_an_update(event, questions, rider, auth_client) -> None:
    route = questions[1]
    _choose(event, "timezone", f"q{route.pk}")
    signup = EventSignup.objects.create(
        event=event, user=rider, signup_timezone=["EMEA"], custom_answers={str(route.pk): "Sand"}
    )
    with patch("apps.events.tasks.notify_signup_to_channel") as task:
        auth_client.post(
            reverse("events:event_signup_edit", args=[event.pk]),
            {"signup_timezone": ["Americas"], f"custom_q_{route.pk}": ""},
        )
    sent = task.enqueue.call_args.kwargs
    assert sent["changed"] == sorted([f"q{route.pk}", "timezone"])

    text = _posted(signup, changed=sent["changed"])
    assert text.splitlines()[0] == "✏️ **Updated signup — Ladder**"
    assert "**Timezone:** Americas *(changed)*" in text
    assert "**Favourite route:** none *(changed)*" in text


def test_a_change_the_message_does_not_show_posts_nothing(event, questions, rider, auth_client) -> None:
    EventSignup.objects.create(event=event, user=rider, signup_timezone=["EMEA"])
    with patch("apps.events.tasks.notify_signup_to_channel") as task:
        auth_client.post(
            reverse("events:event_signup_edit", args=[event.pk]), {"signup_timezone": ["EMEA"], "notes": "New note"}
        )
    assert EventSignup.objects.get(event=event, user=rider).notes == "New note"
    task.enqueue.assert_not_called()


def test_a_rider_added_by_a_captain_is_told_but_not_posted(event, rider, client, user_model) -> None:
    rider.discord_id = "4242"
    rider.save(update_fields=["discord_id"])
    client.force_login(_head_captain(user_model))
    with (
        patch("apps.events.tasks.notify_signup_to_channel") as post,
        patch("apps.events.tasks.dm_signup_confirmation") as dm,
    ):
        client.post(reverse("events:add_members", args=[event.pk]), {"user_ids": [rider.pk]})
    assert event.signups.filter(user=rider).exists()
    post.enqueue.assert_not_called()
    dm.enqueue.assert_called_once()


# --- the page --------------------------------------------------------------------------------------


def _url(event: Event) -> str:
    return reverse("events:signup_message", args=[event.pk])


def test_only_event_admins_and_the_head_captain_can_open_it(
    event, auth_client, client, event_admin, user_model
) -> None:
    assert auth_client.get(_url(event)).status_code == 302
    fetch = {"HX-Request": "true", "HX-Target": "signup-message-preview"}
    assert auth_client.post(_url(event), {"fields": "gender"}, headers=fetch).status_code == 403
    for person in (event_admin, _head_captain(user_model)):
        client.force_login(person)
        assert client.get(_url(event)).status_code == 200


def test_a_head_captain_finds_it_on_the_event_page_and_is_not_sent_to_edit_event(event, client, user_model) -> None:
    client.force_login(_head_captain(user_model))
    assert _url(event) in client.get(reverse("events:event_detail", args=[event.pk])).content.decode()
    assert reverse("events:event_edit", args=[event.pk]) not in client.get(_url(event)).content.decode()


def test_the_preview_shows_the_ticks_without_saving_them(event, questions, client, event_admin) -> None:
    client.force_login(event_admin)
    page = client.post(
        _url(event),
        {"fields": ["gender", "ftp", "wkg"]},
        headers={"HX-Request": "true", "HX-Target": "signup-message-preview"},
    ).content.decode()
    assert "<html" not in page
    assert "FTP 245 · W/kg 4.08" in page
    assert "gives away riders" in page
    event.refresh_from_db()
    assert event.signup_message_fields is None


def test_saving_and_going_back_to_the_usual_fields(event, questions, client, event_admin) -> None:
    client.force_login(event_admin)
    client.post(_url(event), {"action": "save", "fields": ["gender", "email", "all_questions", f"q{questions[0].pk}"]})
    event.refresh_from_db()
    assert event.signup_message_fields == ["gender", "all_questions"]
    client.post(_url(event), {"action": "save"})
    event.refresh_from_db()
    assert event.signup_message_fields == []  # nothing ticked is a choice, not the usual fields
    client.post(_url(event), {"action": "reset"})
    event.refresh_from_db()
    assert event.signup_message_fields is None


def test_a_test_posts_the_ticked_fields_and_pings_nobody(event, client, event_admin) -> None:
    client.force_login(event_admin)
    with patch(POST, return_value=ChannelPostResult(ok=True)) as post:
        page = client.post(
            _url(event),
            {"action": "test", "fields": ["gender"]},
            headers={"HX-Request": "true", "HX-Target": "signup-message-test"},
        ).content.decode()
    assert "Test sent to channel 1234567890." in page
    assert post.call_args.args[1].startswith("🧪 **Test: not a real signup**\n📝 **New signup — Ladder**")
    assert post.call_args.kwargs["allowed_user_ids"] == []
    with patch(POST, return_value=ChannelPostResult(ok=False, status_code=403, discord_code=50001)):
        page = client.post(_url(event), {"action": "test", "fields": ["gender"]}).content.decode()
    assert "The bot can&#x27;t see the signup notification channel." in page
    assert "Not saved yet" in page


def test_copying_matches_questions_by_their_wording(event, questions, client, event_admin) -> None:
    today = date.today()
    source = Event.objects.create(title="Last season", start_date=today, end_date=today)
    same = SignupQuestion.objects.create(event=source, label="favourite route", question_type="text")
    other = SignupQuestion.objects.create(event=source, label="Shoe size", question_type="text")
    _choose(source, "gender", f"q{same.pk}", f"q{other.pk}")
    client.force_login(event_admin)
    page = client.post(_url(event), {"action": "copy", "source": source.pk}, follow=True).content.decode()
    event.refresh_from_db()
    assert event.signup_message_fields == ["gender", f"q{questions[1].pk}"]
    assert "1 field was left out" in page


def test_a_head_captain_is_offered_only_their_own_events_to_copy(event, client, user_model) -> None:
    today = date.today()
    source = Event.objects.create(title="Secret event", start_date=today, end_date=today, visible=False)
    _choose(source, "gender")
    client.force_login(_head_captain(user_model))
    assert "Secret event" not in client.get(_url(event)).content.decode()
    client.post(_url(event), {"action": "copy", "source": source.pk})
    event.refresh_from_db()
    assert event.signup_message_fields is None


@pytest.mark.parametrize(
    ("public", "says"),
    [({"1234567890"}, "Everyone on the Discord server can read"), (set(), ""), (None, "Discord didn't answer")],
)
def test_it_warns_when_the_whole_server_can_read_the_channel(event, client, event_admin, public, says) -> None:
    client.force_login(event_admin)
    url = reverse("events:signup_message_channel", args=[event.pk])
    with patch(PUBLIC, return_value=public):
        page = client.get(url, headers={"HX-Request": "true", "HX-Target": "signup-message-channel"}).content.decode()
        assert client.get(url).status_code == 302
    assert says in page
    if not says:
        assert not page.strip()


def test_an_event_without_a_channel_says_nothing_is_sent(event, client, event_admin) -> None:
    event.signup_notification_channel_id = 0
    event.save(update_fields=["signup_notification_channel_id"])
    client.force_login(event_admin)
    page = client.get(_url(event)).content.decode()
    assert "No messages are being sent." in page
    assert "Send a test" not in page


def test_an_event_with_no_timezones_does_not_offer_one(event) -> None:
    event.timezone_options = []
    assert "timezone" not in signup_message.chosen_keys(event, active_questions(event))
