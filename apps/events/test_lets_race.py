"""``/lets_race``: which race a thread or a channel means, and what the message says about it."""

from datetime import UTC, datetime, timedelta

import pytest
from constance.test import override_config
from django.test import override_settings
from django.utils import timezone

from apps.events import series
from apps.events.models import AvailabilityGrid, AvailabilitySlotSelection, Event, Squad, StageCourse
from apps.events.test_race_series import (  # noqa: F401  # event, route, squad and stages are fixtures
    _member,
    _sheet,
    _when,
    event,
    route,
    squad,
    stages,
)
from conftest import _make_user

API_KEY = "test-bot-key"
GUILD = 123456789012345678
CHANNEL = 555  # the squad fixture's channel
THREAD = 700000000000000001
OTHER_THREAD = 700000000000000002
VOICE = 700000000000000003
MATCHED_VOICE = 700000000000000004
COURSE = "https://zwiftinsider.com/route/volcano-circuit/"


@pytest.fixture
def ana(user_model, squad):  # noqa: F811
    """Add a rider to the squad.

    Returns:
        The rider.

    """
    return _member(user_model, squad, "ana", discord_id="101")


@pytest.fixture
def weekly(squad):  # noqa: F811
    """Build a weekly availability sheet, as ladder squads use.

    Returns:
        The sheet.

    """
    today = datetime.now(UTC).date()
    return AvailabilityGrid.objects.create(
        squad=squad, title="Week 1", start_date=today, end_date=today + timedelta(days=30), slot_duration=30
    )


def _link(thread: int = THREAD) -> str:
    """Link to a Discord thread.

    Returns:
        The address.

    """
    return f"https://discord.com/channels/{GUILD}/{thread}"


def _race(grid, starts_at, *, thread_link="", **extra) -> AvailabilitySlotSelection:
    """Schedule a race, linked to the thread unless told otherwise.

    Returns:
        The race.

    """
    slot_date, slot_time = series.slot_key(starts_at)
    return AvailabilitySlotSelection.objects.create(
        grid=grid,
        slot_date=slot_date,
        slot_time=slot_time,
        thread_link=thread_link or _link(),
        **{"name": "Ladder", **extra},
    )


def _run(client, user, *, status=200, host="testserver", **params) -> dict:
    """Call the endpoint as the bot does.

    Returns:
        The answer.

    """
    with override_config(DBOT_AUTH_KEY=API_KEY, GUILD_ID=GUILD):
        response = client.get(
            "/api/dbot/lets_race",
            {"channel_id": str(THREAD), **params},
            HTTP_HOST=host,
            HTTP_X_API_KEY=API_KEY,
            HTTP_X_GUILD_ID=str(GUILD),
            HTTP_X_DISCORD_USER_ID=str(user.discord_id),
        )
    assert response.status_code == status, response.content
    return response.json()


@pytest.mark.django_db
def test_the_message_has_the_start_the_course_and_the_voice_channel(client, squad, weekly, ana) -> None:  # noqa: F811
    squad.audio_channel_id = VOICE
    squad.save()
    _race(weekly, _when(3), opponent="Team_X", course_url=COURSE)
    start = int(_when(3).timestamp())
    assert _run(client, ana, voice_channel_id=str(MATCHED_VOICE)) == {
        "status": "ready",
        "message": (
            "🚴 **Let's race! Ladder vs Team\\_X**\n"
            f"**Start:** <t:{start}:F> (<t:{start}:R>)\n"
            f"**Course:** <{COURSE}>\n"
            f"**Voice channel:** <#{VOICE}>"
        ),
    }


@pytest.mark.django_db
def test_what_is_missing_is_said(client, weekly, ana) -> None:
    _race(weekly, _when(3))
    message = _run(client, ana)["message"]
    assert "**Course:** not set" in message
    assert "**Voice channel:** not set" in message


@pytest.mark.django_db
def test_a_squad_with_no_voice_channel_gets_the_one_matched_by_name(client, weekly, ana) -> None:
    _race(weekly, _when(3))
    message = _run(client, ana, voice_channel_id=str(MATCHED_VOICE))["message"]
    assert f"**Voice channel:** <#{MATCHED_VOICE}>" in message


@pytest.mark.django_db
def test_the_sheets_course_is_used_when_the_race_has_none(client, weekly, ana) -> None:
    weekly.course_url = COURSE
    weekly.save()
    _race(weekly, _when(3))
    assert f"**Course:** <{COURSE}>" in _run(client, ana)["message"]


@pytest.mark.django_db
def test_a_thread_shared_by_races_means_the_one_on_now_or_next(client, weekly, ana) -> None:
    now = timezone.now()
    _race(weekly, now - timedelta(days=7), name="Last week")
    current = _race(weekly, now - timedelta(minutes=20), name="On now")
    following = _race(weekly, now + timedelta(days=7), name="Next week")
    assert "On now" in _run(client, ana)["message"]
    current.delete()
    assert "Next week" in _run(client, ana)["message"]
    following.delete()
    assert "Last week" in _run(client, ana)["message"]


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("link", "found"),
    [
        (_link(), True),
        (f"{_link()}/", True),
        (f"{_link()}/{OTHER_THREAD}", True),  # a message in the thread
        (_link(OTHER_THREAD), False),
        (f"{_link()}9", False),  # a longer id that starts the same
        (f"https://discord.com/channels/{THREAD}/{OTHER_THREAD}", False),  # the server, not the channel
    ],
)
def test_only_a_link_to_this_thread_counts(client, weekly, ana, link, found) -> None:
    _race(weekly, _when(3), thread_link=link)
    assert (_run(client, ana)["status"] == "ready") is found


@pytest.mark.django_db
def test_outside_a_race_thread_it_says_where_to_run_it(client, weekly, ana) -> None:
    answer = _run(client, ana)
    assert answer["status"] == "refused"
    assert "No race on the site is linked here" in answer["message"]


@pytest.mark.django_db
def test_only_team_members_may_ask(client, user_model, weekly) -> None:
    _race(weekly, _when(3))
    guest = _make_user(user_model, username="guest", discord_id="999")
    assert _run(client, guest)["status"] == "refused"


@pytest.mark.django_db
def test_ids_must_be_discord_ids(client, ana) -> None:
    _run(client, ana, status=400, channel_id="abc")
    _run(client, ana, status=400, voice_channel_id="<#1>")
    _run(client, ana, status=400, parent_channel_id="general")


@pytest.fixture
def sheet(squad, stages):  # noqa: F811
    """Publish the squad's stage times: the opener, the team time trial, and no climb.

    Returns:
        The series sheet.

    """
    return _sheet(squad, stages, [_when(11), _when(18), None])


def _title(answer: dict) -> str:
    """Read what a message is about.

    Returns:
        Its first line, without the decoration.

    """
    assert answer["status"] == "ready", answer
    return answer["message"].splitlines()[0].removeprefix("🚴 **Let's race! ").removesuffix("**")


@pytest.mark.django_db
@override_settings(
    RAILWAY_PRIVATE_DOMAIN="app.railway.internal",
    ALLOWED_HOSTS=["localhost", "app.example.com", "app.railway.internal"],
)
def test_a_series_squads_channel_gets_its_next_stage(client, squad, sheet, ana) -> None:  # noqa: F811
    squad.audio_channel_id = VOICE
    squad.save()
    start = int(_when(11).timestamp())
    answer = _run(client, ana, channel_id=str(CHANNEL), host="app.railway.internal:8080")
    assert answer == {
        "status": "ready",
        "message": (
            "🚴 **Let's race! A1 · Stage 1: Opener**\n"
            f"**Start:** <t:{start}:F> (<t:{start}:R>)\n"
            "**Format:** Points race\n"
            "**Course:** Volcano Circuit · 3 laps · 12.3 km\n"
            "<https://app.example.com/routes/r/volcano/>\n"
            f"**Voice channel:** <#{VOICE}>"
        ),
    }


@pytest.mark.django_db
def test_any_thread_in_the_channel_works_too(client, sheet, ana) -> None:
    assert _title(_run(client, ana, parent_channel_id=str(CHANNEL))) == "A1 · Stage 1: Opener"
    assert _run(client, ana, parent_channel_id=str(OTHER_THREAD))["status"] == "refused"


@pytest.mark.django_db
def test_the_course_is_the_option_the_squad_races(client, stages, route, sheet, ana) -> None:  # noqa: F811
    opener = stages[0]
    opener.courses.update(name="Long")
    short = StageCourse.objects.create(stage=opener, name="Short", route=route, laps=2, order=1)
    sheet.sheet_stages.filter(stage=opener).update(course=short)
    message = _run(client, ana, channel_id=str(CHANNEL))["message"]
    assert "**Course:** Short: Volcano Circuit · 2 laps · 8.2 km\n" in message


@pytest.mark.django_db
def test_a_stage_with_no_course_uses_the_link_on_its_race(client, stages, sheet, ana) -> None:  # noqa: F811
    sheet.sheet_stages.filter(stage=stages[0]).delete()
    message = _run(client, ana, channel_id=str(CHANNEL))["message"]
    assert "A1 · Stage 2: Team TT" in message
    assert "**Format:** Team time trial\n**Course:** not set\n" in message
    _race(sheet, _when(18), thread_link=_link(OTHER_THREAD), course_url=COURSE)
    assert f"**Course:** <{COURSE}>\n" in _run(client, ana, channel_id=str(CHANNEL))["message"]


@pytest.mark.django_db
def test_a_series_races_own_thread_shows_its_stage_even_when_another_is_next(client, sheet, ana) -> None:
    _race(sheet, _when(18))
    answer = _run(client, ana, parent_channel_id=str(CHANNEL))
    assert _title(answer) == "A1 · Stage 2: Team TT"
    assert "**Format:** Team time trial" in answer["message"]


@pytest.mark.django_db
def test_a_series_race_away_from_its_stage_is_shown_as_a_race(client, sheet, ana) -> None:
    _race(sheet, _when(12), name="Extra", course_url=COURSE)
    message = _run(client, ana, parent_channel_id=str(CHANNEL))["message"]
    assert "Let's race! Extra**" in message
    assert "Format" not in message


@pytest.mark.django_db
def test_a_finished_race_keeps_its_thread_but_not_the_channel(client, sheet, ana) -> None:
    """A link to a message in the squad's channel would otherwise hold the channel for good."""
    past = timezone.now() - timedelta(days=7)
    _race(sheet, past, name="Last week", thread_link=f"{_link()}/{OTHER_THREAD}")
    assert _title(_run(client, ana, parent_channel_id=str(CHANNEL))) == "Last week"
    Squad.objects.update(discord_channel_id=THREAD)
    assert _title(_run(client, ana)) == "A1 · Stage 1: Opener"


@pytest.mark.django_db
def test_the_stage_stays_while_it_is_raced_then_gives_way(client, squad, stages, ana) -> None:  # noqa: F811
    now = timezone.now()
    sheet = _sheet(squad, stages, [now - timedelta(minutes=30), _when(18), None])
    assert _title(_run(client, ana, channel_id=str(CHANNEL))) == "A1 · Stage 1: Opener"
    sheet.sheet_stages.filter(stage=stages[0]).update(starts_at=now - timedelta(hours=2))
    assert _title(_run(client, ana, channel_id=str(CHANNEL))) == "A1 · Stage 2: Team TT"


@pytest.mark.django_db
def test_stages_not_raced_are_skipped(client, stages, sheet, ana) -> None:  # noqa: F811
    sheet.sheet_stages.filter(stage=stages[0]).update(racing=False)
    assert _title(_run(client, ana, channel_id=str(CHANNEL))) == "A1 · Stage 2: Team TT"


@pytest.mark.django_db
@pytest.mark.parametrize(("state", "shown"), [("draft", False), ("published", True), ("closed", True)])
def test_only_times_riders_were_told_are_shown(client, sheet, ana, state, shown) -> None:
    AvailabilityGrid.objects.filter(pk=sheet.pk).update(status=state)
    answer = _run(client, ana, channel_id=str(CHANNEL))
    assert (answer["status"] == "ready") is shown
    if not shown:
        assert "no stage coming up" in answer["message"]


@pytest.mark.django_db
def test_in_a_shared_channel_your_own_squad_comes_first(client, user_model, event, stages, sheet, ana) -> None:  # noqa: F811
    other = Squad.objects.create(event=event, name="B1", discord_channel_id=CHANNEL)
    _sheet(other, stages, [_when(10), None, None])
    assert _title(_run(client, ana, channel_id=str(CHANNEL))) == "A1 · Stage 1: Opener"
    visitor = _make_user(user_model, username="visitor", permissions={"team_member": True}, discord_id="102")
    assert _title(_run(client, visitor, channel_id=str(CHANNEL))) == "B1 · Stage 1: Opener"


@pytest.mark.django_db
def test_a_weekly_squads_channel_still_needs_a_race_thread(client, event, sheet, ana) -> None:  # noqa: F811
    Event.objects.filter(pk=event.pk).update(availability_type=Event.AvailabilityType.WEEKLY)
    assert "No race on the site is linked here" in _run(client, ana, channel_id=str(CHANNEL))["message"]


@pytest.mark.django_db
def test_squads_without_a_channel_are_never_matched(client, sheet, ana) -> None:
    Squad.objects.update(discord_channel_id=0)
    assert _run(client, ana, channel_id="0")["status"] == "refused"
