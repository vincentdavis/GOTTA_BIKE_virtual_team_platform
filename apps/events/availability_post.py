"""The Discord bot's ``/availability`` post for race-series squads.

The command posts one message in the squad's channel about its next race: when and where it
is, whether there are riders enough, and who has answered what. It carries two buttons.
"Mine is right" confirms the rider's stored answer. "Change mine" opens the answer page, so
every answer is still given there and the rule that a rider answers every open stage holds.
A rider who has saved or confirmed since the post went up gets a tick on it.

The site posts and edits the message; the bot only passes on the command and the button
(``apps.dbot_api``), and shows the sentence it gets back to the person who pressed. So the
bot must be the same Discord account the site posts as, or the button would reach nobody:
``post_availability`` refuses when it is not.

A sheet has one live post (``AvailabilityPost``). It is redrawn when an answer, a stage time,
a lineup or the sheet's status changes (``queue_refresh``), and when its button is pressed.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

import logfire
from constance import config
from django.db import transaction
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone

from apps.accounts.discord_service import (
    DISCORD_UNKNOWN_CHANNEL,
    DISCORD_UNKNOWN_MESSAGE,
    edit_discord_channel_message,
    get_bot_user_id,
    post_discord_channel_message,
)
from apps.accounts.models import User
from apps.events import series
from apps.events.models import (
    AVAILABILITY_REPOST_COOLDOWN,
    AvailabilityGrid,
    AvailabilityPost,
    AvailabilityResponse,
    Squad,
    SquadMember,
)

if TYPE_CHECKING:
    from datetime import datetime

    from apps.events.models import SeriesStage, SheetStage

#: The bot answers a press of the button with this id (``src/cogs/availability.py`` there).
CONFIRM_BUTTON_ID = "availability:confirm"

COLOURS = {"enough": 0x2ECC71, "tight": 0xF1C40F, "short": 0xE74C3C}
COLOUR_NEUTRAL = 0x5865F2
COLOUR_CLOSED = 0x95A5A6
#: Discord's limit on one embed field.
FIELD_LIMIT = 1024

_MARKDOWN = re.compile(r"([\\*_~`|<>\[\]])")


@dataclass(frozen=True)
class Outcome:
    """What the bot should tell the person who ran the command or pressed the button.

    Attributes:
        status: ``posted``, ``existing``, ``choose`` or ``refused`` for the command;
            ``confirmed`` or ``refused`` for the button.
        message: The sentence to show, in Discord markdown.
        squads: For ``choose``: ``{"id", "label"}`` for each squad to pick from.

    """

    status: str
    message: str
    squads: list[dict] = field(default_factory=list)


def _plain(text: str) -> str:
    """Escape Discord markdown, so a name shows as it was typed.

    Args:
        text: The text.

    Returns:
        The text with its special characters escaped.

    """
    return _MARKDOWN.sub(r"\\\1", text)


def _stage_name(stage: SeriesStage, stages: list[SeriesStage]) -> str:
    """Name a stage as the site does: "Stage 3: Climb".

    Args:
        stage: The stage.
        stages: The event's stages, in order.

    Returns:
        The name.

    """
    number = next((number for number, other in enumerate(stages, 1) if other.pk == stage.pk), None)
    return f"Stage {number}: {stage.name}" if number else stage.name


def _is_asking(grid: AvailabilityGrid, sheet_stage: SheetStage | None, now: datetime) -> bool:
    """Whether riders can still answer a stage.

    Args:
        grid: The series sheet.
        sheet_stage: The squad's time for the stage, or None.
        now: The current time.

    Returns:
        True while the sheet is published and the stage is open and still to come.

    """
    return grid.is_published and sheet_stage is not None and sheet_stage.is_open and sheet_stage.starts_at > now


def _next_race(squad: Squad, now: datetime) -> SheetStage | None:
    """Find the next race a squad's published series sheet asks about.

    Args:
        squad: The squad.
        now: The current time.

    Returns:
        The squad's time for that stage, or None.

    """
    if not squad.event.is_race_series:
        return None
    grid = series.series_sheet(squad)
    if grid is None:
        return None
    coming = [ss for ss in grid.sheet_stages.select_related("stage") if _is_asking(grid, ss, now)]
    return min(coming, key=lambda ss: ss.starts_at, default=None)


def _answer_url(grid: AvailabilityGrid, site_url: str) -> str:
    """Build the address of the page where a rider changes their answers.

    Args:
        grid: The series sheet.
        site_url: The site's address.

    Returns:
        The absolute URL. Discord sign-in brings a signed-out rider back to it.

    """
    path = reverse(
        "events:availability_respond",
        kwargs={"event_pk": grid.squad.event_id, "squad_pk": grid.squad_id, "grid_pk": grid.pk},
    )
    return f"{site_url.rstrip('/')}{path}"


def _names(names: list[str]) -> str:
    """List names one per line, cut to what a Discord embed field holds.

    Args:
        names: The names, escaped.

    Returns:
        The lines, ending "and N more" when some did not fit.

    """
    lines: list[str] = []
    for index, name in enumerate(names):
        more = f"and {len(names) - index} more"
        if len("\n".join([*lines, name, more])) > FIELD_LIMIT:
            lines.append(more)
            break
        lines.append(name)
    return "\n".join(lines)


def _needed(stage: SeriesStage) -> str:
    """Say how many riders a stage takes.

    Args:
        stage: The stage.

    Returns:
        "4 to 6 needed", "4 needed", "at least 4 needed", "up to 6 can race" or "".

    """
    low, high = stage.riders_min, stage.riders_max
    if low and high:
        return f"{low} needed" if low == high else f"{low} to {high} needed"
    if low:
        return f"at least {low} needed"
    return f"up to {high} can race" if high else ""


def build_post(
    grid: AvailabilityGrid, stage: SeriesStage, *, posted_at: datetime, site_url: str
) -> tuple[list[dict], list[dict]]:
    """Draw the post as it should look now.

    Riders' notes are for captains, so the post never shows them. Names are the ones the site
    uses. Times are Discord's own timestamps, so each reader sees their own clock.

    Args:
        grid: The series sheet.
        stage: The stage the post asks about.
        posted_at: When the post went up; a rider who has checked since gets a tick.
        site_url: The site's address, for the "Change mine" link.

    Returns:
        ``(embeds, components)`` for Discord. No buttons once the stage cannot be answered.

    """
    now = timezone.now()
    squad = grid.squad
    stages = series.event_stages(squad.event)
    sheet_stages = {ss.stage_id: ss for ss in grid.sheet_stages.all()}
    sheet_stage = sheet_stages.get(stage.pk)
    embed: dict = {"title": _plain(f"{squad.name} · {_stage_name(stage, stages)}")[:256]}

    if sheet_stage is None or not sheet_stage.is_open:
        embed.update(description="The squad isn't racing this stage, or it has no time yet.", color=COLOUR_CLOSED)
        return [embed], []

    members = list(
        User.objects.filter(
            squad_memberships__squad=squad, squad_memberships__status=SquadMember.Status.MEMBER
        ).order_by("first_name", "last_name")
    )
    responses = {response.user_id: response for response in grid.active_responses()}
    answers = {user_id: response.stage_answers or {} for user_id, response in responses.items()}
    counts = series.tally(sheet_stage, answers, [user.pk for user in members])
    status = series.riders_status(stage, counts)

    groups: dict[str, list[str]] = {}
    checked = 0
    declined: set[int] = set()
    for user in members:
        state = series.answer_state(answers.get(user.pk), sheet_stage)
        name = _plain(user.get_full_name() or user.discord_username)
        checked_at = responses[user.pk].checked_at if user.pk in responses else None
        if state in series.ANSWER_VALUES and checked_at is not None and checked_at >= posted_at:
            checked += 1
            name = f"✅ {name}"
        elif state == series.STALE:
            name = f"{name} (answered for the old time)"
        if state == series.ANSWER.NO:
            declined.add(user.pk)
        groups.setdefault("waiting" if state in {series.STALE, series.UNANSWERED} else state, []).append(name)

    course = series.squad_courses(stages, series.sheet_picks(sheet_stages)).get(stage.pk)
    route = series.course_label(course, named=len(series.stage_courses(stage)) > 1)
    start = int(sheet_stage.starts_at.timestamp())
    lines = [f"<t:{start}:F> (<t:{start}:R>)"]
    if route:
        lines.append(_plain(route))
    riders = ", ".join(part for part in (f"{counts.available} available", _needed(stage)) if part)
    lines.extend(["", f"**{status[1]}:** {riders}" if status else riders])

    asking = _is_asking(grid, sheet_stage, now)
    if not asking:
        lines.extend(["", "**This race has started.**" if sheet_stage.starts_at <= now else "**Answers are closed.**"])

    embed.update(
        description="\n".join(lines),
        color=COLOUR_CLOSED if not asking else COLOURS[status[0]] if status else COLOUR_NEUTRAL,
        fields=[
            {"name": f"{label} ({len(groups[key])})", "value": _names(groups[key]), "inline": key != "waiting"}
            for key, label in [*series.ANSWER.choices, ("waiting", "Still to answer")]
            if groups.get(key)
        ],
        footer={"text": f"✅ Checked since this post: {checked} of {len(members)}"},
    )

    race = series.selections_by_key(grid).get(series.slot_key(sheet_stage.starts_at))
    out = [user for user in race.selected_users.all() if user.pk in declined] if race is not None else []
    if out:
        embed["fields"].insert(0, {
            "name": "⚠️ In the lineup, but answered No",
            "value": _names([_plain(user.get_full_name() or user.discord_username) for user in out]),
            "inline": False,
        })

    if not asking:
        return [embed], []
    buttons = [
        {"type": 2, "style": 3, "label": "Mine is right", "custom_id": CONFIRM_BUTTON_ID},
        {"type": 2, "style": 5, "label": "Change mine", "url": _answer_url(grid, site_url)},
    ]
    return [embed], [{"type": 1, "components": buttons}]


def refresh_post(grid_pk: object) -> str:
    """Redraw a sheet's live post, if it has one.

    The row is locked while it is drawn and sent, so of two changes at once the later one is
    drawn last. A post someone deleted in Discord is forgotten.

    Args:
        grid_pk: The series sheet.

    Returns:
        "none", "updated", "gone" (deleted in Discord) or "failed".

    """
    with transaction.atomic():
        post = (
            AvailabilityPost.objects.select_for_update(of=("self",))
            .select_related("grid__squad__event", "stage")
            .filter(grid_id=grid_pk)
            .first()
        )
        if post is None:
            return "none"
        embeds, components = build_post(post.grid, post.stage, posted_at=post.posted_at, site_url=post.site_url)
        result = edit_discord_channel_message(post.channel_id, post.message_id, embeds=embeds, components=components)
        if result.ok:
            return "updated"
        if result.discord_code in {DISCORD_UNKNOWN_CHANNEL, DISCORD_UNKNOWN_MESSAGE}:
            post.delete()
            return "gone"
    return "failed"


def queue_refresh(grid: AvailabilityGrid) -> None:
    """Redraw a sheet's live post in the background, so the page being saved doesn't wait.

    Args:
        grid: The sheet that changed. One with no post costs one query.

    """
    if grid.is_series and AvailabilityPost.objects.filter(grid=grid).exists():
        from apps.events.tasks import refresh_availability_post  # local import: tasks imports this module

        refresh_availability_post.enqueue(str(grid.pk))


def _message_url(post: AvailabilityPost) -> str:
    """Link to a post in Discord.

    Args:
        post: The post.

    Returns:
        The message's address.

    """
    return f"https://discord.com/channels/{config.GUILD_ID}/{post.channel_id}/{post.message_id}"


def _minutes(count: float) -> str:
    """Write a number of minutes, rounded up.

    Args:
        count: The minutes.

    Returns:
        "1 minute" or "12 minutes", never less than one.

    """
    whole = max(1, math.ceil(count))
    return f"{whole} minute{'' if whole == 1 else 's'}"


def _candidate_squads(user: User, channel_id: int, squad_id: int | None) -> list[Squad]:
    """Find the squads a person may post for, from where they ran the command.

    The squads whose channel it was run in; from any other channel, the person's own. Riders
    and leaders of the squad may post, and so may those who manage its availability.

    Args:
        user: Who ran the command.
        channel_id: The Discord channel, a thread's parent when it was run in a thread.
        squad_id: The squad they picked, or None.

    Returns:
        The squads.

    """
    from apps.events.views import _can_manage_squad_availability  # local import: views imports this module

    squads = Squad.objects.select_related("event")
    own = Q(squad_members__user=user, squad_members__status=SquadMember.Status.MEMBER)
    own |= Q(captains=user) | Q(vice_captains=user)
    if squad_id is not None:
        found = squads.filter(pk=squad_id)
    else:
        found = squads.filter(discord_channel_id=channel_id)
        if not found.exists():
            return list(squads.filter(own).distinct())
    mine = set(squads.filter(own).values_list("pk", flat=True))
    return [squad for squad in found if squad.pk in mine or _can_manage_squad_availability(user, squad)]


def post_availability(
    user: User, *, channel_id: int, squad_id: int | None, bot_user_id: str, site_url: str
) -> Outcome:
    """Answer ``/availability``: post the squad's next race in its channel.

    Someone who manages the squad's availability also mentions the squad role, held to the
    same wait as the site's Re-Post button (``AvailabilityGrid.last_notified_at``). Anyone
    else's post mentions nobody, and while there is a recent post it is linked instead of
    adding another. A new post takes over from the old one, which loses its buttons.

    Args:
        user: Who ran the command, a team member.
        channel_id: The Discord channel, a thread's parent when it was run in a thread.
        squad_id: The squad they picked when asked, or None.
        bot_user_id: The bot's own Discord user id.
        site_url: The site's address, for the post's link.

    Returns:
        What to tell them.

    """
    now = timezone.now()
    squads = _candidate_squads(user, channel_id, squad_id)
    races = [(squad, race) for squad in squads if (race := _next_race(squad, now)) is not None]
    if not races:
        return Outcome("refused", _no_race_message(squads))
    if len(races) > 1:
        races.sort(key=lambda pair: pair[1].starts_at)
        options = [
            {"id": squad.pk, "label": f"{squad.name} · {squad.event.title}"[:100]} for squad, _race in races[:25]
        ]
        return Outcome("choose", "Which squad?", options)

    squad, race = races[0]
    grid = race.grid
    site_bot = get_bot_user_id()
    if site_bot and bot_user_id and site_bot != bot_user_id:
        logfire.error("Availability post refused: the site posts as another bot", site_bot=site_bot, bot=bot_user_id)
        return Outcome(
            "refused",
            "The site posts to Discord with a different bot account, so the post's button wouldn't work. "
            "Ask an app admin to give the site this bot's token.",
        )
    if not squad.discord_channel_id:
        return Outcome("refused", f"{_plain(squad.name)} has no Discord channel set on the site.")
    return _post(user, squad, grid, race.stage, site_url=site_url, now=now)


def _no_race_message(squads: list[Squad]) -> str:
    """Say why there is nothing to post.

    Args:
        squads: The squads the person may post for; none of them has a race to ask about.

    Returns:
        The sentence.

    """
    if not squads:
        return "Run this in your squad's channel. You need to be in the squad, or manage its availability."
    if not any(squad.event.is_race_series for squad in squads):
        return "`/availability` only works for race series so far. This squad's event uses weekly availability."
    return "There's no upcoming race to ask about: no published stage times, or every stage has started."


def _post(
    user: User, squad: Squad, grid: AvailabilityGrid, stage: SeriesStage, *, site_url: str, now: datetime
) -> Outcome:
    """Post about a stage, or link the post that is already there.

    Args:
        user: Who ran the command.
        squad: The squad.
        grid: Its series sheet.
        stage: The stage to ask about.
        site_url: The site's address.
        now: The current time.

    Returns:
        What to tell them.

    """
    from apps.events.views import _can_manage_squad_availability, _channel_post_problem  # views imports this module

    # The claim is the same conditional UPDATE the Re-Post button makes, so a press there and
    # a command here cannot both ping the squad.
    may_ping = bool(squad.team_discord_role) and _can_manage_squad_availability(user, squad)
    pinged_before = grid.last_notified_at
    ping = may_ping and bool(
        AvailabilityGrid.objects.filter(pk=grid.pk)
        .filter(Q(last_notified_at__isnull=True) | Q(last_notified_at__lte=now - AVAILABILITY_REPOST_COOLDOWN))
        .update(last_notified_at=now)
    )
    wait = ""
    if may_ping and not ping:
        last = AvailabilityGrid.objects.values_list("last_notified_at", flat=True).get(pk=grid.pk)
        left = (last + AVAILABILITY_REPOST_COOLDOWN - now).total_seconds() / 60
        wait = f" The squad was pinged recently; you can ping it again in {_minutes(left)}."

    old = AvailabilityPost.objects.filter(grid=grid).first()
    recent = old is not None and old.stage_id == stage.pk and old.posted_at > now - AVAILABILITY_REPOST_COOLDOWN
    if not ping and recent:
        # Redrawn before it is linked, which also finds out whether it was deleted in Discord.
        if refresh_post(grid.pk) != "gone":
            return Outcome("existing", f"There's already a recent post: {_message_url(old)}{wait}")
        old = None

    embeds, components = build_post(grid, stage, posted_at=now, site_url=site_url)
    text = "**Is your availability right for the next race?** Press a button below."
    role = str(squad.team_discord_role) if ping else ""
    result = post_discord_channel_message(
        squad.discord_channel_id,
        f"<@&{role}> {text}" if role else text,
        allowed_role_ids=[role] if role else [],
        embeds=embeds,
        components=components,
    )
    if not result.ok or not result.message_id:
        if ping:
            # Nobody was reached, so the wait must not start.
            AvailabilityGrid.objects.filter(pk=grid.pk).update(last_notified_at=pinged_before)
        return Outcome("refused", f"Nothing was posted. {_channel_post_problem(result)}")

    post, _created = AvailabilityPost.objects.update_or_create(
        grid=grid,
        defaults={
            "stage": stage,
            "channel_id": squad.discord_channel_id,
            "message_id": int(result.message_id),
            "site_url": site_url,
            "posted_at": now,
        },
    )
    if old is not None:
        edit_discord_channel_message(
            old.channel_id, old.message_id, content=f"There's a newer post: {_message_url(post)}", components=[]
        )
    logfire.info(
        "Availability post sent",
        grid_id=str(grid.pk),
        squad_id=squad.pk,
        stage_id=stage.pk,
        user_id=user.pk,
        channel_id=str(squad.discord_channel_id),
        pinged=ping,
    )
    pinged = " and pinged the squad" if ping else ""
    return Outcome("posted", f"Posted{pinged}: {_message_url(post)}{wait}")


def confirm_availability(user: User, message_id: int) -> Outcome:
    """Answer a press of "Mine is right": record that the rider's answer still stands.

    Only an answer given for the race's present time can be confirmed. A rider who has not
    answered, or answered before the race moved, is sent to "Change mine".

    Args:
        user: The rider who pressed, a team member.
        message_id: The post they pressed it on.

    Returns:
        What to tell them.

    """
    post = (
        AvailabilityPost.objects.select_related("grid__squad__event", "stage").filter(message_id=message_id).first()
    )
    if post is None:
        return Outcome("refused", "This post is out of date. Look for a newer one, or run `/availability` again.")
    grid, squad, stage = post.grid, post.grid.squad, post.stage
    now = timezone.now()
    sheet_stages = list(grid.sheet_stages.all())
    sheet_stage = next((ss for ss in sheet_stages if ss.stage_id == stage.pk), None)
    outcome = _confirm(user, squad, grid, sheet_stage, sheet_stages, now=now)
    logfire.info(
        "Availability button pressed",
        grid_id=str(grid.pk),
        squad_id=squad.pk,
        stage_id=stage.pk,
        user_id=user.pk,
        outcome=outcome.status,
    )
    if outcome.status == "confirmed" or not _is_asking(grid, sheet_stage, now):
        refresh_post(grid.pk)
    return outcome


def _confirm(
    user: User,
    squad: Squad,
    grid: AvailabilityGrid,
    sheet_stage: SheetStage | None,
    sheet_stages: list[SheetStage],
    *,
    now: datetime,
) -> Outcome:
    """Decide a press, and store it when it counts.

    Args:
        user: The rider.
        squad: The squad.
        grid: Its series sheet.
        sheet_stage: The squad's time for the post's stage, or None.
        sheet_stages: Every stage on the sheet.
        now: The current time.

    Returns:
        What to tell them.

    """
    if not _is_asking(grid, sheet_stage, now):
        return Outcome("refused", "This race can no longer be answered.")
    if not squad.squad_members.filter(user=user, status=SquadMember.Status.MEMBER).exists():
        return Outcome("refused", f"Only riders in {_plain(squad.name)} can confirm their availability here.")
    verified_only = squad.event.require_race_verified_availability or grid.require_race_verified_availability
    if verified_only and not user.is_race_ready:
        return Outcome("refused", "Nothing was saved: you must be Race Verified to give availability for this event.")

    response = AvailabilityResponse.objects.filter(grid=grid, user=user).first()
    answers = (response.stage_answers or {}) if response else {}
    state = series.answer_state(answers, sheet_stage)
    if state == series.UNANSWERED:
        return Outcome("refused", "You haven't answered for this race yet. Press **Change mine** to answer.")
    if state == series.STALE:
        start = int(sheet_stage.starts_at.timestamp())
        return Outcome(
            "refused",
            f"This race moved to <t:{start}:F> after you answered. Press **Change mine** to answer for the new time.",
        )
    AvailabilityResponse.objects.filter(pk=response.pk).update(checked_at=now)
    message = f"Thanks, your answer for this race is still **{series.ANSWER(state).label}**."
    if series.needs_answer(sheet_stages, answers, after=now):
        message += " Other stages still need your answer: press **Change mine**."
    return Outcome("confirmed", message)
