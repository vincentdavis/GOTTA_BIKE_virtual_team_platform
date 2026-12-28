"""The Discord bot's ``/lets_race`` message for a scheduled race's thread.

Run in the thread a race is linked to, it answers with the three things riders ask for just
before the start: when it is, the course, and which voice channel to join. The bot posts the
answer itself, as its public reply to the command, so nothing is stored and nobody is
mentioned.
"""

from __future__ import annotations

from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from django.urls import reverse
from django.utils import timezone

from apps.events import series
from apps.events.availability_post import _plain
from apps.events.calendar_utils import RACE_DURATION, _race_summary
from apps.events.models import AvailabilitySlotSelection

if TYPE_CHECKING:
    from datetime import datetime

NOT_SET = "not set"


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
    coming = [race for race in races if race.race_datetime_utc + RACE_DURATION > now]
    return coming[0] if coming else races[-1] if races else None


def _course_url(race: AvailabilitySlotSelection, site_url: str) -> str:
    """Find a race's course link.

    Args:
        race: The race.
        site_url: The site's address.

    Returns:
        The link on the race; else the one on its availability sheet; else, in a race series,
        the page of the route the squad races the stage on; else "".

    """
    grid = race.grid
    if race.course_url or grid.course_url or not grid.is_series:
        return race.course_url or grid.course_url
    sheet_stages = {ss.stage_id: ss for ss in grid.sheet_stages.all()}
    slot = (race.slot_date, race.slot_time)
    stage_pk = next(
        (pk for pk, ss in sheet_stages.items() if ss.starts_at and series.slot_key(ss.starts_at) == slot), None
    )
    course = series.squad_courses(series.event_stages(grid.squad.event), series.sheet_picks(sheet_stages)).get(stage_pk)
    if course is None or course.route is None:
        return ""
    return f"{site_url.rstrip('/')}{reverse('routes:detail', args=[course.route.name_hash])}"


def lets_race_message(channel_id: int, *, companion_voice_id: int | None, site_url: str) -> str | None:
    """Write the ``/lets_race`` message for the thread it was run in.

    Args:
        channel_id: The thread.
        companion_voice_id: The voice channel the bot matched to the thread's channel by name
            (as ``/audio_channel`` does), used when the squad has none set.
        site_url: The site's address, for a route page's link.

    Returns:
        The message in Discord markdown, or None when no race is linked to the thread. The
        time is Discord's own timestamp, so each reader sees their own clock.

    """
    race = race_for_thread(channel_id, timezone.now())
    if race is None:
        return None
    start = int(race.race_datetime_utc.timestamp())
    voice_id = race.grid.squad.audio_channel_id or companion_voice_id
    course_url = _course_url(race, site_url)
    return "\n".join([
        f"🚴 **Let's race! {_plain(_race_summary(race))}**",
        f"**Start:** <t:{start}:F> (<t:{start}:R>)",
        # The angle brackets keep Discord from adding a preview of the page.
        f"**Course:** {f'<{course_url}>' if course_url else NOT_SET}",
        f"**Voice channel:** {f'<#{voice_id}>' if voice_id else NOT_SET}",
    ])
