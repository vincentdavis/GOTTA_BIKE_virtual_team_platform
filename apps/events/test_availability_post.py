"""``/availability``: the Discord post about a squad's next race, and its two buttons.

The post speaks to a whole channel, so most of this is about who may make it speak: who may
post, whose post pings the squad and how often, and whose press counts. The rest holds the
post to what the site knows, since it stays in the channel while answers and times change.
"""

from datetime import timedelta
from unittest.mock import patch

import pytest
from constance.test import override_config
from django.contrib.auth.models import AnonymousUser
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from apps.accounts.discord_service import ChannelPostResult
from apps.events import series
from apps.events.availability_post import CONFIRM_BUTTON_ID, build_post, confirm_availability, refresh_post
from apps.events.models import (
    AVAILABILITY_REPOST_COOLDOWN,
    AvailabilityGrid,
    AvailabilityPost,
    AvailabilityResponse,
    AvailabilitySlotSelection,
    Event,
    Squad,
    SquadMember,
)
from apps.events.test_race_series import (  # noqa: F401  # event, route, squad and stages are fixtures
    _answer,
    _member,
    _sheet,
    _times_post,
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
ROLE = 777000222
BOT = "900000000000000001"
SITE = "https://site.test/"
MODULE = "apps.events.availability_post"


class Discord:
    """Stands in for Discord: hands out message ids, and records what was posted and edited."""

    def __init__(self):
        """Start with nothing posted, and everything working."""
        self.posts: list[dict] = []
        self.edits: list[dict] = []
        self.post_result: ChannelPostResult | None = None
        self.edit_result = ChannelPostResult(ok=True, status_code=200)

    def post(self, channel_id, message, **kwargs) -> ChannelPostResult:
        """Record a post.

        Returns:
            ``post_result`` when set, else a posted message with the next id.

        """
        self.posts.append({"channel_id": channel_id, "message": message, **kwargs})
        return self.post_result or ChannelPostResult(ok=True, status_code=200, message_id=str(9000 + len(self.posts)))

    def edit(self, channel_id, message_id, **kwargs) -> ChannelPostResult:
        """Record an edit.

        Returns:
            ``edit_result``.

        """
        self.edits.append({"channel_id": channel_id, "message_id": message_id, **kwargs})
        return self.edit_result


@pytest.fixture
def discord():
    """Replace Discord for the test.

    Yields:
        The recorder.

    """
    fake = Discord()
    with (
        patch(f"{MODULE}.post_discord_channel_message", fake.post),
        patch(f"{MODULE}.edit_discord_channel_message", fake.edit),
        patch(f"{MODULE}.get_bot_user_id", return_value=BOT),
        override_config(DBOT_AUTH_KEY=API_KEY, GUILD_ID=GUILD),
    ):
        yield fake


@pytest.fixture
def ana(user_model, squad):  # noqa: F811
    """Add a rider to the squad.

    Returns:
        The rider.

    """
    return _member(user_model, squad, "ana", first_name="Ana", last_name="Silva", discord_id="101")


@pytest.fixture
def captain(user_model, squad):  # noqa: F811
    """Give the squad a role to ping and a captain, who is not one of its riders.

    Returns:
        The captain.

    """
    squad.team_discord_role = ROLE
    squad.save()
    user = _make_user(user_model, username="cap", permissions={"team_member": True}, discord_id="102")
    squad.captains.add(user)
    return user


@pytest.fixture
def sheet(squad, stages):  # noqa: F811
    """Publish the squad's stage times.

    Returns:
        The series sheet.

    """
    return _sheet(squad, stages, [_when(11), _when(18), _when(25)])


def _call(client, path, user, *, host="testserver", **body) -> dict:
    """Call the bot API as a Discord user.

    Returns:
        The answer.

    """
    response = client.post(
        f"/api/dbot/{path}",
        body,
        content_type="application/json",
        HTTP_X_API_KEY=API_KEY,
        HTTP_X_GUILD_ID=str(GUILD),
        HTTP_X_DISCORD_USER_ID=str(user.discord_id),
        HTTP_HOST=host,
    )
    assert response.status_code == 200, response.content
    return response.json()


def _command(client, user, *, channel=CHANNEL, bot=BOT, **body) -> dict:
    """Run ``/availability``.

    Returns:
        The answer.

    """
    return _call(client, "availability", user, channel_id=str(channel), bot_user_id=bot, **body)


def _press(client, user, message_id=9001) -> dict:
    """Press "Mine is right".

    Returns:
        The answer.

    """
    return _call(client, "availability/confirm", user, message_id=str(message_id))


def _fields(embeds) -> dict[str, str]:
    """Read a post's groups.

    Returns:
        ``{heading: names}``.

    """
    return {entry["name"]: entry["value"] for entry in embeds[0]["fields"]}


def _draw(sheet, stage, posted_at=None):
    """Draw a post from what is stored now.

    Returns:
        ``(embeds, components)``.

    """
    fresh = AvailabilityGrid.objects.select_related("squad__event").get(pk=sheet.pk)
    return build_post(fresh, stage, posted_at=posted_at or timezone.now(), site_url=SITE)


# --- What the post says -----------------------------------------------------------------------


@pytest.mark.django_db
def test_the_post_is_about_the_next_race_with_everyones_answer(
    client, discord, user_model, squad, stages, sheet, ana  # noqa: F811
) -> None:
    bo = _member(user_model, squad, "bo", first_name="Bo", last_name="Lund")
    _member(user_model, squad, "cy", first_name="Cy", last_name="Moss")
    _answer(sheet, ana, stages[0], "available", note="only if I'm back in time")
    _answer(sheet, bo, stages[0], "maybe")

    answer = _command(client, ana)

    assert answer["status"] == "posted"
    assert f"https://discord.com/channels/{GUILD}/{CHANNEL}/9001" in answer["message"]
    [post] = discord.posts
    [embed] = post["embeds"]
    assert post["channel_id"] == CHANNEL
    assert embed["title"] == "A1 · Stage 1: Opener"
    assert f"<t:{int(_when(11).timestamp())}:F>" in embed["description"]
    assert "Volcano Circuit · 3 laps · 12.3 km" in embed["description"]
    assert "**Tight:** 1 available, at least 2 needed" in embed["description"]
    assert _fields([embed]) == {"Available (1)": "Ana Silva", "Maybe (1)": "Bo Lund", "Still to answer (1)": "Cy Moss"}
    assert "back in time" not in str(post), "a rider's note is for captains only"


@pytest.mark.django_db
def test_change_mine_opens_the_riders_answer_page(client, discord, squad, sheet, ana) -> None:  # noqa: F811
    _command(client, ana)
    [row] = discord.posts[0]["components"]
    confirm, change = row["components"]
    path = reverse("events:availability_respond", args=[squad.event_id, squad.pk, sheet.pk])
    assert confirm["custom_id"] == CONFIRM_BUTTON_ID
    assert change["url"] == f"http://testserver{path}"


@pytest.mark.django_db
@override_settings(
    RAILWAY_PRIVATE_DOMAIN="app.railway.internal",
    ALLOWED_HOSTS=["localhost", "app.example.com", "app.railway.internal"],
)
def test_the_link_is_public_when_the_bot_calls_over_the_private_network(client, discord, sheet, ana) -> None:
    answer = _command(client, ana, host="app.railway.internal:8080")
    assert answer["status"] == "posted"
    [row] = discord.posts[0]["components"]
    assert row["components"][1]["url"].startswith("https://app.example.com/events/")
    assert AvailabilityPost.objects.get().site_url == "https://app.example.com/"


@pytest.mark.django_db
def test_a_moved_race_puts_its_riders_back_to_still_to_answer(squad, stages, sheet, ana) -> None:  # noqa: F811
    _answer(sheet, ana, stages[0], "available", at=_when(10))
    embeds, _ = _draw(sheet, stages[0])
    assert _fields(embeds) == {"Still to answer (1)": "Ana Silva (answered for the old time)"}


@pytest.mark.django_db
def test_a_rider_in_the_lineup_who_says_no_is_flagged(squad, stages, sheet, ana, captain) -> None:  # noqa: F811
    slot_date, slot_time = series.slot_key(_when(11))
    race = AvailabilitySlotSelection.objects.create(
        grid=sheet, name="Stage 1", slot_date=slot_date, slot_time=slot_time, created_by=captain
    )
    race.selected_users.add(ana)
    flag = "⚠️ In the lineup, but answered No"
    _answer(sheet, ana, stages[0], "maybe")
    assert flag not in _fields(_draw(sheet, stages[0])[0])
    _answer(sheet, ana, stages[0], "no")
    assert _fields(_draw(sheet, stages[0])[0])[flag] == "Ana Silva"


@pytest.mark.django_db
def test_names_cannot_style_or_overflow_the_post(user_model, squad, stages, sheet) -> None:  # noqa: F811
    for number in range(60):
        _member(user_model, squad, f"rider{number}", first_name="*Bold*", last_name=f"[x](http://e.test) {number:02}")
    embeds, _ = _draw(sheet, stages[0])
    names = _fields(embeds)["Still to answer (60)"]
    assert len(names) <= 1024
    assert names.splitlines()[0].startswith(r"\*Bold\* \[x\]")
    shown = len(names.splitlines()) - 1
    assert names.splitlines()[-1] == f"and {60 - shown} more"


@pytest.mark.django_db
@pytest.mark.parametrize("change", ["started", "closed", "not racing"])
def test_the_buttons_go_once_the_race_cannot_be_answered(squad, stages, sheet, change) -> None:  # noqa: F811
    if change == "closed":
        AvailabilityGrid.objects.filter(pk=sheet.pk).update(status=AvailabilityGrid.Status.CLOSED)
    elif change == "started":
        sheet.sheet_stages.filter(stage=stages[0]).update(starts_at=timezone.now() - timedelta(minutes=1))
    else:
        sheet.sheet_stages.filter(stage=stages[0]).update(racing=False, starts_at=None)
    embeds, components = _draw(sheet, stages[0])
    assert components == []
    said = {"started": "has started", "closed": "Answers are closed", "not racing": "isn't racing"}[change]
    assert said in embeds[0]["description"]


# --- Which squad, and who may post ------------------------------------------------------------


@pytest.mark.django_db
def test_a_race_that_has_started_is_passed_over(client, discord, stages, sheet, ana) -> None:  # noqa: F811
    sheet.sheet_stages.filter(stage=stages[0]).update(starts_at=timezone.now() - timedelta(minutes=1))
    _command(client, ana)
    assert discord.posts[0]["embeds"][0]["title"] == "A1 · Stage 2: Team TT"


@pytest.mark.django_db
def test_someone_outside_the_squad_cannot_post_in_its_channel(client, discord, user_model, sheet) -> None:
    other = _make_user(user_model, username="other", permissions={"team_member": True}, discord_id="103")
    answer = _command(client, other)
    assert answer["status"] == "refused"
    assert "need to be in the squad" in answer["message"]
    assert discord.posts == []


@pytest.mark.django_db
def test_a_discord_account_without_a_team_account_is_refused(client, discord, user_model, sheet, ana) -> None:
    outsider = _make_user(user_model, username="outsider", permissions={}, discord_id="104")
    stranger = AnonymousUser()
    stranger.discord_id = "105"
    for user in (outsider, stranger):
        assert "team account" in _command(client, user)["message"]
        assert "team account" in _press(client, user)["message"]
    assert discord.posts == []


@pytest.mark.django_db
def test_from_another_channel_it_posts_in_the_riders_own_squad_channel(client, discord, sheet, ana) -> None:
    assert _command(client, ana, channel=999)["status"] == "posted"
    assert discord.posts[0]["channel_id"] == CHANNEL


@pytest.mark.django_db
def test_two_squads_in_one_channel_are_offered_and_the_pick_is_posted(
    client, discord, squad, stages, sheet, ana  # noqa: F811
) -> None:
    second = Squad.objects.create(event=squad.event, name="B1", discord_channel_id=CHANNEL)
    SquadMember.objects.create(squad=second, user=ana, status=SquadMember.Status.MEMBER)
    _sheet(second, stages, [_when(9), None, None])

    answer = _command(client, ana)
    assert answer["status"] == "choose"
    assert [option["label"] for option in answer["squads"]] == ["B1 · Winter Series", "A1 · Winter Series"]
    assert discord.posts == []

    assert _command(client, ana, squad_id=squad.pk)["status"] == "posted"
    assert discord.posts[0]["embeds"][0]["title"].startswith("A1 ·")


@pytest.mark.django_db
def test_picking_a_squad_gives_no_way_into_someone_elses(client, discord, user_model, squad, sheet) -> None:  # noqa: F811
    other = _make_user(user_model, username="other", permissions={"team_member": True}, discord_id="103")
    assert _command(client, other, squad_id=squad.pk)["status"] == "refused"
    assert discord.posts == []


@pytest.mark.django_db
@pytest.mark.parametrize(("kind", "said"), [("weekly", "only works for race series"), ("draft", "no upcoming race")])
def test_with_nothing_to_ask_about_it_says_why(client, discord, squad, stages, ana, kind, said) -> None:  # noqa: F811
    if kind == "weekly":
        Event.objects.filter(pk=squad.event_id).update(availability_type=Event.AvailabilityType.WEEKLY)
    else:
        _sheet(squad, stages, [_when(11), None, None], status=AvailabilityGrid.Status.DRAFT)
    answer = _command(client, ana)
    assert answer["status"] == "refused"
    assert said in answer["message"]


@pytest.mark.django_db
def test_a_site_that_posts_as_another_bot_is_refused(client, discord, sheet, ana) -> None:
    answer = _command(client, ana, bot="900000000000000002")
    assert "different bot account" in answer["message"]
    assert discord.posts == []


# --- Who gets pinged --------------------------------------------------------------------------


@pytest.mark.django_db
def test_only_a_leaders_post_pings_the_squad(client, discord, sheet, ana, captain) -> None:
    _command(client, ana)
    assert discord.posts[0]["allowed_role_ids"] == []
    assert "<@&" not in discord.posts[0]["message"]

    answer = _command(client, captain)
    assert "pinged the squad" in answer["message"]
    assert discord.posts[1]["allowed_role_ids"] == [str(ROLE)]
    assert f"<@&{ROLE}>" in discord.posts[1]["message"]


@pytest.mark.django_db
def test_the_squad_is_not_pinged_twice_within_the_wait(client, discord, sheet, captain) -> None:
    _command(client, captain)
    answer = _command(client, captain)
    assert answer["status"] == "existing"
    assert "/9001" in answer["message"]
    assert "ping it again in 30 minutes" in answer["message"]
    assert len(discord.posts) == 1

    # The site's Re-Post button shares the wait, and this leader's post then goes up quietly.
    AvailabilityPost.objects.all().delete()
    assert _command(client, captain)["status"] == "posted"
    assert discord.posts[1]["allowed_role_ids"] == []


@pytest.mark.django_db
def test_a_post_that_failed_does_not_start_the_wait(client, discord, sheet, captain) -> None:
    discord.post_result = ChannelPostResult(ok=False, status_code=403, discord_code=50013)
    answer = _command(client, captain)
    assert answer["status"] == "refused"
    assert "isn't allowed to post" in answer["message"]
    sheet.refresh_from_db()
    assert sheet.last_notified_at is None
    assert not AvailabilityPost.objects.exists()


@pytest.mark.django_db
def test_a_newer_post_takes_the_buttons_off_the_old_one(client, discord, sheet, ana) -> None:
    _command(client, ana)
    AvailabilityPost.objects.update(posted_at=timezone.now() - AVAILABILITY_REPOST_COOLDOWN)
    assert _command(client, ana)["status"] == "posted"
    [retired] = discord.edits
    assert (retired["message_id"], retired["components"]) == (9001, [])
    assert "/9002" in retired["content"]
    assert AvailabilityPost.objects.get().message_id == 9002
    assert "out of date" in _press(client, ana, 9001)["message"]


@pytest.mark.django_db
def test_a_post_deleted_in_discord_is_replaced(client, discord, sheet, ana) -> None:
    _command(client, ana)
    discord.edit_result = ChannelPostResult(ok=False, status_code=404, discord_code=10008)
    assert _command(client, ana)["status"] == "posted"
    assert len(discord.posts) == 2


# --- "Mine is right" --------------------------------------------------------------------------


@pytest.mark.django_db
def test_confirming_ticks_the_rider_and_changes_no_answer(client, discord, stages, sheet, ana) -> None:  # noqa: F811
    _answer(sheet, ana, stages[0], "maybe", note="late shift")
    before = AvailabilityResponse.objects.get(grid=sheet, user=ana)
    _command(client, ana)
    assert "0 of 1" in discord.posts[0]["embeds"][0]["footer"]["text"]

    answer = _press(client, ana)

    assert answer["status"] == "confirmed"
    assert "still **Maybe**" in answer["message"]
    assert "Other stages still need your answer" in answer["message"]
    after = AvailabilityResponse.objects.get(grid=sheet, user=ana)
    assert (after.stage_answers, after.updated_at) == (before.stage_answers, before.updated_at)
    [edit] = discord.edits
    assert _fields(edit["embeds"]) == {"Maybe (1)": "✅ Ana Silva"}
    assert "1 of 1" in edit["embeds"][0]["footer"]["text"]
    assert edit["components"], "the buttons stay for the others"


@pytest.mark.django_db
def test_a_tick_is_only_for_checking_since_the_post(stages, sheet, ana) -> None:  # noqa: F811
    _answer(sheet, ana, stages[0], "available")
    now = timezone.now()
    AvailabilityResponse.objects.update(checked_at=now - timedelta(minutes=5))
    assert _fields(_draw(sheet, stages[0], posted_at=now)[0]) == {"Available (1)": "Ana Silva"}
    older = now - timedelta(minutes=10)
    assert _fields(_draw(sheet, stages[0], posted_at=older)[0]) == {"Available (1)": "✅ Ana Silva"}


@pytest.mark.django_db
@pytest.mark.parametrize(("answered_for", "said"), [(None, "haven't answered"), (10, "after you answered")])
def test_there_must_be_an_answer_for_this_time_to_confirm(
    client, discord, stages, sheet, ana, answered_for, said  # noqa: F811
) -> None:
    if answered_for:
        _answer(sheet, ana, stages[0], "available", at=_when(answered_for))
    _command(client, ana)
    answer = _press(client, ana)
    assert answer["status"] == "refused"
    assert said in answer["message"]
    assert "Change mine" in answer["message"]
    assert not AvailabilityResponse.objects.filter(checked_at__isnull=False).exists()


@pytest.mark.django_db
def test_only_the_squads_riders_can_confirm(client, discord, stages, sheet, ana, captain) -> None:  # noqa: F811
    _answer(sheet, captain, stages[0], "available")  # left over from when they rode with the squad
    _command(client, ana)
    assert "Only riders in A1" in _press(client, captain)["message"]


@pytest.mark.django_db
@pytest.mark.parametrize("where", ["event", "sheet"])
def test_race_verified_is_required_where_the_site_requires_it(
    client, discord, squad, stages, sheet, ana, where  # noqa: F811
) -> None:
    _answer(sheet, ana, stages[0], "available")
    target = squad.event if where == "event" else sheet
    type(target).objects.filter(pk=target.pk).update(require_race_verified_availability=True)
    _command(client, ana)
    assert "Race Verified" in _press(client, ana)["message"]
    type(ana).objects.filter(pk=ana.pk).update(is_race_ready=True)
    assert _press(client, ana)["status"] == "confirmed"


@pytest.mark.django_db
def test_a_press_after_the_start_saves_nothing_and_closes_the_post(
    client, discord, stages, sheet, ana  # noqa: F811
) -> None:
    _answer(sheet, ana, stages[0], "available")
    _command(client, ana)
    sheet.sheet_stages.filter(stage=stages[0]).update(starts_at=timezone.now() - timedelta(minutes=1))
    assert _press(client, ana)["status"] == "refused"
    assert discord.edits[-1]["components"] == []
    assert not AvailabilityResponse.objects.filter(checked_at__isnull=False).exists()


# --- Keeping the post true to the site --------------------------------------------------------


@pytest.mark.django_db
def test_answering_on_the_site_updates_the_post(client, discord, squad, stages, sheet, ana) -> None:  # noqa: F811
    _command(client, ana)
    client.force_login(ana)
    url = reverse("events:availability_respond", args=[squad.event_id, squad.pk, sheet.pk])
    with patch("apps.events.tasks.refresh_availability_post") as task:
        client.post(url, {f"answer_{stage.pk}": "no" for stage in stages})
    task.enqueue.assert_called_once_with(str(sheet.pk))
    assert refresh_post(sheet.pk) == "updated"
    assert _fields(discord.edits[-1]["embeds"]) == {"No (1)": "✅ Ana Silva"}


@pytest.mark.django_db
def test_closing_the_sheet_and_picking_the_lineup_update_the_post(
    client, discord, squad, sheet, ana, captain  # noqa: F811
) -> None:
    _command(client, ana)
    client.force_login(captain)
    slot_date, slot_time = series.slot_key(_when(11))
    args = [squad.event_id, squad.pk, sheet.pk]
    with patch("apps.events.tasks.refresh_availability_post") as task:
        saved = client.post(
            reverse("events:slot_selection_create", args=args),
            {"name": "Stage 1", "slot_date": slot_date.isoformat(), "slot_time": slot_time, "selected_users": [ana.pk]},
        )
        assert (saved.status_code, task.enqueue.call_count) == (200, 1)
        client.post(reverse("events:availability_status", args=args), {"status": "closed"})
        assert task.enqueue.call_count == 2


@pytest.mark.django_db
def test_moving_the_race_updates_the_post(client, discord, squad, stages, sheet, ana, captain) -> None:  # noqa: F811
    _answer(sheet, ana, stages[0], "available")
    _command(client, ana)
    client.force_login(captain)
    moved = _when(12)
    times = [(moved.date(), "19:30"), (_when(18).date(), "19:30"), (_when(25).date(), "19:30")]
    with patch("apps.events.tasks.refresh_availability_post") as task:
        client.post(reverse("events:series_sheet", args=[squad.event_id, squad.pk]), _times_post(stages, times, "UTC"))
    task.enqueue.assert_called_once_with(str(sheet.pk))
    refresh_post(sheet.pk)
    [embed] = discord.edits[-1]["embeds"]
    assert f"<t:{int(moved.timestamp())}:F>" in embed["description"]
    assert "Still to answer (1)" in _fields([embed])


@pytest.mark.django_db
def test_a_sheet_without_a_post_queues_nothing(client, discord, squad, stages, sheet, ana) -> None:  # noqa: F811
    client.force_login(ana)
    url = reverse("events:availability_respond", args=[squad.event_id, squad.pk, sheet.pk])
    with patch("apps.events.tasks.refresh_availability_post") as task:
        client.post(url, {f"answer_{stage.pk}": "no" for stage in stages})
    task.enqueue.assert_not_called()
    assert refresh_post(sheet.pk) == "none"


@pytest.mark.django_db
def test_an_unknown_message_is_refused(discord, ana) -> None:
    assert confirm_availability(ana, 1234).status == "refused"


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("path", "body"), [("availability", {"channel_id": "abc"}), ("availability/confirm", {"message_id": "1 OR 1"})]
)
def test_ids_must_be_discord_ids(client, discord, ana, path, body) -> None:
    response = client.post(
        f"/api/dbot/{path}",
        body,
        content_type="application/json",
        HTTP_X_API_KEY=API_KEY,
        HTTP_X_GUILD_ID=str(GUILD),
        HTTP_X_DISCORD_USER_ID=ana.discord_id,
    )
    assert response.status_code == 400
