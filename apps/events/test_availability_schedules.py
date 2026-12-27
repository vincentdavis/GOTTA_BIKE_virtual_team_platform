"""Squads' weekly posting schedules: a sheet made, posted, reminded about and closed on time.

The clock is passed in, so every test says exactly when "now" is. The squad posts on Fridays at
18:00 London time, for the week starting seven days later, reminds on days 2 and 4 (Sunday and
Tuesday) and closes on day 6 (Thursday). London is on GMT in November, so local and UTC agree.
"""

import re
from datetime import UTC, date, datetime, timedelta
from unittest.mock import patch

import pytest
from django.urls import reverse
from django.utils import timezone

from apps.accounts.discord_service import ChannelPostResult
from apps.accounts.models import GuildMember
from apps.events import availability_schedules
from apps.events.availability_schedules import run_schedule, run_schedules, upcoming
from apps.events.models import (
    AvailabilityGrid,
    AvailabilityGridTemplate,
    AvailabilityResponse,
    AvailabilitySchedule,
    Event,
    Squad,
    SquadMember,
)

POSTED = ChannelPostResult(ok=True, status_code=200)
FAILED = ChannelPostResult(ok=False, status_code=500)
CHANNEL, ROLE = 111, 222

FRIDAY = date(2026, 11, 20)


def at(day: date, hour: int, minute: int = 0) -> datetime:
    """Build a UTC time on a day.

    Returns:
        The time.

    """
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=UTC)


def _post():
    return patch("apps.events.views.post_discord_channel_message", return_value=POSTED)


@pytest.fixture
def event(db) -> Event:
    """Build a league that runs into the new year.

    Returns:
        The event.

    """
    return Event.objects.create(title="Ladder", start_date=date(2026, 11, 1), end_date=date(2027, 1, 31), visible=True)


@pytest.fixture
def squad(event) -> Squad:
    """Build a squad with a channel and a role.

    Returns:
        The squad.

    """
    return Squad.objects.create(event=event, name="Alpha", discord_channel_id=CHANNEL, team_discord_role=ROLE)


@pytest.fixture
def template(squad) -> AvailabilityGridTemplate:
    """Build the squad's evening template: 19:00-21:00 London, hour slots, a week long.

    Returns:
        The template.

    """
    return AvailabilityGridTemplate.objects.create(
        squad=squad,
        name="Evenings",
        start_time="19:00",
        end_time="21:00",
        grid_timezone="Europe/London",
        slot_duration=60,
        default_length_days=7,
        max_races_question=True,
    )


@pytest.fixture
def schedule(squad, template) -> AvailabilitySchedule:
    """Build the squad's schedule, saved the day before its first post.

    Returns:
        The schedule.

    """
    return AvailabilitySchedule.objects.create(
        squad=squad,
        template=template,
        weekday=4,
        post_time="18:00",
        schedule_timezone="Europe/London",
        starts_after_days=7,
        reminder_days=[2, 4],
        close_after_days=6,
        not_before=at(FRIDAY - timedelta(days=1), 9),
        base_url="https://app.example.test/",
    )


def _rider(user_model, name: str, squad: Squad, *, discord_id: str = "") -> object:
    user = user_model.objects.create_user(
        username=name, email=f"{name}@example.test", first_name=name.title(), discord_id=discord_id
    )
    SquadMember.objects.create(squad=squad, user=user, status=SquadMember.Status.MEMBER)
    return user


def _fresh(schedule: AvailabilitySchedule) -> AvailabilitySchedule:
    return AvailabilitySchedule.objects.select_related("squad__event", "template").get(pk=schedule.pk)


# -- Posting -----------------------------------------------------------------------------------


@pytest.mark.django_db
def test_the_weeks_sheet_is_made_published_and_posted_once(schedule):
    with _post() as send:
        run_schedules(at(FRIDAY, 18, 5))
        run_schedules(at(FRIDAY, 18, 15))

    grid = AvailabilityGrid.objects.get()
    assert grid.schedule == schedule
    assert grid.scheduled_for == FRIDAY
    assert grid.status == AvailabilityGrid.Status.PUBLISHED
    assert (grid.start_date, grid.end_date) == (date(2026, 11, 27), date(2026, 12, 3))
    assert (grid.start_time, grid.end_time, grid.slot_duration) == ("19:00", "21:00", 60)
    assert grid.max_races_question
    assert grid.created_by is None

    send.assert_called_once()
    channel, body = send.call_args.args
    assert channel == CHANNEL
    assert "**New Availability Requested**" in body
    assert f"https://app.example.test/events/{schedule.squad.event_id}/squads/{schedule.squad_id}/availability/" in body
    assert f"<@&{ROLE}>" in body
    assert send.call_args.kwargs["allowed_role_ids"] == [str(ROLE)]
    assert "Published" in _fresh(schedule).last_note


@pytest.mark.django_db
def test_nothing_is_posted_before_the_time(schedule):
    with _post() as send:
        run_schedules(at(FRIDAY, 17, 55))

    assert not AvailabilityGrid.objects.exists()
    send.assert_not_called()


@pytest.mark.django_db
def test_a_post_missed_by_more_than_half_a_day_is_dropped(schedule):
    with _post() as send:
        run_schedules(at(FRIDAY, 18) + availability_schedules.CATCH_UP + timedelta(minutes=1))

    assert not AvailabilityGrid.objects.exists()
    send.assert_not_called()


@pytest.mark.django_db
def test_a_schedule_saved_after_this_weeks_time_waits_for_next_week(schedule):
    schedule.not_before = at(FRIDAY, 18, 30)
    schedule.save()

    with _post() as send:
        run_schedules(at(FRIDAY, 18, 40))
    assert not AvailabilityGrid.objects.exists()
    send.assert_not_called()

    with _post():
        run_schedules(at(FRIDAY + timedelta(days=7), 18, 5))
    assert AvailabilityGrid.objects.get().scheduled_for == FRIDAY + timedelta(days=7)


@pytest.mark.django_db
def test_a_skipped_week_makes_no_sheet(schedule):
    schedule.skip_date = FRIDAY
    schedule.save()

    with _post() as send:
        run_schedules(at(FRIDAY, 18, 5))

    assert not AvailabilityGrid.objects.exists()
    send.assert_not_called()
    assert _fresh(schedule).last_note == "Skipped the Fri 20 Nov sheet, as asked."


def _by_hand(
    squad: Squad,
    title: str,
    first: date,
    *,
    days: int = 7,
    start_time: str = "19:00",
    tz: str = "UTC",
    status: str = AvailabilityGrid.Status.PUBLISHED,
) -> AvailabilityGrid:
    return AvailabilityGrid.objects.create(
        squad=squad,
        title=title,
        start_date=first,
        end_date=first + timedelta(days=days - 1),
        start_time=start_time,
        end_time="21:00",
        slot_duration=60,
        grid_timezone=tz,
        status=status,
    )


@pytest.mark.django_db
def test_a_week_that_already_has_a_sheet_starting_the_same_day_is_skipped(schedule, squad):
    by_hand = _by_hand(squad, "Captain's own", date(2026, 11, 27))

    with _post() as send:
        run_schedules(at(FRIDAY, 18, 5))

    assert list(AvailabilityGrid.objects.all()) == [by_hand]
    send.assert_not_called()
    assert _fresh(schedule).last_note == (
        'Skipped the Fri 20 Nov sheet: the squad already has "Captain\'s own" starting Fri 27 Nov.'
    )


@pytest.mark.django_db
def test_a_sheet_starting_the_same_local_day_is_a_duplicate_whatever_its_utc_date(schedule, squad):
    """20:00 on Friday 27 Nov in Los Angeles is 04:00 on Saturday 28 Nov UTC."""
    _by_hand(squad, "West coast week", date(2026, 11, 28), start_time="04:00", tz="America/Los_Angeles")

    with _post() as send:
        run_schedules(at(FRIDAY, 18, 5))

    assert not AvailabilityGrid.objects.filter(schedule=schedule).exists()
    send.assert_not_called()


@pytest.mark.django_db
def test_a_sheet_sharing_only_some_days_does_not_stop_the_post(schedule, squad):
    """The squad's own Monday-to-Sunday week beside the schedule's Friday-to-Thursday one."""
    _by_hand(squad, "Mon to Sun", date(2026, 11, 30))

    with _post() as send:
        run_schedules(at(FRIDAY, 18, 5))

    grid = AvailabilityGrid.objects.get(schedule=schedule)
    assert grid.start_date == date(2026, 11, 27)
    send.assert_called_once()
    assert _fresh(schedule).last_note.endswith('It shares days with "Mon to Sun".')


@pytest.mark.django_db
def test_the_skip_note_keeps_naming_the_sheet_that_was_there_first(schedule, squad):
    """A sheet made after the skip, while the post is still being retried, doesn't take the blame."""
    _by_hand(squad, "First", date(2026, 11, 27))
    with _post():
        run_schedules(at(FRIDAY, 18, 5))
    _by_hand(squad, "Made later", date(2026, 11, 27))
    with _post():
        run_schedules(at(FRIDAY, 22))

    assert '"First"' in _fresh(schedule).last_note


@pytest.mark.django_db
def test_a_draft_in_the_way_is_named_as_one_and_the_captains_are_told_once(schedule, squad, captain):
    draft = _by_hand(squad, "All slots", date(2026, 11, 27), status=AvailabilityGrid.Status.DRAFT)
    captain.discord_id = "9001"
    captain.save()

    with _post() as send, patch("apps.accounts.discord_service.send_discord_dm", return_value=True) as dm:
        run_schedules(at(FRIDAY, 18, 5))
        note = _fresh(schedule).last_note
        # Another note in between must not make the next run tell them again.
        AvailabilitySchedule.objects.update(last_note="Reminded 2 riders.")
        run_schedules(at(FRIDAY, 18, 15))

    assert list(AvailabilityGrid.objects.all()) == [draft]
    send.assert_not_called()
    assert note == (
        'Skipped the Fri 20 Nov sheet: the squad already has "All slots" starting Fri 27 Nov, '
        "but it's still a draft, so riders can't see it. Publish it so they can answer."
    )
    dm.assert_called_once()
    assert dm.call_args.args[0] == "9001"
    assert "still a draft" in dm.call_args.args[1]
    assert dm.call_args.args[1].endswith(
        f"Publish it here: https://app.example.test/events/{squad.event_id}/squads/{squad.pk}/availability/"
    )


@pytest.mark.django_db
def test_a_draft_beside_a_published_sheet_worries_nobody(schedule, squad, captain):
    """Riders have the published one to answer, even though the draft is older."""
    _by_hand(squad, "Old draft", date(2026, 11, 27), status=AvailabilityGrid.Status.DRAFT)
    _by_hand(squad, "Open", date(2026, 11, 27))
    captain.discord_id = "9001"
    captain.save()

    with _post(), patch("apps.accounts.discord_service.send_discord_dm", return_value=True) as dm:
        run_schedules(at(FRIDAY, 18, 5))

    dm.assert_not_called()
    assert _fresh(schedule).last_note.endswith('already has "Open" starting Fri 27 Nov.')


@pytest.mark.django_db
def test_a_sheet_ending_the_day_before_is_not_a_clash(schedule, squad):
    AvailabilityGrid.objects.create(
        squad=squad,
        start_date=date(2026, 11, 20),
        end_date=date(2026, 11, 26),
        start_time="19:00",
        end_time="21:00",
        slot_duration=60,
    )

    with _post():
        run_schedules(at(FRIDAY, 18, 5))

    assert AvailabilityGrid.objects.filter(schedule=schedule).count() == 1


@pytest.mark.django_db
def test_draft_mode_makes_a_draft_and_dms_the_captains(schedule, squad, user_model):
    schedule.publish_mode = AvailabilitySchedule.PublishMode.DRAFT
    schedule.save()
    captain = user_model.objects.create_user(username="cap", email="cap@example.test", discord_id="9001")
    squad.captains.add(captain)

    with _post() as send, patch("apps.accounts.discord_service.send_discord_dm", return_value=True) as dm:
        run_schedules(at(FRIDAY, 18, 5))

    grid = AvailabilityGrid.objects.get()
    assert grid.status == AvailabilityGrid.Status.DRAFT
    send.assert_not_called()
    dm.assert_called_once()
    assert dm.call_args.args[0] == "9001"
    assert f"https://app.example.test/events/{squad.event_id}/squads/{squad.pk}/availability/" in dm.call_args.args[1]


@pytest.mark.django_db
def test_a_schedule_with_its_template_deleted_says_so(schedule, template):
    template.delete()

    with _post() as send:
        run_schedules(at(FRIDAY, 18, 5))

    send.assert_not_called()
    assert "template has been deleted" in _fresh(schedule).last_note


@pytest.mark.django_db
def test_a_paused_schedule_does_nothing(schedule):
    schedule.active = False
    schedule.save()

    with _post() as send:
        run_schedules(at(FRIDAY, 18, 5))

    assert not AvailabilityGrid.objects.exists()
    send.assert_not_called()


# -- Reminders and closing -------------------------------------------------------------------


@pytest.fixture
def posted(schedule) -> AvailabilityGrid:
    """Post this week's sheet.

    Returns:
        The sheet.

    """
    with _post():
        run_schedules(at(FRIDAY, 18, 5))
    return AvailabilityGrid.objects.get()


@pytest.mark.django_db
def test_a_reminder_mentions_only_the_riders_who_havent_answered(schedule, squad, posted, user_model):
    answered = _rider(user_model, "ana", squad, discord_id="1001")
    _rider(user_model, "bo", squad, discord_id="1002")
    _rider(user_model, "cy", squad, discord_id="1003")
    _rider(user_model, "di", squad)  # no Discord account to mention
    GuildMember.objects.create(discord_id="1003", username="cy", date_left=at(FRIDAY, 9))  # left the server
    AvailabilityResponse.objects.create(grid=posted, user=answered, available_cells=[])

    with _post() as send:
        run_schedules(at(FRIDAY + timedelta(days=2), 18, 5))
        run_schedules(at(FRIDAY + timedelta(days=2), 18, 15))

    send.assert_called_once()
    body = send.call_args.args[1]
    assert "**Availability Reminder**" in body
    assert "<@1002>" in body
    assert "<@1001>" not in body
    assert "<@1003>" not in body
    assert f"<@&{ROLE}>" not in body
    assert send.call_args.kwargs["allowed_user_ids"] == ["1002"]
    assert send.call_args.kwargs["allowed_role_ids"] is None
    posted.refresh_from_db()
    assert posted.reminders_sent == [2]
    assert _fresh(schedule).last_note == f'Reminded 1 rider who hadn\'t answered "{posted.title}".'


@pytest.mark.django_db
def test_several_reminders_due_at_once_send_only_the_latest(schedule, squad, posted, user_model):
    _rider(user_model, "bo", squad, discord_id="1002")

    with _post() as send:
        run_schedules(at(FRIDAY + timedelta(days=4), 18, 30))

    send.assert_called_once()
    posted.refresh_from_db()
    assert posted.reminders_sent == [2, 4]


@pytest.mark.django_db
def test_a_failed_reminder_is_tried_again(schedule, squad, posted, user_model):
    _rider(user_model, "bo", squad, discord_id="1002")

    with patch("apps.events.views.post_discord_channel_message", return_value=FAILED):
        run_schedules(at(FRIDAY + timedelta(days=2), 18, 5))
    posted.refresh_from_db()
    assert posted.reminders_sent == []
    assert "Couldn't post the reminder" in _fresh(schedule).last_note

    with _post() as send:
        run_schedules(at(FRIDAY + timedelta(days=2), 18, 15))
    send.assert_called_once()
    posted.refresh_from_db()
    assert posted.reminders_sent == [2]


@pytest.mark.django_db
def test_no_reminder_when_everyone_has_answered(schedule, squad, posted, user_model):
    rider = _rider(user_model, "ana", squad, discord_id="1001")
    AvailabilityResponse.objects.create(grid=posted, user=rider, available_cells=[])

    with _post() as send:
        run_schedules(at(FRIDAY + timedelta(days=2), 18, 5))

    send.assert_not_called()
    assert "everyone has answered" in _fresh(schedule).last_note


@pytest.mark.django_db
def test_the_sheet_closes_on_time_and_is_not_reminded_about_after(schedule, squad, posted, user_model):
    _rider(user_model, "bo", squad, discord_id="1002")
    posted.reminders_sent = [2, 4]
    posted.save()

    with _post() as send:
        run_schedules(at(FRIDAY + timedelta(days=6), 17, 55))
    posted.refresh_from_db()
    assert posted.status == AvailabilityGrid.Status.PUBLISHED

    schedule.reminder_days = [2, 4, 5]
    schedule.save()
    with _post() as send:
        run_schedules(at(FRIDAY + timedelta(days=6), 18, 5))
    posted.refresh_from_db()
    assert posted.status == AvailabilityGrid.Status.CLOSED
    send.assert_not_called()


@pytest.mark.django_db
def test_a_schedule_saved_with_zero_days_leaves_its_sheet_open(schedule):
    """Schedules saved before the form turned 0 into blank closed each sheet minutes after posting it."""
    AvailabilitySchedule.objects.update(close_after_days=0)

    with _post():
        run_schedules(at(FRIDAY, 18, 5))
        run_schedules(at(FRIDAY, 18, 15))

    assert AvailabilityGrid.objects.get().status == AvailabilityGrid.Status.PUBLISHED


@pytest.mark.django_db
def test_a_sheet_closed_by_hand_gets_no_reminders(schedule, squad, posted, user_model):
    _rider(user_model, "bo", squad, discord_id="1002")
    AvailabilityGrid.objects.filter(pk=posted.pk).update(status=AvailabilityGrid.Status.CLOSED)

    with _post() as send:
        run_schedule(_fresh(schedule), at(FRIDAY + timedelta(days=2), 18, 5))

    send.assert_not_called()


# -- The preview --------------------------------------------------------------------------------


@pytest.mark.django_db
def test_the_preview_lists_the_coming_posts_with_their_days(schedule):
    coming = upcoming(schedule, at(FRIDAY, 12))

    assert [u.post_at for u in coming] == [
        at(FRIDAY, 18),
        at(FRIDAY + timedelta(days=7), 18),
        at(FRIDAY + timedelta(days=14), 18),
    ]
    first = coming[0]
    assert (first.first_day, first.last_day) == (date(2026, 11, 27), date(2026, 12, 3))
    assert first.reminders == (at(FRIDAY + timedelta(days=2), 18), at(FRIDAY + timedelta(days=4), 18))
    assert first.closes_at == at(FRIDAY + timedelta(days=6), 18)


@pytest.mark.django_db
def test_the_preview_follows_daylight_saving(schedule):
    """Denver leaves daylight saving on 1 Nov 2026; 18:00 is 00:00 UTC before and 01:00 after."""
    schedule.schedule_timezone = "America/Denver"
    schedule.not_before = datetime(2026, 10, 1, tzinfo=UTC)
    coming = upcoming(schedule, datetime(2026, 10, 20, tzinfo=UTC))

    assert [u.post_at.hour for u in coming] == [0, 0, 1]


@pytest.mark.django_db
def test_the_preview_says_which_sheets_are_in_the_way(schedule, squad):
    _by_hand(squad, "Same day", date(2026, 11, 27))
    _by_hand(squad, "Mon to Sun", date(2026, 12, 7))

    plain = upcoming(schedule, at(FRIDAY, 12))
    checked = upcoming(schedule, at(FRIDAY, 12), check_sheets=True)

    assert [(u.duplicate, u.overlaps) for u in plain] == [("", ())] * 3
    assert [(u.duplicate, u.overlaps) for u in checked] == [
        ("Same day", ()),  # Fri 27 Nov: not posted
        ("", ("Mon to Sun",)),  # Fri 4 - Thu 10 Dec: posted beside it
        ("", ("Mon to Sun",)),  # Fri 11 - Thu 17 Dec
    ]


@pytest.mark.django_db
def test_the_preview_marks_a_draft_in_the_way(schedule, squad):
    _by_hand(squad, "Same day", date(2026, 11, 27), status=AvailabilityGrid.Status.DRAFT)

    coming = upcoming(schedule, at(FRIDAY, 12), check_sheets=True)

    assert [(u.duplicate, u.duplicate_is_draft) for u in coming] == [("Same day", True), ("", False), ("", False)]


# -- The page -----------------------------------------------------------------------------------


@pytest.fixture
def captain(squad, user_model):
    """Make a captain of the squad.

    Returns:
        The captain.

    """
    user = user_model.objects.create_user(
        username="cap", email="cap@example.test", permission_overrides={"team_member": True}
    )
    squad.captains.add(user)
    return user


@pytest.mark.django_db
def test_a_captain_sets_up_a_schedule(client, event, squad, template, captain):
    url = reverse("events:availability_schedule", args=[event.pk, squad.pk])
    client.force_login(captain)

    page = client.get(url).content.decode()
    assert "Set up a schedule" in page
    assert 'value="18:00"' in page
    assert "A sheet that would start after the event ends (Sun 31 Jan 2027) is never posted." in page

    response = client.post(
        url,
        {
            "template": template.pk,
            "weekday": 4,
            "post_time": "18:00",
            "schedule_timezone": "Europe/London",
            "starts_after_days": 7,
            "reminder_days": ["2", "4"],
            "close_after_days": 6,
            "publish_mode": "publish",
        },
    )

    assert response.status_code == 302
    schedule = AvailabilitySchedule.objects.get(squad=squad)
    assert schedule.template == template
    assert schedule.reminder_days == [2, 4]
    assert schedule.base_url == "http://testserver/"
    assert schedule.updated_by == captain
    assert schedule.active
    page = client.get(url).content.decode()
    assert "Next post:" in page
    assert "Coming sheets" in page


@pytest.mark.django_db
def test_a_reminder_after_closing_is_refused(client, event, squad, template, captain):
    client.force_login(captain)
    response = client.post(
        reverse("events:availability_schedule", args=[event.pk, squad.pk]),
        {
            "template": template.pk,
            "weekday": 4,
            "post_time": "18:00",
            "schedule_timezone": "Europe/London",
            "starts_after_days": 7,
            "reminder_days": ["2", "6"],
            "close_after_days": 6,
            "publish_mode": "publish",
        },
    )

    assert response.status_code == 200
    assert "remind before then" in response.content.decode()
    assert not AvailabilitySchedule.objects.exists()


@pytest.mark.django_db
def test_closing_after_zero_days_is_saved_as_staying_open(client, event, squad, template, captain):
    client.force_login(captain)
    url = reverse("events:availability_schedule", args=[event.pk, squad.pk])
    response = client.post(
        url,
        {
            "template": template.pk,
            "weekday": 4,
            "post_time": "18:00",
            "schedule_timezone": "Europe/London",
            "starts_after_days": 7,
            "reminder_days": ["1", "2"],
            "close_after_days": 0,
            "publish_mode": "publish",
        },
    )

    assert response.status_code == 302
    assert AvailabilitySchedule.objects.get(squad=squad).close_after_days is None
    assert "Stays open" in client.get(url).content.decode()


@pytest.mark.django_db
def test_the_page_says_a_coming_sheet_is_blocked_by_a_draft(client, event, squad, schedule, captain):
    schedule.not_before = timezone.now()
    schedule.save()
    first = upcoming(schedule, timezone.now())[0].first_day
    draft = _by_hand(squad, "All slots", first, status=AvailabilityGrid.Status.DRAFT)
    client.force_login(captain)
    url = reverse("events:availability_schedule", args=[event.pk, squad.pk])

    assert "still a draft, so riders can't see it" in client.get(url).content.decode()

    draft.status = AvailabilityGrid.Status.PUBLISHED
    draft.save()
    page = client.get(url).content.decode()
    assert "All slots" in page
    assert "still a draft" not in page


@pytest.mark.django_db
def test_another_squads_unshared_template_cannot_be_used(client, event, squad, captain):
    other = Squad.objects.create(event=event, name="Bravo")
    private = AvailabilityGridTemplate.objects.create(
        squad=other, name="Theirs", start_time="19:00", end_time="21:00", slot_duration=60
    )
    client.force_login(captain)
    response = client.post(
        reverse("events:availability_schedule", args=[event.pk, squad.pk]),
        {
            "template": private.pk,
            "weekday": 4,
            "post_time": "18:00",
            "schedule_timezone": "UTC",
            "starts_after_days": 7,
            "publish_mode": "publish",
        },
    )

    assert response.status_code == 200
    assert not AvailabilitySchedule.objects.exists()


@pytest.mark.django_db
def test_someone_who_cant_manage_the_squad_is_turned_away(client, event, squad, team_member):
    client.force_login(team_member)
    response = client.get(reverse("events:availability_schedule", args=[event.pk, squad.pk]))

    assert response.status_code == 302
    assert response.url == reverse("events:event_detail", args=[event.pk])


@pytest.mark.django_db
def test_the_preview_redraws_from_the_unsaved_form(client, event, squad, template, captain):
    client.force_login(captain)
    response = client.post(
        reverse("events:availability_schedule_preview", args=[event.pk, squad.pk]),
        {
            "template": template.pk,
            "weekday": 0,
            "post_time": "09:30",
            "schedule_timezone": "UTC",
            "starts_after_days": 3,
            "reminder_days": ["1"],
            "publish_mode": "publish",
        },
    )

    body = response.content.decode()
    assert body.count("<tr") == 4  # header and three coming posts
    assert "Mon" in body
    assert "09:30" in body
    assert "Stays open" in body
    assert "Shares days with" not in body


@pytest.mark.django_db
def test_the_preview_warns_about_a_sheet_sharing_days(client, event, squad, template, captain):
    today = timezone.now().date()
    _by_hand(squad, "Long block", today - timedelta(days=1), days=60)
    client.force_login(captain)
    response = client.post(
        reverse("events:availability_schedule_preview", args=[event.pk, squad.pk]),
        {
            "template": template.pk,
            "weekday": 0,
            "post_time": "09:30",
            "schedule_timezone": "UTC",
            "starts_after_days": 3,
            "reminder_days": ["1"],
            "publish_mode": "publish",
        },
    )

    body = response.content.decode()
    assert body.count("Shares days with &ldquo;Long block&rdquo;") == 3
    assert "To line the weeks up" in body
    assert "Not posted" not in body


@pytest.mark.django_db
def test_pause_skip_and_delete(client, event, squad, schedule, captain):
    client.force_login(captain)
    action = reverse("events:availability_schedule_action", args=[event.pk, squad.pk])

    client.post(action, {"action": "pause"})
    assert not _fresh(schedule).active

    client.post(action, {"action": "resume"})
    resumed = _fresh(schedule)
    assert resumed.active
    assert abs(resumed.not_before - timezone.now()) < timedelta(minutes=1)

    client.post(action, {"action": "skip"})
    skipped = _fresh(schedule)
    assert skipped.skip_date is not None
    assert skipped.skip_date.weekday() == 4

    client.post(action, {"action": "unskip"})
    assert _fresh(schedule).skip_date is None

    with _post():
        run_schedules(at(FRIDAY, 18, 5))
    made = AvailabilityGrid.objects.filter(schedule=schedule).count()
    response = client.post(action, {"action": "delete"})
    assert response.url == reverse("events:squad_availability", args=[event.pk, squad.pk])
    assert not AvailabilitySchedule.objects.exists()
    assert AvailabilityGrid.objects.count() == made  # the sheets it made stay


@pytest.mark.django_db
def test_the_squad_cards_say_where_each_schedule_stands(client, event, squad, schedule, superuser):
    paused = Squad.objects.create(event=event, name="Bravo")
    AvailabilitySchedule.objects.create(squad=paused, template=None, active=False)
    Squad.objects.create(event=event, name="Charlie")
    client.force_login(superuser)

    body = client.get(reverse("events:squad_manage", args=[event.pk])).content.decode()

    def line(name: str) -> str:
        pk = Squad.objects.get(name=name).pk
        found = re.search(rf'<p[^>]*id="squad-schedule-{pk}"[^>]*>(.*?)</p>', body, re.S)
        return " ".join(re.sub(r"<[^>]+>", " ", found.group(1)).split())

    assert line("Alpha").startswith("Auto Next ")
    assert line("Bravo").startswith("Paused")
    assert line("Charlie").startswith("No schedule")


@pytest.mark.django_db
def test_scheduled_sheets_are_marked_on_the_availability_page(client, event, squad, posted, captain):
    client.force_login(captain)
    body = client.get(reverse("events:squad_availability", args=[event.pk, squad.pk])).content.decode()

    assert "Made by the posting schedule" in body
    assert "Edit schedule" in body


# -- The live guidance on the schedule page ----------------------------------------------------


def _form(template, **changes) -> dict:
    return {
        "template": template.pk,
        "weekday": 4,
        "post_time": "18:00",
        "schedule_timezone": "Europe/London",
        "starts_after_days": 7,
        "reminder_days": ["2", "4"],
        "close_after_days": 6,
        "publish_mode": "publish",
        **changes,
    }


def _part(html: str, element_id: str) -> str:
    """Read one element's text out of a page or an HTMX response.

    Returns:
        The text from the element's start to the next section, table or script, spaces collapsed.

    """
    start = html.index(f'id="{element_id}"')
    rest = html[html.index(">", start) + 1 :]
    end = re.search(r"</section>|<div id=|<script|<table", rest)
    return " ".join(re.sub(r"<[^>]+>", " ", rest[: end.start()] if end else rest).split())


@pytest.fixture
def live(client, event, squad, captain):
    """Send the schedule form as the page does when a setting changes.

    Returns:
        A function from form data to the response's HTML.

    """
    client.force_login(captain)
    url = reverse("events:availability_schedule_preview", args=[event.pk, squad.pk])
    return lambda data: client.post(url, data).content.decode()


@pytest.mark.django_db
def test_the_timeline_follows_the_form_before_it_is_saved(live, template):
    closing = _part(live(_form(template)), "schedule-timeline")
    assert "posted to the squad's Discord channel" in closing
    assert "Riders who haven't answered are reminded" in closing
    assert "It closes. Riders can't answer" in closing

    for blank in ("", "0"):
        staying = _part(live(_form(template, close_after_days=blank)), "schedule-timeline")
        assert "Stays open Riders can answer until you close it." in staying
        assert "It closes" not in staying

    draft = _part(live(_form(template, publish_mode="draft", reminder_days=[])), "schedule-timeline")
    assert "the captains get a DM to publish it" in draft
    assert "No reminders" in draft
    assert not AvailabilitySchedule.objects.exists()


@pytest.mark.django_db
def test_a_squad_with_no_channel_is_told_nothing_is_posted(live, squad, template):
    Squad.objects.filter(pk=squad.pk).update(discord_channel_id=0)

    timeline = _part(live(_form(template)), "schedule-timeline")

    assert "no Discord channel, so nothing is posted there" in timeline
    assert "No reminders" in timeline


@pytest.mark.django_db
def test_an_error_is_shown_beside_its_setting_while_editing(live, template):
    html = live(_form(template, close_after_days=3))

    assert "remind before then" in _part(html, "id_reminder_days_error")
    assert _part(html, "id_template_error") == ""
    assert _part(html, "schedule-timeline") == "Fix the setting marked above to see what will happen."
    assert "Pick a template" not in html


@pytest.mark.django_db
def test_a_template_not_picked_yet_is_not_called_an_error(live, template):
    html = live({**_form(template), "template": ""})

    assert "Fix" not in html
    assert _part(html, "schedule-timeline") == "Pick a template to see what will happen."


@pytest.mark.django_db
def test_the_timeline_says_why_a_week_is_passed_over(live, squad, template):
    probe = AvailabilitySchedule(squad=squad, template=template, not_before=timezone.now(), weekday=4)
    first, second, _third = upcoming(probe, timezone.now())
    _by_hand(squad, "All slots", first.first_day, status=AvailabilityGrid.Status.DRAFT)

    timeline = _part(live(_form(template)), "schedule-timeline")

    assert "nothing is posted. “All slots” already covers that week, but it's still a draft" in timeline.replace(
        "&ldquo;", "“"
    ).replace("&rdquo;", "”")
    assert f"The sheet for {second.first_day:%a} {second.first_day.day} {second.first_day:%b}" in timeline


@pytest.mark.django_db
def test_a_schedule_with_no_sheets_left_is_finished(schedule, event):
    """The last sheet that fits starts on 27 Nov, the event's last day."""
    event.end_date = date(2026, 11, 27)
    event.save()
    schedule = _fresh(schedule)

    assert [u.after_end for u in upcoming(schedule, at(FRIDAY, 12))] == [False, True, True]
    assert availability_schedules.status(schedule, at(FRIDAY, 12)).state == "active"
    after = availability_schedules.status(schedule, at(FRIDAY, 19))
    assert (after.state, after.text) == ("finished", "Finished: the event is ending")
    assert availability_schedules.next_post(schedule, at(FRIDAY, 19)) is None


@pytest.mark.django_db
def test_the_status_passes_over_weeks_that_already_have_a_sheet(schedule, squad):
    coming = upcoming(_fresh(schedule), at(FRIDAY, 12))
    _by_hand(squad, "This week", coming[0].first_day)

    status = availability_schedules.status(_fresh(schedule), at(FRIDAY, 12))
    assert status.text.startswith(f"Next {coming[1].post_at:%a %-d %b}")

    for u in coming[1:]:
        _by_hand(squad, "Later", u.first_day)
    status = availability_schedules.status(_fresh(schedule), at(FRIDAY, 12))
    assert (status.state, status.text) == ("covered", "Nothing to post: the coming weeks already have sheets")


@pytest.mark.django_db
def test_skip_next_skips_the_post_the_page_names(client, event, squad, schedule, captain):
    client.force_login(captain)
    schedule = _fresh(schedule)
    first, second, _third = upcoming(schedule, timezone.now())
    _by_hand(squad, "Already here", first.first_day)

    client.post(reverse("events:availability_schedule_action", args=[event.pk, squad.pk]), {"action": "skip"})

    tz = availability_schedules.zone(schedule.schedule_timezone)
    assert _fresh(schedule).skip_date == second.post_at.astimezone(tz).date()


@pytest.mark.django_db
def test_every_setting_has_a_label_and_help_that_exists(client, event, squad, schedule, captain):
    client.force_login(captain)
    page = client.get(reverse("events:availability_schedule", args=[event.pk, squad.pk])).content.decode()

    for name in ("template", "weekday", "post_time", "schedule_timezone", "starts_after_days", "close_after_days"):
        assert f'<label for="id_{name}"' in page, name
    helps = re.findall(r'aria-controls="(schedule-help-\w+)"', page)
    assert len(helps) == 6
    for help_id in helps:
        assert page.count(f'id="{help_id}"') == 1


# -- Drafts on the availability page ------------------------------------------------------------


@pytest.mark.django_db
def test_the_availability_page_says_riders_cannot_see_a_draft(client, event, squad, captain):
    client.force_login(captain)
    url = reverse("events:squad_availability", args=[event.pk, squad.pk])
    today = timezone.now().date()
    _by_hand(squad, "Long gone", today - timedelta(days=30), status=AvailabilityGrid.Status.DRAFT)
    assert "Riders can't see" not in client.get(url).content.decode()

    draft = _by_hand(squad, "All slots", today, status=AvailabilityGrid.Status.DRAFT)
    page = client.get(url).content.decode()
    assert "Riders can't see <strong>All slots</strong> yet" in page
    assert 'aria-label="Publish All slots"' in page

    draft.status = AvailabilityGrid.Status.PUBLISHED
    draft.save()
    page = client.get(url).content.decode()
    assert "Riders can't see" not in page
    assert 'aria-label="Publish All slots"' not in page


@pytest.mark.django_db
def test_every_field_in_the_dialogs_has_its_own_label(client, event, squad, template, captain):
    today = timezone.now().date()
    other = Squad.objects.create(event=event, name="Lenders")
    times = {"start_time": "19:00", "end_time": "21:00", "grid_timezone": "Europe/London", "slot_duration": 60}
    for number in (1, 2):
        _by_hand(squad, f"Sheet {number}", today + timedelta(days=7 * number))
        AvailabilityGridTemplate.objects.create(squad=squad, name=f"Ours {number}", **times)
        AvailabilityGridTemplate.objects.create(squad=other, name=f"Theirs {number}", shared=True, **times)
    client.force_login(captain)
    page = client.get(reverse("events:squad_availability", args=[event.pk, squad.pk])).content.decode()

    names = []
    for dialog in re.findall(r"<dialog .*?</dialog>", page, re.DOTALL):
        for field in re.findall(r"<(?:input|select|textarea)\b[^>]*>", dialog):
            if 'type="hidden"' in field:
                continue
            field_id = re.search(r'\bid="([^"]+)"', field)
            assert field_id, field
            assert page.count(f'id="{field_id[1]}"') == 1, field
            assert dialog.count(f'<label for="{field_id[1]}"') == 1, field
            names.append(re.search(r'\bname="([^"]+)"', field)[1])
    # Two sheets to copy, three templates of the squad's own, and two borrowed ones.
    assert sorted(names) == sorted(
        ["start_date", "end_date"] * 2 + ["start_date"] * 3 + ["start_date", "start_time", "grid_timezone"] * 2
    )


@pytest.mark.django_db
def test_saving_a_new_sheet_says_it_is_a_draft(client, event, squad, captain):
    client.force_login(captain)
    response = client.post(
        reverse("events:availability_create", args=[event.pk, squad.pk]),
        {
            "title": "All slots",
            "start_date": "2027-01-04",
            "end_date": "2027-01-10",
            "start_time": "18:00",
            "end_time": "21:00",
            "slot_duration": 30,
            "grid_timezone": "UTC",
            "blocked_cells": [],
            "max_races_question": True,
            "rest_days_question": False,
        },
        content_type="application/json",
    )

    assert response.status_code == 200, response.content
    page = client.get(reverse("events:squad_availability", args=[event.pk, squad.pk])).content.decode()
    assert "Draft &quot;All slots&quot; saved." in page
