"""Who earns a squad's Discord roles, when one role is shared by several squads.

A Discord role is one thing in Discord however many squads point at it. Events share
them on purpose: one captain role for every squad's captains, or next season's event
set up on this season's squad roles. So "should this rider hold the role?" is asked of
every squad that uses it, not of one:

* the squad role is earned by riding in, or leading, any squad using it as its squad role,
  and by being the Directeur Sportif (DS) of a race that squad has not finished yet;
* the captain role by captaining or vice-captaining any squad using it as its captain role
  (who may hold one *without* earning it here is ``captain_roles.may_hold``);
* the region role by riding in any squad using it as its region role.

Only squads of events that have not ended count. An ended event's rosters stay in the
database, and counting them would keep a reused role on nearly everyone for good. A DS
counts until their race is over (``series.race_is_over``), whatever the event's dates, and
then until the daily sweep has taken back a role we gave them.

Holding a squad's captain role also lets someone manage that squad
(``views._can_manage_squad_availability``), but only while that squad is the only one
in its event using the role. A shared captain role says "is a captain", not "captains
this squad", so then only the squad's named captains and vice captains manage it.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from typing import TYPE_CHECKING

from django.db.models import Q
from django.utils import timezone

from apps.events import series
from apps.events.models import Event, SlotDS, Squad, SquadMember

if TYPE_CHECKING:
    from collections.abc import Iterable

#: Which Squad field holds each kind of role.
ROLE_FIELDS = {"squad": "team_discord_role", "captain": "discord_captain_role", "region": "region_role"}


def live_events():
    """Return events that have not ended (ending today still counts).

    Returns:
        An Event queryset.

    """
    return Event.objects.filter(end_date__gte=timezone.localdate())


def live_squads():
    """Return squads of events that have not ended (ending today still counts).

    Returns:
        A Squad queryset.

    """
    return Squad.objects.filter(event__end_date__gte=timezone.localdate())


def _role_ids(role_ids: Iterable) -> set[int]:
    """Clean up a list of role ids.

    Returns:
        The ids as ints, without blanks and zeros.

    """
    return {int(role_id) for role_id in role_ids if role_id and str(role_id) != "0"}


def current_ds(role_ids: Iterable, *, until_swept: bool = False) -> list[SlotDS]:
    """Return the DS assignments whose race is not over, on squads using these squad roles.

    Args:
        role_ids: Discord role ids, as ints or strings; blanks and zeros are skipped.
        until_swept: Also return those of finished races whose role we gave and the daily
            sweep (``tasks.remove_expired_ds_roles``) has yet to take back.

    Returns:
        The assignments, with their race and squad loaded.

    """
    ids = _role_ids(role_ids)
    if not ids:
        return []
    now = timezone.now()
    wanted = Q(selection__slot_date__gte=(now - series.RACE_OVER_AFTER).date())
    if until_swept:
        wanted |= Q(role_was_assigned=True, role_removed_at__isnull=True)
    found = SlotDS.objects.filter(wanted, selection__grid__squad__team_discord_role__in=ids).select_related(
        "selection__grid__squad"
    )
    return [
        ds
        for ds in found
        if (until_swept and ds.role_was_assigned and ds.role_removed_at is None)
        or not series.race_is_over(ds.selection.race_datetime_utc, now)
    ]


def earners(role_ids: Iterable, kind: str) -> dict[str, set[int]]:
    """Map each role to the users who earn it: from a squad of an event not ended, or as DS.

    Args:
        role_ids: Discord role ids, as ints or strings; blanks and zeros are skipped.
        kind: "squad", "captain" or "region" -- which squad field the roles sit in.

    Returns:
        Role id (as a string) -> user ids. Roles nobody earns are absent.

    """
    found = _roster_earners(role_ids, kind)
    if kind == "squad":
        for ds in current_ds(role_ids, until_swept=True):
            found[str(ds.selection.grid.squad.team_discord_role)].add(ds.user_id)
    return found


def _roster_earners(role_ids: Iterable, kind: str) -> dict[str, set[int]]:
    """Map each role to the users whose place in a squad earns it, leaving DSs out.

    Args:
        role_ids: As :func:`earners`.
        kind: As :func:`earners`.

    Returns:
        As :func:`earners`.

    """
    field = ROLE_FIELDS[kind]
    ids = _role_ids(role_ids)
    found: dict[str, set[int]] = defaultdict(set)
    if not ids:
        return found
    squads = live_squads().filter(**{f"{field}__in": ids})
    if kind in ("squad", "region"):
        for role_id, user_id in SquadMember.objects.filter(
            squad__in=squads, status=SquadMember.Status.MEMBER
        ).values_list(f"squad__{field}", "user_id"):
            found[str(role_id)].add(user_id)
    if kind in ("squad", "captain"):
        for relation in (Squad.captains.through, Squad.vice_captains.through):
            for role_id, user_id in relation.objects.filter(squad__in=squads).values_list(f"squad__{field}", "user_id"):
                found[str(role_id)].add(user_id)
    return found


def still_earns(user, role_id, kind: str) -> bool:
    """Say whether a user still earns a role, after the change that may have ended it.

    Call it once the membership or captaincy has already been removed, so the answer
    reflects what is left.

    Args:
        user: The rider.
        role_id: The Discord role id.
        kind: "squad", "captain" or "region".

    Returns:
        True if some squad of an event that has not ended still gives them the role, or a
        race still to come does, as its DS.

    """
    return bool(role_id) and user.pk in earners([role_id], kind).get(str(role_id), set())


def rides_or_leads(user, role_id) -> bool:
    """Say whether a user earns a squad role by their place in a squad, not only as a DS.

    Args:
        user: The rider.
        role_id: The Discord role id.

    Returns:
        True if they ride in or lead a squad using it, of an event that has not ended.

    """
    return bool(role_id) and user.pk in _roster_earners([role_id], "squad").get(str(role_id), set())


def shared_captain_roles(squads: Iterable[Squad]) -> set[str]:
    """Return the captain roles used by more than one of these squads.

    Args:
        squads: One event's squads.

    Returns:
        Role ids, as strings.

    """
    counts = Counter(str(squad.discord_captain_role) for squad in squads if squad.discord_captain_role)
    return {role_id for role_id, count in counts.items() if count > 1}


def captain_role_manages(user, squad: Squad, shared: set[str] | None = None) -> bool:
    """Say whether holding the squad's captain role lets this user manage the squad.

    Only while no other squad of the event uses the same role; see the module docstring.

    Args:
        user: The user.
        squad: The squad.
        shared: ``shared_captain_roles`` for the squad's event, when the caller already has
            it; otherwise it is looked up.

    Returns:
        True if the user holds the squad's captain role and the role is the squad's own.

    """
    role_id = squad.discord_captain_role
    if not role_id or not user.has_discord_role(role_id):
        return False
    if shared is not None:
        return str(role_id) not in shared
    return not Squad.objects.filter(event_id=squad.event_id, discord_captain_role=role_id).exclude(pk=squad.pk).exists()
