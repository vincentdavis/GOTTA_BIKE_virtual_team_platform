"""What the status page says about each part of the site, and how it knows.

The rule behind all of it: **judge a source by the age of its data, not by whether our copy
succeeded.** In December 2026 zauth stopped fetching for ten days while our nightly copy from
it kept finishing without an error, so every number on the site was ten days old behind a
perfectly healthy task. ``RiderProfile.sources`` carries the time zauth itself last read each
source, and that is what decides here.

Everything in this module is the same for every viewer and holds counts only, never a name:
any signed-in member can open the page. ``site_checks`` keeps the result for a minute.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum

from constance import config
from django.apps import apps as django_apps
from django.core.cache import cache
from django.db.models import Count, Max, Min, Q
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from apps.site_status.models import SignInEvent
from apps.site_status.wording import ago, every, plural, span
from apps.zwift import client as zwift_client

CACHE_KEY = "site_status:checks"
CACHE_SECONDS = 60

DAY = timedelta(days=1)
WEEK = timedelta(days=7)
# zauth reads each club about once a day; we have no say in when, or a way to ask.
UPSTREAM_INTERVAL = DAY
# What is left for a slow run or a queue before "late" is said.
GRACE = timedelta(hours=2)
# Late this many times over is no longer late.
STOPPED_FACTOR = 3
# Failures in the last hour before sign-in, or the work zauth does, is called broken. One rider
# retrying a bad connection is not an outage, so they also have to outnumber what worked.
FAILING_COUNT = 3
# How long a ride may wait. zauth tries again about an hour after Zwift refuses it, so one that
# waits longer was refused twice, or nothing is fetching rides.
RIDE_LATE_AFTER = timedelta(hours=2)
# Hundreds of rides arrive a day, at all hours, so half a day without one is not a quiet spell.
NO_RIDES_LATE_AFTER = timedelta(hours=12)
# How long a verification may wait for a reviewer before the queue is called late.
REVIEW_LATE_AFTER = WEEK
# Runs read per task. Far more than a day of the most frequent one, retries included.
MAX_RUNS = 500


class State(StrEnum):
    """What the page says about one part of the site."""

    WORKING = "working"
    LATE = "late"
    STOPPED = "stopped"
    # For what has no schedule to be late for: signing in, and the work zauth does.
    FAILING = "failing"
    # Nothing recorded yet. Not a problem, and not counted as one.
    UNKNOWN = "unknown"


# Worst last, so a row made of several feeds takes the worst of them.
_SEVERITY = (State.WORKING, State.UNKNOWN, State.LATE, State.STOPPED, State.FAILING)


@dataclass(frozen=True)
class Check:
    """One line of the page."""

    name: str
    state: State
    # Sentences for the middle column, then the short facts beside them.
    lines: list[str] = field(default_factory=list)
    aside: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Feed:
    """How one scheduled task is getting on."""

    last: datetime | None
    interval: timedelta
    # Return values of the runs that did their job in the last day, newest first, and of the
    # newest one however old it is.
    recent: list[dict]
    latest: dict

    @property
    def state(self) -> State:
        """Judge the feed by its own schedule: two missed runs is late."""
        return state_for(self.last, late_after=self.interval * 2 + GRACE)

    def aside(self, verb: str) -> list[str]:
        """Say when it last ran, and when to expect the next one.

        Args:
            verb: What a run does, past tense: "Checked", "Copied".

        Returns:
            The lines for the right-hand column.

        """
        if self.last is None:
            return [f"Normally {every(self.interval)}"]
        lines = [f"{verb} {ago(self.last)}"]
        due_in = self.last + self.interval - timezone.now()
        if self.state == State.WORKING:
            lines.append(f"Next in about {span(due_in)}" if due_in > timedelta(minutes=1) else "Next one is due now")
        else:
            lines.append(f"Normally {every(self.interval)}")
        return lines

    def total(self, key: str) -> int | None:
        """Add up one count over the last day.

        Args:
            key: The return value's key.

        Returns:
            The total, or None when no run in the last day reported it.

        """
        counts = [run[key] for run in self.recent if isinstance(run.get(key), int)]
        return sum(counts) if counts else None


def state_for(last: datetime | None, *, late_after: timedelta) -> State:
    """Judge something by how long ago it last happened.

    Args:
        last: When it did, or None if never.
        late_after: The age at which it is late.

    Returns:
        The state.

    """
    if last is None:
        return State.UNKNOWN
    age = timezone.now() - last
    if age > late_after * STOPPED_FACTOR:
        return State.STOPPED
    return State.LATE if age > late_after else State.WORKING


def worst(*states: State) -> State:
    """Pick the state to show for something made of several parts.

    Args:
        *states: Each part's state.

    Returns:
        The most serious one.

    """
    return max(states, key=_SEVERITY.index)


def _did_its_job(result: object) -> bool:
    """Whether a run that finished without raising actually brought anything back.

    The syncs report an empty answer, a rate limit or a missing key as an ordinary return
    value, so a task recorded as successful has not necessarily fetched anything.

    Args:
        result: The task's return value.

    Returns:
        True if it did.

    """
    if not isinstance(result, dict) or result.get("error"):
        return False
    if result.get("status") in {"failed", "retrying", "rate_limited", "skipped"}:
        return False
    # The two that report an empty answer as a zero count: the profile copy and the club sync.
    return result.get("fetched") != 0 and result.get("processed") != 0


def _feed(task_name: str) -> Feed:
    """Read one scheduled task's recent history.

    Args:
        task_name: Its name in ``TASK_REGISTRY``.

    Returns:
        The feed.

    """
    from gotta_bike_platform.task_registry import TASK_REGISTRY, resolve_interval_minutes

    info = TASK_REGISTRY[task_name]
    results = django_apps.get_model("django_tasks_database", "DBTaskResult")
    runs = (
        results.objects
        .filter(task_path=info["task"].module_path, status="SUCCESSFUL", finished_at__isnull=False)
        .order_by("-finished_at")
        .values_list("finished_at", "return_value")[:MAX_RUNS]
    )
    day_ago = timezone.now() - DAY
    last, latest, recent = None, {}, []
    for finished_at, result in runs.iterator(chunk_size=50):
        if finished_at < day_ago and last is not None:
            break
        if not _did_its_job(result):
            continue
        # A club over 999 riders takes several runs; it is only checked once the last one is in.
        if last is None and result.get("status") != "paginating":
            last, latest = finished_at, result
        if finished_at >= day_ago:
            recent.append(result)
    interval = max(timedelta(minutes=resolve_interval_minutes(info)), timedelta(minutes=1))
    return Feed(last=last, interval=interval, recent=recent, latest=latest)


def source_ages() -> dict[str, datetime | None]:
    """When zauth last read each source, for a typical rider of ours.

    The middle rider rather than the newest: anybody pressing Update moves their own time, and
    one fresh rider must not hide two thousand stale ones. Riders in another club may be read
    on a different schedule or never, so only ours are asked about where we can tell.

    Returns:
        The time per source, None where no rider has one.

    """
    from apps.rider_data.models import RiderProfile

    team_id = config.ZWIFTPOWER_TEAM_ID or 0
    ours = RiderProfile.objects.filter(Q(on_zwiftpower_team=True) | Q(club_id=team_id)) if team_id else None
    profiles = ours if ours is not None and ours.exists() else RiderProfile.objects.all()

    ages: dict[str, datetime | None] = {}
    stamps: dict[str, list[datetime]] = {"zwift_api": [], "zwiftpower": [], "zwiftracing": []}
    for profile in profiles.only("zwid", "sources").iterator(chunk_size=500):
        for source, found in stamps.items():
            at = profile.source_fetched_at(source)
            if at is not None:
                found.append(at)
    for source, found in stamps.items():
        found.sort()
        ages[source] = found[(len(found) - 1) // 2] if found else None
    return ages


def _pages_state(source_age: datetime | None, copy_interval: timedelta) -> State:
    """Judge numbers that reach the site through zauth and then the nightly copy.

    Args:
        source_age: When zauth last read the source, for a typical rider.
        copy_interval: How often profiles are copied from zauth.

    Returns:
        The state.

    """
    return state_for(source_age, late_after=UPSTREAM_INTERVAL + copy_interval + GRACE)


def _age_line(what: str, source_age: datetime, state: State) -> str:
    """Say how old those numbers are, and what is normal when they are late.

    Args:
        what: Where or what the numbers are, plural: "Event and profile pages".
        source_age: When zauth last read the source, for a typical rider.
        state: What ``_pages_state`` made of it.

    Returns:
        The sentence.

    """
    if state == State.WORKING:
        return f"{what}: numbers from {ago(source_age)}"
    return (
        f"{what} may be out of date: their numbers are from {ago(source_age)}, "
        f"and normally arrive {every(UPSTREAM_INTERVAL)}"
    )


def _zwift_check(source_age: datetime | None, copy_interval: timedelta) -> Check:
    """Count the members who linked Zwift and judge how fresh Zwift's own numbers are.

    Zwift gives us these only for riders who linked their account, and only through zauth, so
    unlike the other two there is no roster of our own beside them.

    Args:
        source_age: When zauth last read Zwift, for a typical linked rider.
        copy_interval: How often profiles are copied from zauth.

    Returns:
        The check.

    """
    from apps.accounts.models import User
    from apps.team.kits import zauth_verified_q

    linked = User.objects.filter(zauth_verified_q(), is_active=True).count()
    state = _pages_state(source_age, copy_interval)
    lines = [f"{plural(linked, 'member')} with a linked Zwift account"]
    if source_age is not None:
        lines.append(_age_line("Racing scores, weights and zFTP", source_age, state))
    return Check(name="Zwift", state=state, lines=lines)


def _source_check(name: str, feed: Feed, source_age: datetime | None, copy_interval: timedelta, members: str) -> Check:
    """Build the line for ZwiftPower or Zwift Racing, which reach the site by two roads.

    The roster and the category roles come from our own sync. Event, squad and profile pages
    come through zauth, which reads the source on its own schedule and is then copied nightly.
    Either can stop without the other, so both are said.

    Args:
        name: The source, as members know it.
        feed: Our own sync of it.
        source_age: When zauth last read it, for a typical rider.
        copy_interval: How often profiles are copied from zauth.
        members: The sentence counting the club.

    Returns:
        The check.

    """
    pages = _pages_state(source_age, copy_interval)
    lines = [members]
    changed = feed.total("changed")
    if changed is not None:
        lines.append(f"{plural(changed, 'change')} to rider numbers in the last 24 hours")
    if source_age is not None:
        lines.append(_age_line("Event and profile pages", source_age, pages))
    if feed.state in (State.LATE, State.STOPPED):
        lines.append("The team roster may be out of date")
    # An empty side is no news about the other one.
    known = [state for state in (feed.state, pages) if state != State.UNKNOWN]
    return Check(
        name=name,
        state=worst(*known) if known else State.UNKNOWN,
        lines=lines,
        aside=feed.aside("Roster checked"),
    )


def sign_in_check() -> Check:
    """Judge signing in by how the last hour's attempts ended.

    Somebody turned away -- not in the Discord server, or an unverified email -- is sign-in
    doing its job, so those are shown apart and never make it look broken.

    Returns:
        The check.

    """
    outcome = SignInEvent.Outcome
    now = timezone.now()

    def tally(since: datetime) -> dict[str, int]:
        rows = SignInEvent.objects.filter(at__gte=since).order_by().values_list("outcome").annotate(Count("pk"))
        return dict(rows)

    hour, day = tally(now - timedelta(hours=1)), tally(now - DAY)
    last = SignInEvent.objects.filter(outcome=outcome.SUCCESS).aggregate(at=Max("at"))["at"]
    if last is None and not day:
        return Check(name="Signing in", state=State.UNKNOWN, lines=["No sign-ins counted yet"])

    failed = hour.get(outcome.FAILED, 0)
    failing = failed >= FAILING_COUNT and failed > hour.get(outcome.SUCCESS, 0)

    def sentence(label: str, counts: dict[str, int]) -> str:
        text = f"{label}: {counts.get(outcome.SUCCESS, 0)} signed in, {counts.get(outcome.FAILED, 0)} failed"
        reasons = [
            f"{counts[reason]} {words}"
            for reason, words in (
                (outcome.NOT_MEMBER, "not in our Discord"),
                (outcome.EMAIL_UNVERIFIED, "unverified email"),
            )
            if counts.get(reason)
        ]
        turned_away = sum(counts.get(reason, 0) for reason in SignInEvent.TURNED_AWAY)
        return f"{text}, {turned_away} turned away ({', '.join(reasons)})" if reasons else text

    return Check(
        name="Signing in",
        state=State.FAILING if failing else State.WORKING,
        lines=[sentence("Last hour", hour), sentence("Last 24 hours", day)],
        aside=[f"Last sign-in {ago(last)}"] if last else [],
    )


def _zwiftpower_check(source_age: datetime | None, copy_interval: timedelta) -> Check:
    """Count the ZwiftPower club and judge how fresh its numbers are.

    Returns:
        The check.

    """
    from apps.zwiftpower.models import ZPTeamRiders

    week_ago = timezone.now() - WEEK
    counts = ZPTeamRiders.objects.aggregate(
        members=Count("pk", filter=Q(date_left__isnull=True)),
        joined=Count("pk", filter=Q(date_left__isnull=True, date_created__gte=week_ago)),
        left=Count("pk", filter=Q(date_left__gte=week_ago)),
    )
    members = (
        f"{plural(counts['members'], 'rider')} in the club, "
        f"{counts['joined']} joined and {counts['left']} left this week"
    )
    return _source_check("ZwiftPower", _feed("update_team_riders"), source_age, copy_interval, members)


def _zwiftracing_check(source_age: datetime | None, copy_interval: timedelta) -> Check:
    """Count the Zwift Racing club and judge how fresh its numbers are.

    Returns:
        The check.

    """
    from apps.rider_data.services import zwiftracing_club

    members = f"{plural(zwiftracing_club().count(), 'rider')} in the club"
    return _source_check("Zwift Racing", _feed("sync_zr_riders"), source_age, copy_interval, members)


def _profiles_check(feed: Feed) -> Check:
    """Report the nightly copy of rider profiles from the zauth service.

    Returns:
        The check.

    """
    lines = []
    fetched, changed = feed.latest.get("fetched"), feed.latest.get("changed")
    if isinstance(fetched, int):
        line = f"{plural(fetched, 'profile')} in the last copy from our Zwift data service"
        lines.append(f"{line}, {changed:,} with new numbers" if isinstance(changed, int) else line)
    return Check(
        name="Rider profiles",
        state=feed.state,
        lines=lines or ["Nothing copied yet"],
        aside=feed.aside("Copied"),
    )


def _rides_check(rides: dict) -> Check:
    """Report the rides Zwift sends zauth, which fill Recent Activities on a member's profile.

    Args:
        rides: The ``rides`` part of what zauth says about itself.

    Returns:
        The check.

    """
    last, oldest = (parse_datetime(rides[key] or "") for key in ("last_received_at", "oldest_waiting_at"))
    lines = [f"{plural(rides['stored_24h'], 'ride')} stored in the last 24 hours"]
    if oldest is not None:
        lines.append(f"{rides['waiting']:,} waiting to be fetched, the oldest for {span(timezone.now() - oldest)}")
    waiting_too_long = oldest is not None and timezone.now() - oldest > RIDE_LATE_AFTER
    state = state_for(last, late_after=NO_RIDES_LATE_AFTER)
    return Check(
        name="Rides",
        state=worst(state, State.LATE) if waiting_too_long else state,
        lines=lines,
        aside=[f"Last one arrived {ago(last)}"] if last else [],
    )


def _data_service_check(tasks: dict | None) -> Check:
    """Report the background work zauth does: rides, sign-ups, imports and rider numbers.

    Args:
        tasks: The ``tasks`` part of what zauth says about itself, or None when it did not answer.

    Returns:
        The check.

    """
    name = "Zwift data service"
    if tasks is None:
        return Check(name=name, state=State.FAILING, lines=["It did not answer just now"])
    broken = tasks["failed_1h"] >= FAILING_COUNT and tasks["failed_1h"] > tasks["succeeded_1h"]
    return Check(
        name=name,
        state=State.FAILING if broken else State.WORKING,
        lines=[f"{plural(tasks['failed_7d'], 'background task')} failed in the last 7 days"],
    )


def _data_service_checks() -> list[Check]:
    """Ask zauth how it is getting on.

    Returns:
        Its lines of the page, or none where no zauth is set up.

    """
    if not zwift_client.is_configured():
        return []
    status = zwift_client.get_service_status()
    if status is None:
        return [_data_service_check(None)]
    return [_rides_check(status["rides"]), _data_service_check(status["tasks"])]


def _roles_check() -> Check | None:
    """Report the syncs that hand out Discord roles.

    Returns:
        The check, or None when no role is set up to be synced.

    """
    from apps.rider_data.models import ZR_TIERS

    settings = {
        "sync_race_ready_roles": config.RACE_READY_ROLE_ID,
        "sync_new_member_roles": config.NEW_MEMBER_ROLE_ID,
        "sync_zr_category_roles": any(getattr(config, f"ZR_ROLE_{tier.upper()}") for tier in ZR_TIERS),
    }
    feeds = [_feed(task) for task, configured in settings.items() if configured]
    if not feeds:
        return None
    added = sum(feed.total("added") or 0 for feed in feeds)
    removed = sum(feed.total("removed") or 0 for feed in feeds)
    # The one furthest behind speaks for the row.
    slowest = max(feeds, key=lambda feed: _SEVERITY.index(feed.state))
    return Check(
        name="Discord roles",
        state=slowest.state,
        lines=[f"{plural(added, 'role')} added and {removed} removed in the last 24 hours"],
        aside=slowest.aside("Checked"),
    )


def _reviews_check() -> Check:
    """Report the queue of race verifications waiting for a person.

    Returns:
        The check.

    """
    from apps.team.models import RaceReadyRecord

    pending = Q(status=RaceReadyRecord.Status.PENDING)
    queue = RaceReadyRecord.objects.aggregate(
        waiting=Count("pk", filter=pending),
        oldest=Min("date_created", filter=pending),
        reviewed=Max("reviewed_date"),
    )
    if queue["waiting"]:
        waited = timezone.now() - queue["oldest"]
        line = f"{queue['waiting']} waiting, the oldest for {span(waited)}"
        state = State.LATE if waited > REVIEW_LATE_AFTER else State.WORKING
    else:
        line, state = "Nothing waiting", State.WORKING
    return Check(
        name="Verification reviews",
        state=state,
        lines=[line],
        aside=[f"Last review {ago(queue['reviewed'])}"] if queue["reviewed"] else [],
    )


def site_checks() -> list[Check]:
    """Build every line of the page, at most once a minute per process.

    Returns:
        The checks, in page order.

    """
    cached = cache.get(CACHE_KEY)
    if cached is not None:
        return cached
    profiles = _feed("sync_rider_profiles")
    ages = source_ages()
    checks = [
        sign_in_check(),
        _zwift_check(ages["zwift_api"], profiles.interval),
        _zwiftpower_check(ages["zwiftpower"], profiles.interval),
        _zwiftracing_check(ages["zwiftracing"], profiles.interval),
        *_data_service_checks(),
        _profiles_check(profiles),
        _roles_check(),
        _reviews_check(),
    ]
    checks = [check for check in checks if check is not None]
    cache.set(CACHE_KEY, checks, CACHE_SECONDS)
    return checks


def public_sign_in_state() -> State:
    """Judge signing in for the help page, which anybody can open: one word, no counts.

    "Working" there is a claim about other people's sign-ins, so it needs one to have worked
    in the last day. A quiet site says nothing instead.

    Returns:
        FAILING, WORKING, or UNKNOWN when there is nothing to go on.

    """
    if sign_in_check().state == State.FAILING:
        return State.FAILING
    worked = SignInEvent.objects.filter(outcome=SignInEvent.Outcome.SUCCESS, at__gte=timezone.now() - DAY).exists()
    return State.WORKING if worked else State.UNKNOWN


def failed_task_count() -> int:
    """Count background tasks that raised in the last day, for admins.

    Returns:
        The count.

    """
    results = django_apps.get_model("django_tasks_database", "DBTaskResult")
    return results.objects.filter(status="FAILED", finished_at__gte=timezone.now() - DAY).count()
