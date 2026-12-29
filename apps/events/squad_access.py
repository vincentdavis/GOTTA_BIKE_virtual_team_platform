"""Check that everyone on a squad holds the Discord roles it gives, and nobody else does.

Manage Squads shows the answer on each squad card ("Discord access"), and the Grant
missing button hands out the roles it finds missing.

What a squad gives, and to whom, mirrors what joining does:

* the squad role and the region role go to every rider on the roster;
* the captain role goes to its captains and vice captains.

It reads the roles the bot has reported for each rider (``User.discord_roles``), never
Discord itself, so opening the page costs no Discord calls. The bot reports role changes
as they happen, and the periodic member sync catches anything it missed.

A rider who has left the team's Discord server is counted on their own: they hold no
roles and none can be given to them until they rejoin.

Two kinds of extra holder are flagged, because both open something up: someone with the
squad role who is not on the squad can read its channel, and someone with a captain role
only this squad uses can manage the squad. A squad role can be shared, so "belongs" asks
of every squad using it, in any event not yet over (``squad_roles``).

A *shared* captain role opens nothing by itself, so who holds one is not this squad's
problem and is left off its card. Manage Squads asks about those people once, in the
banner above the squads (``captain_roles.review``).
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from functools import reduce
from operator import or_

from django.db.models import Q

from apps.accounts.models import User
from apps.events import captain_roles, signup_status, squad_roles

# How many names a row spells out before it says "+N more".
NAMES_SHOWN = 3


@dataclass
class Grant:
    """One role to give one rider."""

    user: User
    role_id: str
    role_name: str


@dataclass
class Row:
    """One line of the card's Discord access box."""

    label: str
    ok: bool | None  # None: could not be checked
    summary: str
    names: str = ""


@dataclass
class SquadAccess:
    """Everything the card shows, plus what Grant missing would do."""

    rows: list[Row] = field(default_factory=list)
    issues: int = 0
    grants: list[Grant] = field(default_factory=list)


def _name(user: User) -> str:
    return user.get_full_name() or user.discord_username or user.username


def _names(users: list[User]) -> str:
    names = sorted(_name(user) for user in users)
    shown = ", ".join(names[:NAMES_SHOWN])
    if len(names) > NAMES_SHOWN:
        shown += f" +{len(names) - NAMES_SHOWN} more"
    return shown


def _holder_check(label: str, role_id: str, role_name: str, should_hold: list[User], access: SquadAccess) -> None:
    """Add a "who should hold this role and does" row, and the grants it calls for."""
    missing = [user for user in should_hold if not user.has_discord_role(role_id)]
    held = len(should_hold) - len(missing)
    summary = f"{held} of {len(should_hold)}"
    access.rows.append(Row(label, not missing, summary, f"missing: {_names(missing)}" if missing else ""))
    access.issues += len(missing)
    access.grants.extend(Grant(user, role_id, role_name) for user in missing)


def annotate(squads, members_by_squad: dict, *, role_names: dict, public_channel_ids: set[str] | None) -> None:
    """Set ``squad.access`` (a SquadAccess, or None when the squad uses no roles) on each squad.

    The number of queries is the same however many squads there are.

    Args:
        squads: An event's squads, with ``captains`` and ``vice_captains`` prefetched.
            Pass every squad of the event: a role two squads share is shared by both
            rosters, and checking one squad alone would call the other's riders outsiders.
        members_by_squad: squad pk -> ``[{"user": User, "departed": bool}, ...]`` for
            riders on the roster, as ``_enrich_squad_members`` builds it.
        role_names: Discord role id -> name, for the names stored when granting.
        public_channel_ids: Channels the whole server can read, or None when Discord
            could not be asked.

    """
    squads = list(squads)
    leaders_by_squad = {
        squad.pk: list({user.pk: user for user in [*squad.captains.all(), *squad.vice_captains.all()]}.values())
        for squad in squads
    }
    departed_leaders = signup_status.departed_user_ids(
        user for leaders in leaders_by_squad.values() for user in leaders
    )

    # Who may hold each squad role: every rider and leader of every squad using it.
    may_hold_squad_role: dict[str, set[int]] = defaultdict(set)
    for squad in squads:
        leader_ids = {user.pk for user in leaders_by_squad[squad.pk]}
        if squad.team_discord_role:
            role = str(squad.team_discord_role)
            may_hold_squad_role[role] |= leader_ids | {m["user"].pk for m in members_by_squad.get(squad.pk, [])}

    # And every squad of any other event not yet over that uses the same role: next
    # season's event may be set up on this season's roles while this one is still running.
    for role, user_ids in squad_roles.earners(list(may_hold_squad_role), "squad").items():
        may_hold_squad_role[role] |= user_ids

    # Captain roles only one squad uses: holding one lets you manage that squad.
    may_hold_captain_role = captain_roles.may_hold(squads)
    shared_captain = squad_roles.shared_captain_roles(squads)
    clashing = captain_roles.other_uses(squads)

    roles = set(may_hold_squad_role) | (set(may_hold_captain_role) - shared_captain - set(clashing))
    holders_by_role: dict[str, list[User]] = defaultdict(list)
    if roles:
        for user in User.objects.filter(reduce(or_, (Q(discord_roles__has_key=role) for role in roles))):
            for role in roles & set(user.discord_roles or {}):
                holders_by_role[role].append(user)

    for squad in squads:
        members = members_by_squad.get(squad.pk, [])
        leaders = leaders_by_squad[squad.pk]
        if not (squad.team_discord_role or squad.region_role or squad.discord_captain_role or squad.discord_channel_id):
            squad.access = None
            continue

        access = SquadAccess()
        on_server = [m["user"] for m in members if not m["departed"]]
        leaders_on_server = [user for user in leaders if user.pk not in departed_leaders]

        if squad.team_discord_role:
            role = str(squad.team_discord_role)
            _holder_check("Squad role", role, role_names.get(role) or squad.name, on_server, access)
        if squad.region_role:
            role = str(squad.region_role)
            _holder_check("Region role", role, role_names.get(role) or f"Region role {role}", on_server, access)
        if squad.discord_captain_role:
            role = str(squad.discord_captain_role)
            _holder_check(
                "Captain role", role, role_names.get(role) or f"{squad.name} Captain", leaders_on_server, access
            )

        if squad.team_discord_role:
            role = str(squad.team_discord_role)
            extra = [user for user in holders_by_role[role] if user.pk not in may_hold_squad_role[role]]
            access.rows.append(
                Row("Squad role, not on squad", not extra, str(len(extra)) if extra else "none", _names(extra))
            )
            access.issues += len(extra)
        if squad.discord_captain_role and str(squad.discord_captain_role) not in shared_captain:
            role = str(squad.discord_captain_role)
            if role in clashing:
                # Naming every holder would bury the point: the role itself is the mistake.
                clash = captain_roles.Clash(captain_roles.Role(role, ""), [squad], clashing[role])
                reach = "every squad" if clash.opens == "event" else "this squad"
                access.rows.append(
                    Row("Captain role clash", False, f"also {clash.also}", f"anyone with it can manage {reach}")
                )
                access.issues += 1
                extra = []
            else:
                extra = [user for user in holders_by_role[role] if user.pk not in may_hold_captain_role[role]]
            if extra:
                access.rows.append(Row("Captain role, not a leader", False, str(len(extra)), _names(extra)))
                access.issues += len(extra)

        gone = [m["user"] for m in members if m["departed"]]
        gone += [user for user in leaders if user.pk in departed_leaders and user not in gone]
        if gone:
            access.rows.append(Row("Left the Discord server", False, str(len(gone)), _names(gone)))
            access.issues += len(gone)

        if squad.discord_channel_id:
            if public_channel_ids is None:
                access.rows.append(Row("Channel", None, "couldn't check"))
            elif str(squad.discord_channel_id) in public_channel_ids:
                access.rows.append(Row("Channel", False, "whole server can see it"))
                access.issues += 1
            else:
                access.rows.append(Row("Channel", True, "private"))

        squad.access = access
