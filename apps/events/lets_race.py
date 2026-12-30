"""The Discord bot's ``/lets_race`` message: a race's start, its course and where to talk.

Riders ask for these just before the start. There are two versions, and where the command was
run decides which:

* In the thread a scheduled race is linked to, the race.
* In a race-series squad's channel, or any thread there, the stage the squad is racing now or
  next, with its format and its course in words. A series squad has a time for every stage,
  and often neither a scheduled race nor a thread. In a series race's own thread, that race's
  stage is shown the same way.

The bot posts the message itself, as its public reply to the command, so nothing is stored
and nobody is mentioned.
"""

from __future__ import annotations

from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from django.db.models import Q
from django.urls import reverse
from django.utils import timezone

from apps.events import series
from apps.events.availability_post import Outcome, _plain, _stage_name
from apps.events.calendar_utils import RACE_DURATION, _race_summary
from apps.events.models import AvailabilityGrid, AvailabilitySlotSelection, Event, SeriesStage, Squad, SquadMember

if TYPE_CHECKING:
    from datetime import datetime

    from apps.accounts.models import User
    from apps.events.models import SheetStage

NOT_SET = "not set"
NO_RACE_HERE = (
    "No race on the site is linked here. Run `/lets_race` in a race's own thread, or in the channel of a squad "
    "in a race series. If this is a race's thread, paste its link on the race."
)
NO_STAGE_COMING = "This squad has no stage coming up: no published stage times, or every stage is over."


def _is_link_to(link: str, channel_id: int) -> bool:
    """Whether a Discord link points at a channel or thread, or at a message in it.

    The server's id, the first in the link, is passed over: an old server's first channel
    has the same id as the server.

    Args:
        link: ``https://discord.com/channels/<server>/<channel>``, perhaps with a message id.
        channel_id: The channel or thread.

    Returns:
        True when the link names it.

    """
    return str(channel_id) in urlsplit(link).path.split("/")[3:]


def _is_coming(starts_at: datetime, now: datetime) -> bool:
    """Whether a race is still to come, or being raced now.

    Args:
        starts_at: Its start.
        now: The current time.

    Returns:
        False once it is over.

    """
    return starts_at + RACE_DURATION > now


def race_for_thread(channel_id: int, now: datetime) -> AvailabilitySlotSelection | None:
    """Find the scheduled race a Discord thread belongs to.

    Captains can paste one thread's link on several races. Then it is the one being raced
    or up next, or the last one when all are over.

    Args:
        channel_id: The thread.
        now: The current time.

    Returns:
        The race, or None.

    """
    linked = AvailabilitySlotSelection.objects.select_related("grid__squad__event").filter(
        thread_link__contains=str(channel_id)
    )
    races = sorted(
        (race for race in linked if _is_link_to(race.thread_link, channel_id)), key=lambda race: race.race_datetime_utc
    )
    coming = [race for race in races if _is_coming(race.race_datetime_utc, now)]
    return coming[0] if coming else races[-1] if races else None


def _stage_of(race: AvailabilitySlotSelection) -> SheetStage | None:
    """Find the series stage a scheduled race is for.

    Args:
        race: The race.

    Returns:
        The squad's time for the stage, or None for a race on a weekly sheet, and for one whose
        stage has moved away from it.

    """
    if not race.grid.is_series:
        return None
    slot = (race.slot_date, race.slot_time)
    return next(
        (
            ss
            for ss in race.grid.sheet_stages.select_related("stage")
            if ss.is_open and series.slot_key(ss.starts_at) == slot
        ),
        None,
    )


def stage_for_channels(channel_ids: set[int], user: User, now: datetime) -> SheetStage | None:
    """Find the stage a race-series squad is racing now or next, by the squad's channel.

    Several squads can share a channel. Then it is a squad the person is in, if there is one,
    and among those the stage that starts first.

    Args:
        channel_ids: The channel the command was run in, and a thread's parent.
        user: Who ran the command.
        now: The current time.

    Returns:
        The squad's time for the stage, or None. Times on a draft sheet are not used, as riders
        have not been told them; those on a closed one are.

    """
    squads = Squad.objects.filter(
        discord_channel_id__in=channel_ids, event__availability_type=Event.AvailabilityType.SERIES
    ).select_related("event")
    own = Q(squad_members__user=user, squad_members__status=SquadMember.Status.MEMBER)
    mine = set(squads.filter(own | Q(captains=user) | Q(vice_captains=user)).values_list("pk", flat=True))
    coming = []
    for squad in squads:
        grid = series.series_sheet(squad)
        if grid is None or grid.status == AvailabilityGrid.Status.DRAFT:
            continue
        coming.extend(
            (squad.pk not in mine, ss.starts_at, ss.pk, ss)
            for ss in grid.sheet_stages.select_related("stage", "grid__squad__event")
            if ss.is_open and _is_coming(ss.starts_at, now)
        )
    return min(coming)[-1] if coming else None


def _message(title: str, starts_at: datetime, details: list[str], voice_id: int | None) -> str:
    """Lay out the message, the same way for both versions.

    Args:
        title: What is raced.
        starts_at: The start, shown as Discord's own timestamp, so each reader sees their own clock.
        details: The lines between the start and the voice channel.
        voice_id: The voice channel, or None.

    Returns:
        The message in Discord markdown.

    """
    start = int(starts_at.timestamp())
    return "\n".join([
        f"🚴 **Let's race! {_plain(title)}**",
        f"**Start:** <t:{start}:F> (<t:{start}:R>)",
        *details,
        f"**Voice channel:** {f'<#{voice_id}>' if voice_id else NOT_SET}",
    ])


def _link(url: str) -> str:
    """Write a link so that Discord adds no preview of the page.

    Args:
        url: The address.

    Returns:
        The address in angle brackets.

    """
    return f"<{url}>"


def _race_message(race: AvailabilitySlotSelection, voice_id: int | None) -> str:
    """Write the message for a scheduled race.

    Args:
        race: The race.
        voice_id: The voice channel, or None.

    Returns:
        The message. The course is the link on the race, or the one on its availability sheet.

    """
    url = race.course_url or race.grid.course_url
    return _message(
        _race_summary(race), race.race_datetime_utc, [f"**Course:** {_link(url) if url else NOT_SET}"], voice_id
    )


def _stage_message(
    sheet_stage: SheetStage, race: AvailabilitySlotSelection | None, voice_id: int | None, site_url: str
) -> str:
    """Write the message for a squad's series stage.

    Args:
        sheet_stage: The squad's time for the stage.
        race: The race scheduled for it, or None.
        voice_id: The voice channel, or None.
        site_url: The site's address, for the route page's link.

    Returns:
        The message. The course is the one the squad races the stage on, in words and as a link
        to its route's page, so the two always agree. The link on the race stands in for a
        course with no route.

    """
    grid, stage = sheet_stage.grid, sheet_stage.stage
    stages = series.event_stages(grid.squad.event)
    picks = series.sheet_picks({ss.stage_id: ss for ss in grid.sheet_stages.all()})
    course = series.squad_courses(stages, picks).get(stage.pk)
    words = _plain(series.course_label(course, named=len(series.stage_courses(stage)) > 1))
    if course is not None and course.route is not None:
        url = f"{site_url.rstrip('/')}{reverse('routes:detail', args=[course.route.name_hash])}"
    else:
        url = race.course_url if race is not None else ""

    details = []
    if stage.stage_type != SeriesStage.StageType.OTHER:
        details.append(f"**Format:** {stage.get_stage_type_display()}")
    details.append(f"**Course:** {words or (_link(url) if url else NOT_SET)}")
    if words and url:
        details.append(_link(url))
    return _message(f"{grid.squad.name} · {_stage_name(stage, stages)}", sheet_stage.starts_at, details, voice_id)


def lets_race(
    user: User, channel_id: int, *, parent_channel_id: int | None, companion_voice_id: int | None, site_url: str
) -> Outcome:
    """Answer ``/lets_race``.

    A race linked to the thread comes first, even one that is over: it is what the thread is
    about. In a plain channel a finished race gives way to the squad's next stage.

    Args:
        user: Who ran the command, a team member.
        channel_id: The channel or thread it was run in.
        parent_channel_id: The thread's channel, or None outside a thread.
        companion_voice_id: The voice channel the bot matched to the channel by name (as
            ``/audio_channel`` does), used when the squad has none set.
        site_url: The site's address, for a route page's link.

    Returns:
        ``ready`` with the message for everybody, or ``refused`` with a sentence for the person
        who ran the command.

    """
    now = timezone.now()
    channel_ids = {channel_id, parent_channel_id} - {None, 0}
    race = race_for_thread(channel_id, now)
    sheet_stage = None
    if race is None or (parent_channel_id is None and not _is_coming(race.race_datetime_utc, now)):
        sheet_stage = stage_for_channels(channel_ids, user, now)
    if sheet_stage is not None:
        slot_date, slot_time = series.slot_key(sheet_stage.starts_at)
        race = sheet_stage.grid.slot_selections.filter(slot_date=slot_date, slot_time=slot_time).first()
    elif race is not None:
        sheet_stage = _stage_of(race)
    else:
        in_series = Squad.objects.filter(
            discord_channel_id__in=channel_ids, event__availability_type=Event.AvailabilityType.SERIES
        ).exists()
        return Outcome("refused", NO_STAGE_COMING if in_series else NO_RACE_HERE)

    squad = (sheet_stage or race).grid.squad
    voice_id = squad.audio_channel_id or companion_voice_id
    if sheet_stage is not None:
        return Outcome("ready", _stage_message(sheet_stage, race, voice_id, site_url))
    return Outcome("ready", _race_message(race, voice_id))
