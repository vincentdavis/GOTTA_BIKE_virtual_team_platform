"""Who may hold an event's captain roles, and who holds one while captaining nothing.

An event's captain roles are often shared: one general role for every captain, or one per
region. Captains tend to hold several of them, so holding a *shared* captain role is fine
for anyone who captains, or vice-captains, any squad of the event, whichever of those
roles their own squad is set to. A captain role only one squad uses is stricter, because
holding it lets you manage that squad (``squad_roles.captain_role_manages``): only that
squad's own leaders may.

"May hold" is not "should hold". A squad gives its leaders its own captain role and no
other, so what is *missing* is still asked of ``squad_roles`` and never of this module;
using this for that would report every captain as missing the other regions' roles.

Someone holding a captain role while captaining nothing is one person's question, not a
squad's, so Manage Squads names them once in a banner (``review``) rather than on every
card using the role. An admin answers it there: remove the role, or keep it
(``KeptCaptainRole``), which stops the question for the rest of the event.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from functools import reduce
from operator import or_
from typing import TYPE_CHECKING

from django.db.models import Q

from apps.accounts.models import User
from apps.events import signup_status, squad_roles
from apps.events.models import Event, KeptCaptainRole, Squad, SquadMember
from apps.events.timezone_roles import mapped_roles

if TYPE_CHECKING:
    from collections.abc import Iterable

# The other jobs a captain role can turn out to have, in the order they are mentioned.
RIDERS, COORDINATOR, HEAD_CAPTAIN, SQUAD_COORDINATOR = "riders", "coordinator", "head captain", "squad coordinator"
_USE_PHRASES = {
    COORDINATOR: "a coordinator role",
    HEAD_CAPTAIN: "the head captain role",
    SQUAD_COORDINATOR: "a squad's coordinator role",
    RIDERS: "given to riders",
}


@dataclass
class Role:
    """A captain role, for display and for acting on."""

    id: str
    name: str  # blank when the role has not been synced


@dataclass
class Holder:
    """Someone holding captain roles while captaining no squad of the event."""

    user: User
    roles: list[Role] = field(default_factory=list)
    rides_for: list[Squad] = field(default_factory=list)  # one with no captain may just need them assigned
    focused: bool = False  # where the keyboard focus goes when the banner is redrawn


@dataclass
class Clash:
    """A captain role with another job, so holding it says nothing about captaining."""

    role: Role
    squads: list[Squad]
    uses: set[str]  # what else it is: any of RIDERS, COORDINATOR, HEAD_CAPTAIN, SQUAD_COORDINATOR

    @property
    def also(self) -> str:
        """What else the role is, to follow "It is also"."""
        return " and ".join(phrase for use, phrase in _USE_PHRASES.items() if use in self.uses)

    @property
    def coordinators(self) -> bool:
        """Whether it is one of the event's coordinator roles."""
        return COORDINATOR in self.uses

    @property
    def head_captain(self) -> bool:
        """Whether it is the event's head captain role."""
        return HEAD_CAPTAIN in self.uses

    @property
    def opens(self) -> str:
        """What everyone holding the role can manage: "event", "squad" or nothing extra ("")."""
        if self.uses & {COORDINATOR, HEAD_CAPTAIN}:
            return "event"
        return "squad" if len(self.squads) == 1 else ""


@dataclass
class Review:
    """What the Manage Squads banner shows."""

    strays: list[Holder] = field(default_factory=list)
    kept: list[Holder] = field(default_factory=list)
    clashes: list[Clash] = field(default_factory=list)
    leaderless: list[Squad] = field(default_factory=list)

    @property
    def opening(self) -> list[Clash]:
        """The clashes that let people manage squads they do not captain."""
        return [clash for clash in self.clashes if clash.opens]


def _leader_ids(squad: Squad) -> set[int]:
    return {user.pk for user in squad.captains.all()} | {user.pk for user in squad.vice_captains.all()}


def _by_role(squads: Iterable[Squad]) -> dict[str, list[Squad]]:
    """Group squads by their captain role.

    Returns:
        Role id (as a string) -> the squads using it as their captain role.

    """
    found: dict[str, list[Squad]] = defaultdict(list)
    for squad in squads:
        if squad.discord_captain_role:
            found[str(squad.discord_captain_role)].append(squad)
    return found


def may_hold(squads: Iterable[Squad]) -> dict[str, set[int]]:
    """Say who may hold each captain role without it being a mistake.

    Args:
        squads: Every squad of one event, with ``captains`` and ``vice_captains``
            prefetched. Given only some, a shared role looks like one squad's own.

    Returns:
        Captain role id (as a string) -> user ids.

    """
    squads = list(squads)
    by_role = _by_role(squads)
    every_leader = {user_id for squad in squads for user_id in _leader_ids(squad)}
    # Captains of another running event's squads on the same role hold it for that event.
    allowed = squad_roles.earners(by_role, "captain")
    for role_id, using in by_role.items():
        allowed[role_id] |= every_leader if len(using) > 1 else _leader_ids(using[0])
    for role_id, user_id in KeptCaptainRole.objects.filter(
        event__in={squad.event_id for squad in squads}, role_id__in=[int(role_id) for role_id in by_role]
    ).values_list("role_id", "user_id"):
        allowed[str(role_id)].add(user_id)
    return allowed


def other_uses(squads: Iterable[Squad]) -> dict[str, set[str]]:
    """Say which of the squads' captain roles have another job, and what it is.

    None should: holding the role then says nothing about captaining, and taking it off
    someone would take away what they ride with or coordinate with. Being one of the
    event's coordinator roles, or its head captain role, also lets everyone holding it
    manage every squad of the event (``views._can_manage_event_squads``).

    A role is given to riders when this event, or another not yet over, uses it as a squad
    or region role, as the event's own role, or as a timezone's role.

    Args:
        squads: Every squad of one event.

    Returns:
        Captain role id (as a string) -> its other uses. Roles with none are absent.

    """
    by_role = _by_role(squads)
    if not by_role:
        return {}
    ids = [int(role_id) for role_id in by_role]
    event_id = next(iter(by_role.values()))[0].event_id
    events = Event.objects.filter(Q(pk__in=squad_roles.live_events().values("pk")) | Q(pk=event_id))
    uses: dict[str, set[str]] = defaultdict(set)
    for column in ("team_discord_role", "region_role"):
        for role_id in Squad.objects.filter(event__in=events, **{f"{column}__in": ids}).values_list(column, flat=True):
            uses[str(role_id)].add(RIDERS)
    for event in events:
        for role_id in (event.event_role, *mapped_roles(event).values()):
            uses[str(role_id)].add(RIDERS)
        if event.pk == event_id:
            uses[str(event.head_captain_role_id)].add(HEAD_CAPTAIN)
            for role_id in event.coordinator_role_ids or []:
                uses[str(role_id)].add(COORDINATOR)
    for squad in squads:
        # Normally one of the event's coordinator roles, which says it already.
        role_id = str(squad.regional_coordinator_role)
        if COORDINATOR not in uses[role_id]:
            uses[role_id].add(SQUAD_COORDINATOR)
    return {role_id: uses[role_id] for role_id in by_role if uses.get(role_id)}


def display_name(user: User) -> str:
    """Pick the name an admin knows someone by.

    Returns:
        Their full name, else their Discord name, else their username.

    """
    return user.get_full_name() or user.discord_username or user.username


def review(event: Event, squads: Iterable[Squad]) -> Review:
    """Find who holds one of the event's captain roles while captaining none of its squads.

    Reads the roles the bot last reported (``User.discord_roles``), never Discord itself.
    Riders who have left the Discord server hold nothing, so they are left out.

    Args:
        event: The event.
        squads: All of its squads, with ``captains`` and ``vice_captains`` prefetched.

    Returns:
        The people to ask about, those already answered with "keep", the captain roles
        with another job (left out of both lists), and the squads nobody captains.

    """
    from apps.team.models import DiscordRole

    squads = list(squads)
    by_role = _by_role(squads)
    found = Review(leaderless=[squad for squad in squads if not _leader_ids(squad)])
    if not by_role:
        return found

    names = dict(DiscordRole.objects.filter(role_id__in=by_role).values_list("role_id", "name"))
    clashing = other_uses(squads)
    found.clashes = [Clash(Role(role, names.get(role, "")), by_role[role], uses) for role, uses in clashing.items()]

    roles = set(by_role) - set(clashing)
    if not roles:
        return found
    every_leader = {user_id for squad in squads for user_id in _leader_ids(squad)}
    earned = squad_roles.earners(roles, "captain")
    kept = set(
        KeptCaptainRole.objects.filter(event=event, role_id__in=[int(role) for role in roles]).values_list(
            "user_id", "role_id"
        )
    )
    holders = list(
        User.objects.filter(reduce(or_, (Q(discord_roles__has_key=role) for role in roles))).exclude(
            pk__in=every_leader
        )
    )
    departed = signup_status.departed_user_ids(holders)
    for user in sorted(holders, key=lambda user: display_name(user).lower()):
        if user.pk in departed:
            continue
        asked, answered = Holder(user), Holder(user)
        for role in sorted(roles & set(user.discord_roles), key=lambda role: names.get(role, role)):
            if user.pk in earned.get(role, ()):
                continue
            holder = answered if (user.pk, int(role)) in kept else asked
            holder.roles.append(Role(role, names.get(role, "")))
        if asked.roles:
            found.strays.append(asked)
        if answered.roles:
            found.kept.append(answered)

    squad_by_pk = {squad.pk: squad for squad in squads}
    asked_by_user = {holder.user.pk: holder for holder in found.strays}
    for user_id, squad_id in SquadMember.objects.filter(
        squad__in=squads, user__in=asked_by_user, status=SquadMember.Status.MEMBER
    ).values_list("user_id", "squad_id"):
        asked_by_user[user_id].rides_for.append(squad_by_pk[squad_id])
    return found
