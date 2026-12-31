"""Context processors for team app."""

import time
from typing import TYPE_CHECKING

import logfire
from django.core.cache import cache

from apps.team.models import RaceReadyRecord
from apps.team.reminder_banners import OWN_BANNER, SQUAD_BANNER, is_hidden
from apps.team.services import records_decidable_by

if TYPE_CHECKING:
    from django.http import HttpRequest

# v2: counts only records the reviewer may DECIDE (Other needs an admin, Power may need the team),
# not every record they may open. A new meaning, so a new key.
PENDING_VERIFICATION_CACHE_PREFIX = "pending_verification_count:v2"
PENDING_VERIFICATION_CACHE_TIMEOUT = 60  # seconds

# v2: a weight record the rider's OTHER weight record supersedes no longer warns, where the
# category accepts either one. v3: nor does a type a renewal awaiting review has answered. v4: a
# required verification that has just expired warns too, and the payload says what it is about.
# A different set of warnings each time, so a different key.
EXPIRING_VERIFICATION_CACHE_PREFIX = "expiring_verifications:v4"
EXPIRING_VERIFICATION_CACHE_TIMEOUT = 360  # seconds
#: Session key: when the rider last submitted or deleted one of their own records. It is part
#: of the banner's cache key because the cache is per web worker and the session is not, so the
#: next page shows the change whichever worker serves it.
OWN_RECORDS_CHANGED_SESSION_KEY = "verification_records_changed"

# v2: the count now follows the rider's REQUIRED verifications (services.verification_coverage_bulk)
# instead of every type they hold, so the same squad yields a different number. A new meaning,
# so a new key -- otherwise captains read the old, wrong count for the whole cache window. v3: the
# payload also carries the riders' ids, which bring a closed banner back when a new one joins them.
SQUAD_EXPIRING_CACHE_PREFIX = "squad_expiring_verifications:v3"
SQUAD_EXPIRING_CACHE_TIMEOUT = 360  # seconds

#: What the rider's banner calls each type. The model's labels ("Weight Full") read as a form's.
BANNER_TYPE_LABELS = {
    "weight_full": "Full weight",
    "weight_light": "Light weight",
    "height": "Height",
    "power": "Power",
}


def note_own_records_changed(request: HttpRequest) -> None:
    """Make the rider's own expiring-verification banner read their records afresh.

    Call it where the rider submits or deletes one of their own records. A reviewer's decision
    reaches the banner within its cache window instead: the reviewer's request cannot touch the
    rider's session.

    Args:
        request: The rider's request.

    """
    session = getattr(request, "session", None)
    if session is not None:
        session[OWN_RECORDS_CHANGED_SESSION_KEY] = time.time_ns()


def pending_verification_count(request: HttpRequest) -> dict[str, int]:
    """Expose the count of pending verification records the user can decide.

    A badge is a request to act, so it counts only what this reviewer can clear: the rule is
    ``services.records_decidable_by`` -- same-gender, Other (admins) and Power (the team, when
    ``POWER_REQUIRES_PER_VER`` is on). Counting records they may open but not decide would
    hand reviewers a number they can never bring down. Superusers see every pending record.

    Returns 0 (and skips the database query) for anonymous users and users
    without ``approve_verification`` permission, so the cost is zero on the
    vast majority of pageviews.

    Per-user cache with a short TTL — the sidebar renders on every authenticated
    page, so we collapse repeated calls into one COUNT per user per minute.

    Args:
        request: The HTTP request.

    Returns:
        Dictionary with ``pending_verification_count`` (int).

    """
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated or not user.can_approve_verification:
        return {"pending_verification_count": 0}

    cache_key = f"{PENDING_VERIFICATION_CACHE_PREFIX}:{user.pk}:{user.gender or '_'}"
    cached = cache.get(cache_key)
    if cached is not None:
        return {"pending_verification_count": cached}

    with logfire.span("pending_verification_count", user_id=user.pk):
        qs = RaceReadyRecord.objects.filter(status=RaceReadyRecord.Status.PENDING)
        count = records_decidable_by(user, qs).count()

    cache.set(cache_key, count, PENDING_VERIFICATION_CACHE_TIMEOUT)
    logfire.debug("pending_verification_count computed", user_id=user.pk, count=count)
    return {"pending_verification_count": count}


def expiring_verifications(request: HttpRequest) -> dict:
    """Expose the rider's own verification reminder, unless they closed it for the day.

    Drives the warning banner in ``base.html``. Runs no query for anonymous users.

    Args:
        request: The HTTP request.

    Returns:
        Dictionary with ``expiring_verifications`` -- :func:`own_reminder`'s payload, or None.

    """
    payload = own_reminder(request)
    if payload and is_hidden(request, OWN_BANNER, payload["items"]):
        payload = None
    return {"expiring_verifications": payload}


def own_reminder(request: HttpRequest) -> dict | None:
    """Work out what the rider's own verification banner has to say, closed or not.

    Records are first reconciled per ``verify_type`` (``covering_records_by_type``) so a
    type the rider has already renewed — a newer same-type record with more days left —
    never raises a warning for the old expiring record it replaced. A *type* counts as "expiring soon" when
    its longest-lived verified record has a finite expiry whose ``days_remaining``
    is inside ``services.is_expiring_soon`` — the single definition the
    ``warn_expiring_verifications`` DM task also uses, so the two cannot disagree
    about the boundary. That window is ``0..max(EXPIRE_WARNING_DAYS)``: a record
    expiring TODAY still counts, because the rider can still act on it.

    A requirement of the rider's category that has already LAPSED is a different message,
    "has expired", and the worse one, so it leads (``services.lapsed_requirements``, for
    ``EXPIRED_NOTICE_DAYS`` after the day). Before, the banner left at the very moment the
    rider stopped being able to race. The DM task still leaves lapsed records alone.

    Reconciliation then happens a second time ACROSS types, through
    ``services.superseded_weight_types``: in a category that accepts either weight
    (40/50) the two weight records are ONE requirement, so the one with less time
    left is superseded by the other exactly as an older same-type record is. Without
    it a rider with a valid ``weight_light`` was told to renew their lapsing
    ``weight_full`` to keep a status neither was about to cost them.

    Note this banner still warns about a type the rider's category does NOT require
    — a ``power`` record, or a ``weight_full`` held by a rider with no ZwiftPower
    category. It is evidence they chose to hold, it feeds Extra Verified, and losing
    the reminder for it would be a policy change rather than a fix. The captain list
    does drop those, because "who on my squad cannot race" is a different question.

    A type the rider has already renewed, with the new record still awaiting review, does not
    warn either (``services.renewal_pending_types``, which the DM task shares): the banner's
    one ask is "renew", and they have.

    Note the banner is CONTINUOUS while the DM is discrete: the banner shows on
    every day inside the window, the task sends at most one DM per configured
    threshold. Same window, different cadence — deliberately, since nobody wants
    fifteen DMs.

    Returns an empty payload (and skips the database query) for anonymous users,
    so the cost is zero on anonymous pageviews. Per-user cache with a short TTL
    because the banner renders on every authenticated page.

    Args:
        request: The HTTP request.

    Returns:
        None, or a dict with ``count``, ``expired`` (whether the one it names has already
        lapsed), ``soonest_type`` (display label), ``soonest_days`` (None when expired) and
        ``items`` (what it is about, for ``reminder_banners``).

    """
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return None

    session = getattr(request, "session", None)
    changed = session.get(OWN_RECORDS_CHANGED_SESSION_KEY, 0) if session is not None else 0
    cache_key = f"{EXPIRING_VERIFICATION_CACHE_PREFIX}:{user.pk}:{changed}"
    cached = cache.get(cache_key)
    if cached is not None:
        # ``False`` is the sentinel for "computed, nothing expiring".
        return cached or None

    with logfire.span("expiring_verifications", user_id=user.pk):
        from django.utils import timezone

        from apps.team.services import (
            covering_records_by_type,
            get_user_required_verification_types,
            is_expiring_soon,
            lapsed_requirements,
            record_days_left,
            renewal_pending_types,
            superseded_weight_types,
            verify_type_validity_days,
        )

        records = user.race_ready_records.filter(status=RaceReadyRecord.Status.VERIFIED)
        # Reconcile per verify_type: a type is only "expiring" when its longest-lived
        # record is inside the window. This keeps a record the rider has already renewed
        # (a newer same-type record with more days left) from raising a false warning.
        covering = covering_records_by_type(records)
        # days_remaining reads all four Constance windows on EVERY access and Constance has no
        # cache backend here, so the four are read once for the whole banner instead of four
        # SELECTs per type the rider holds.
        validity_by_type = verify_type_validity_days()
        today = timezone.localdate()
        days_by_type = {vtype: record_days_left(record, validity_by_type, today) for vtype, record in covering.items()}
        # Then the same reconciliation ACROSS types, where a category accepts either weight:
        # a weight_full expiring in 5 days is not the rider's problem while a weight_light
        # covers that one requirement for 30 more. Without this the rider was told to renew a
        # record their better one had already superseded -- the false alarm their captain saw.
        required_types = get_user_required_verification_types(user)
        superseded = superseded_weight_types(required_types, days_by_type)
        # One shared definition with the DM task -- see services.is_expiring_soon. Both used
        # to parse EXPIRE_WARNING_DAYS separately while claiming to be in lockstep, and they
        # disagreed about the last day: the banner vanished when a record expired today, and
        # the rider lost the warning on the one day it was most urgent.
        expiring = [vtype for vtype, days in days_by_type.items() if vtype not in superseded and is_expiring_soon(days)]
        lapsed = lapsed_requirements(required_types, days_by_type)
        if expiring or lapsed:
            # A renewal already submitted answers its warning. Read only when there is one to
            # answer, so most riders pay no extra query.
            pending = user.race_ready_records.filter(status=RaceReadyRecord.Status.PENDING).only(
                "verify_type", "record_date"
            )
            renewed = renewal_pending_types(required_types, days_by_type, pending, validity_by_type, today)
            expiring = [vtype for vtype in expiring if vtype not in renewed]
            lapsed = [requirement for requirement in lapsed if not requirement.types & renewed]
        payload: dict | bool = False
        if expiring or lapsed:
            soonest = min(expiring, key=days_by_type.__getitem__, default=None)
            if lapsed:
                # An either-weight requirement has no single type to name, so it keeps "Weight".
                types = lapsed[0].types
                label = BANNER_TYPE_LABELS.get(min(types), lapsed[0].label) if len(types) == 1 else lapsed[0].label
            else:
                label = BANNER_TYPE_LABELS.get(soonest, soonest)
            payload = {
                "count": len(expiring) + len(lapsed),
                "expired": bool(lapsed),
                "soonest_type": label,
                "soonest_days": None if lapsed else days_by_type[soonest],
                "items": [*expiring, *(f"expired:{requirement.label}" for requirement in lapsed)],
            }

    cache.set(cache_key, payload, EXPIRING_VERIFICATION_CACHE_TIMEOUT)
    logfire.debug("expiring_verifications computed", user_id=user.pk, payload=payload)
    return payload or None


def squad_expiring_verifications(request: HttpRequest) -> dict:
    """Expose a captain's squad reminder, unless they closed it for the day.

    Drives the captain banner in ``base.html``.

    Args:
        request: The HTTP request.

    Returns:
        Dictionary with ``squad_expiring_verifications`` -- :func:`squad_reminder`'s payload,
        or None.

    """
    payload = squad_reminder(request)
    if payload and is_hidden(request, SQUAD_BANNER, payload["items"]):
        payload = None
    return {"squad_expiring_verifications": payload}


def squad_reminder_payload(summary: dict) -> dict | bool:
    """Turn ``services.squad_expiring_summary`` into what the banner caches.

    Args:
        summary: The summary.

    Returns:
        A dict with ``count`` (distinct riders to remind) and ``items`` (their ids, for
        ``reminder_banners``), or ``False``, the cache's "computed, nothing to remind about".

    """
    riders = {row["user"].pk for group in summary["squads"] for row in group["rows"]}
    return {"count": len(riders), "items": sorted(riders)} if riders else False


def squad_reminder(request: HttpRequest) -> dict | None:
    """Count a captain's squad-mates who cannot race, or soon will not be able to, closed or not.

    The count follows the rider's REQUIRED verifications
    (``services.verification_coverage_bulk``, the race-ready rule itself), so it agrees with
    ``User.calculate_race_ready()``: a lapsed record of a type the rider's category does not
    need is not counted, a lapsed weight is not counted while the other weight type still
    satisfies an either-weight category, and a rider missing a required type IS counted even
    when they hold something else. The Race Verified BADGE is the cached
    ``User.is_race_ready``, so this can still name a rider the badge has not caught up with,
    for up to ``SCHEDULER_REFRESH_ALL_RACE_READY_HOURS`` after a record lapses.

    Only the count and the riders' ids are cached, and only the count is rendered; the names,
    links and days are fetched on click by ``squad_expiring_modal_view``. Note the summary
    itself IS computed here to get that count -- the row-building costs no extra queries, but
    this is why ``squad_expiring_summary`` hoists its Constance reads instead of
    leaving them to ``days_remaining``.

    Distinct from the rider's own ``expiring_verifications`` banner in both audience and
    tone: that one is "renew yours", this one is "go and nudge these people". They can both
    be showing at once, which is why they are separate banners rather than one merged count.

    Gated on ``team_member`` as well as authentication, deliberately matching
    ``squad_expiring_modal_view``: a banner the modal behind it would refuse leaves the dialog
    on its spinner forever, which is worse than no banner. Both run no query for users who
    fail the gate. Past that, the first query filters on an opt-in that is off by default, so
    for almost every team member this is one cheap miss per cache window.

    Args:
        request: The HTTP request.

    Returns:
        :func:`squad_reminder_payload`'s dict, or None.

    """
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated or not user.is_team_member:
        return None

    cache_key = f"{SQUAD_EXPIRING_CACHE_PREFIX}:{user.pk}"
    cached = cache.get(cache_key)
    if cached is not None:
        # ``False`` is the sentinel for "computed, nothing to remind about".
        return cached or None

    with logfire.span("squad_expiring_verifications", user_id=user.pk):
        from apps.team.services import squad_expiring_summary

        payload = squad_reminder_payload(squad_expiring_summary(user))

    cache.set(cache_key, payload, SQUAD_EXPIRING_CACHE_TIMEOUT)
    logfire.debug("squad_expiring_verifications computed", user_id=user.pk, count=payload["count"] if payload else 0)
    return payload or None
