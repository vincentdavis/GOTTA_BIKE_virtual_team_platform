"""Guards on fetching, mapping and evicting cached rider profiles.

Two things here are easy to get wrong and expensive to notice late: the retention anchor,
which is derived rather than given, and the boundary against verification state, which this
sync must not cross.
"""

from datetime import timedelta
from unittest.mock import call, patch

import pytest
from constance.test import override_config
from django.utils import timezone

from apps.rider_data import client, services
from apps.rider_data.models import RiderProfile
from apps.rider_data.tasks import purge_rider_profiles, sync_rider_profiles
from conftest import _make_user


def _doc(zwid=1001, **over):
    doc = {
        "zwid": zwid,
        "zwift_user_id": "uuid-1",
        "identity": {"name": "Ada Racer", "gender": "female", "country": "GB", "age": "40-44"},
        "physical": {"weight_kg": 61.2, "height_cm": 170.0},
        "power": {"ftp": 240.0, "zftp": 245.0, "curve_w": {"5": 900}},
        "category": {"open": "B", "women": "A", "racing": "Gold"},
        "ratings": {"velo": 1580.0, "zwift_racing_score": 420.0, "rating_max30": 1600.0},
        "phenotype": {"value": "Sprinter", "scores": {"sprinter": 80}},
        "handicaps": {"flat": 1.1, "rolling": 0.4, "hilly": -0.6, "mountainous": -1.4},
        "clubs": {
            "current": {"id": 77, "name": "The Coalition", "source": "roster"},
            "known": [
                {"id": 77, "name": "The Coalition", "last_seen": "2026-08-01", "race_count": 12},
                {"id": 9, "name": "Old Club", "last_seen": "2025-02-14", "race_count": 3},
            ],
        },
        "sources": {"zwiftpower": {"present": True, "fetched_at": "2026-08-30T10:00:00Z"}},
        "has_account": {"zwift_api": True, "zwiftpower": True, "zwiftracing": False},
    }
    doc.update(over)
    return doc


# --- the retention anchor ------------------------------------------------------------


def test_last_race_is_the_latest_across_all_known_clubs():
    """clubs.known[].last_seen is Max(event_date) per club, so the rider's is the max of those."""
    assert services.last_race_from(_doc()).date().isoformat() == "2026-08-01"


def test_a_rider_with_no_club_history_has_no_last_race():
    """Null means we have no race history, not that they are inactive — the purge relies on it."""
    assert services.last_race_from(_doc(clubs={"current": None, "known": []})) is None


def test_a_date_without_a_time_is_not_dropped():
    """The clubs block carries dates; a naive parse would discard them and break retention."""
    doc = _doc(clubs={"current": None, "known": [{"id": 1, "last_seen": "2026-03-09"}]})
    parsed = services.last_race_from(doc)
    assert parsed is not None
    assert timezone.is_aware(parsed)


# --- mapping -------------------------------------------------------------------------


@pytest.mark.django_db
def test_promoted_columns_are_filled_and_the_rest_stays_in_payload():
    services.store_profiles([_doc()])
    row = RiderProfile.objects.get(zwid=1001)

    assert row.name == "Ada Racer"
    assert row.category_racing == "Gold"
    assert row.phenotype_value == "Sprinter"
    assert row.club_name == "The Coalition"
    assert row.last_race_at is not None

    # Not columns — reachable only through payload.
    assert row.payload["handicaps"]["flat"] == pytest.approx(1.1)
    assert row.payload["power"]["curve_w"]["5"] == 900
    assert row.payload["ratings"]["rating_max30"] == pytest.approx(1600.0)


@pytest.mark.django_db
def test_a_second_sync_updates_rather_than_duplicates():
    services.store_profiles([_doc()])
    result = services.store_profiles([_doc(identity={"name": "Ada Renamed"})])

    # A new name is a rewrite, not a change to their numbers.
    assert result == {"created": 0, "updated": 1, "changed": 0, "skipped": 0}
    assert RiderProfile.objects.count() == 1
    assert RiderProfile.objects.get(zwid=1001).name == "Ada Renamed"


@pytest.mark.django_db
def test_a_document_without_a_zwid_is_skipped_not_crashed():
    result = services.store_profiles([{"identity": {"name": "No Id"}}])
    assert result["skipped"] == 1
    assert RiderProfile.objects.count() == 0


# --- on the ZwiftPower team ----------------------------------------------------------


def _teams(*entries):
    """Return a ``zwiftpower_teams`` block from ``(team_id, current)`` pairs.

    Returns:
        The block, as zauth sends it.

    """
    return [{"id": team_id, "name": f"Team {team_id}", "current": current} for team_id, current in entries]


@pytest.mark.django_db
@override_config(ZWIFTPOWER_TEAM_ID=2707)
@pytest.mark.parametrize(
    ("teams", "expected"),
    [
        (_teams((2707, True)), True),  # on our team's latest roster
        (_teams((2707, False)), False),  # on an older roster of ours, not the latest
        (_teams((91, True), (2707, False)), False),  # on another team now
        (_teams((91, True)), False),  # never on ours
        ([], False),  # on no roster zauth syncs
        (_teams((2707, None)), None),  # zauth has no fetch of our roster on record
    ],
)
def test_the_flag_is_what_zauth_reports_for_our_team(teams, expected):
    services.store_profiles([_doc(zwiftpower_teams=teams)])

    assert RiderProfile.objects.get(zwid=1001).on_zwiftpower_team is expected


@pytest.mark.django_db
def test_the_flag_is_unknown_without_a_team_or_a_block():
    """No team id configured, or a document from before zauth sent rosters: no answer."""
    with override_config(ZWIFTPOWER_TEAM_ID=0):
        services.store_profiles([_doc(zwid=1001, zwiftpower_teams=_teams((2707, True)))])
    with override_config(ZWIFTPOWER_TEAM_ID=2707):
        services.store_profiles([_doc(zwid=1002)])  # no zwiftpower_teams key at all

    assert RiderProfile.objects.get(zwid=1001).on_zwiftpower_team is None
    assert RiderProfile.objects.get(zwid=1002).on_zwiftpower_team is None


@pytest.mark.django_db
@override_config(ZWIFTPOWER_TEAM_ID=2707)
def test_the_flag_never_decides_whom_the_sync_asks_for():
    """A cache cannot discover riders it does not hold, so the flag must not feed the request.

    A row the sync has stopped refreshing also keeps its last answer, which is the other
    reason nothing may treat this cache as the team's membership record.
    """
    services.store_profiles([_doc(zwid=1001, zwiftpower_teams=_teams((2707, True)))])

    assert RiderProfile.objects.get(zwid=1001).on_zwiftpower_team is True
    assert services.zwids_to_refresh() == []


@pytest.mark.django_db
@override_config(ZWIFTPOWER_TEAM_ID=2707)
def test_the_sync_counts_the_riders_on_the_team():
    docs = [
        _doc(zwid=1001, zwiftpower_teams=_teams((2707, True))),
        _doc(zwid=1002, zwiftpower_teams=_teams((2707, False))),
    ]
    with (
        patch.object(client, "is_configured", return_value=True),
        patch.object(client, "fetch_profiles", return_value=docs),
    ):
        result = sync_rider_profiles.func()

    assert result["on_zwiftpower_team"] == 1


@pytest.mark.django_db
@override_config(ZWIFTPOWER_TEAM_ID=2707)
def test_a_sync_that_finds_nobody_on_the_team_says_so():
    """Every flag False or unknown means zauth does not have our roster, which needs a person."""
    with (
        patch.object(client, "is_configured", return_value=True),
        patch.object(client, "fetch_profiles", return_value=[_doc(zwid=1001)]),
        patch("apps.rider_data.tasks.logfire") as log,
    ):
        result = sync_rider_profiles.func()

    assert result["on_zwiftpower_team"] == 0
    log.warning.assert_called_once()
    assert log.warning.call_args.kwargs == {"team_id": 2707, "fetched": 1}


# --- the boundary this sync must not cross -------------------------------------------


@pytest.mark.django_db
def test_the_sync_never_touches_verification_state(user_model):
    """Connection status moves onto this source as its own step, deliberately.

    zwift_connection.status reports whether a Zwift account exists service-wide, not whether
    the rider is still linked to us — so driving verification off it would mark departed
    riders as verified, and verification gates Race Verified status and Discord roles.
    """
    rider = _make_user(user_model, username="verified_rider", zwid=1001)
    rider.zwid_verified = True
    rider.zwid_verification_method = "zauth"
    rider.save()

    doc = _doc(zwift_connection={"status": "disconnected", "disconnected_at": "2026-01-01T00:00:00Z"})
    with (
        patch.object(client, "fetch_profiles", return_value=[doc]),
        patch.object(client, "is_configured", return_value=True),
    ):
        sync_rider_profiles.func()

    rider.refresh_from_db()
    assert rider.zwid_verified is True, "the sync must not write verification state"
    assert rider.zwid_verification_method == "zauth"


# --- who gets asked about ------------------------------------------------------------


def _zp(zwid, **over):
    """Put a rider on the ZwiftPower team page.

    Args:
        zwid: Their Zwift id.
        **over: Other fields, e.g. ``date_left``.

    Returns:
        The row.

    """
    from apps.zwiftpower.models import ZPTeamRiders

    return ZPTeamRiders.objects.create(zwid=zwid, name=f"ZP {zwid}", **over)


def _zr(zwid, **over):
    """Put a rider in the ZwiftRacing club.

    Args:
        zwid: Their Zwift id.
        **over: Other fields, e.g. ``date_left``.

    Returns:
        The row.

    """
    from apps.zwiftracing.models import ZRRider

    return ZRRider.objects.create(zwid=zwid, name=f"ZR {zwid}", **over)


@pytest.mark.django_db
def test_everyone_who_races_for_the_team_is_requested(user_model):
    """Members, the ZwiftPower team page and the ZwiftRacing club -- the roster's population."""
    _make_user(user_model, username="member", zwid=111)
    _zp(222)
    _zr(333)

    assert services.zwids_to_refresh() == [111, 222, 333]


@pytest.mark.django_db
def test_a_rider_in_several_sources_is_asked_about_once(user_model):
    """The same rider on the team page, in the club and registered here is one request."""
    _make_user(user_model, username="member", zwid=111)
    _zp(111)
    _zr(111)

    assert services.zwids_to_refresh() == [111]


@pytest.mark.django_db
def test_a_club_row_the_sync_stopped_touching_is_no_longer_requested():
    """ZRRider.date_left lost its writer, so "still listed by the club" is the real signal.

    Without this the club arm would hold every rider who ever appeared in it, re-stamping
    their retention clock nightly so the window could never be reached.
    """
    from apps.zwiftracing.models import ZRRider

    _zr(333)
    # update() rather than save(), so auto_now does not overwrite the date we are setting.
    ZRRider.objects.filter(zwid=333).update(date_modified=timezone.now() - timedelta(days=31))

    assert services.zwids_to_refresh() == []


@pytest.mark.django_db
def test_a_rider_the_club_still_lists_is_requested():
    """The club sync rewrites every rider it lists, so a fresh row means they are still in it."""
    from apps.zwiftracing.models import ZRRider

    _zr(333)
    ZRRider.objects.filter(zwid=333).update(date_modified=timezone.now() - timedelta(days=29))

    assert services.zwids_to_refresh() == [333]


@pytest.mark.django_db
def test_leaving_the_team_page_releases_a_rider_the_club_also_dropped():
    """The case the two signals have to agree on, or nobody is ever released."""
    from apps.zwiftracing.models import ZRRider

    _zp(444, date_left=timezone.now())
    _zr(444)
    ZRRider.objects.filter(zwid=444).update(date_modified=timezone.now() - timedelta(days=31))

    assert services.zwids_to_refresh() == []


@pytest.mark.django_db
def test_a_rider_who_left_is_no_longer_requested():
    """Dropping out of the request is what starts their retention clock."""
    _zp(222, date_left=timezone.now())
    _zr(333, date_left=timezone.now())

    assert services.zwids_to_refresh() == []


@pytest.mark.django_db
def test_a_member_who_left_the_team_page_is_still_requested(user_model):
    """They still have a card here, so their profile is still wanted."""
    _make_user(user_model, username="member", zwid=222)
    _zp(222, date_left=timezone.now())

    assert services.zwids_to_refresh() == [222]


@pytest.mark.django_db
def test_a_member_who_left_the_discord_is_no_longer_requested(user_model):
    """Otherwise leaving the team would never release their cached Zwift profile."""
    from apps.accounts.models import GuildMember

    gone = _make_user(user_model, username="gone", zwid=111, discord_id="d-gone")
    GuildMember.objects.create(discord_id="d-gone", username="gone", user=gone, date_left=timezone.now())
    staying = _make_user(user_model, username="staying", zwid=222, discord_id="d-stay")
    GuildMember.objects.create(discord_id="d-stay", username="staying", user=staying)
    _make_user(user_model, username="no-guild-row", zwid=333)

    # 333 has no guild membership at all -- an account we have no leaving signal for.
    assert services.zwids_to_refresh() == [222, 333]


@pytest.mark.django_db
def test_a_departed_member_still_on_the_team_page_is_requested(user_model):
    """They are still racing for us, which is what the request set is about."""
    from apps.accounts.models import GuildMember

    gone = _make_user(user_model, username="gone", zwid=111, discord_id="d-gone")
    GuildMember.objects.create(discord_id="d-gone", username="gone", user=gone, date_left=timezone.now())
    _zp(111)

    assert services.zwids_to_refresh() == [111]


@pytest.mark.django_db
def test_riders_without_a_zwift_id_are_skipped(user_model):
    """A member who never gave one, and any row left at zero, are nothing to ask about."""
    _make_user(user_model, username="no-zwid", zwid=None)
    _make_user(user_model, username="zero-zwid", zwid=0)
    _zp(0)

    assert services.zwids_to_refresh() == []


@pytest.mark.django_db
def test_the_team_and_the_connected_set_are_asked_for_separately(user_model):
    """The service INTERSECTS a zwid list with connected_app instead of unioning them.

    Asking for both at once would return only riders who are both on our list and linked
    here, dropping every rider who races for the team without a linked account.
    """
    _make_user(user_model, username="member", zwid=111)
    _zp(222)

    with (
        patch.object(client, "is_configured", return_value=True),
        patch.object(client, "fetch_profiles", return_value=[]) as fetch,
        patch("apps.rider_data.tasks.app_config") as app_config,
    ):
        app_config.zwift_connected_app_name = "coalition"
        sync_rider_profiles.func()

    assert fetch.call_args_list == [call([111, 222]), call(connected_app="coalition")]


@pytest.mark.django_db
def test_a_linked_rider_is_cached_even_when_they_race_for_nobody_here(user_model):
    """The connected call is the only way we hear about them, and it must reach the cache."""
    with (
        patch.object(client, "is_configured", return_value=True),
        patch.object(client, "fetch_profiles", side_effect=[[], [_doc(zwid=4004)]]),
        patch("apps.rider_data.tasks.app_config") as app_config,
    ):
        app_config.zwift_connected_app_name = "coalition"
        result = sync_rider_profiles.func()

    assert RiderProfile.objects.filter(zwid=4004).exists()
    assert result["connected"] == 1
    # Storing the row anchors their retention clock, which is why the connected zwids need no
    # separate stamping pass -- the ones we hear about are the ones we write.
    assert RiderProfile.objects.get(zwid=4004).last_requested_at is not None


@pytest.mark.django_db
def test_a_rider_in_both_calls_is_stored_once(user_model):
    """A linked member comes back from both, and the row must not be written twice."""
    _make_user(user_model, username="member", zwid=1001)

    with (
        patch.object(client, "is_configured", return_value=True),
        patch.object(client, "fetch_profiles", side_effect=[[_doc(zwid=1001)], [_doc(zwid=1001)]]),
        patch("apps.rider_data.tasks.app_config") as app_config,
    ):
        app_config.zwift_connected_app_name = "coalition"
        result = sync_rider_profiles.func()

    assert result["fetched"] == 1
    assert result["created"] == 1
    assert RiderProfile.objects.count() == 1


@pytest.mark.django_db
def test_without_a_connected_app_only_the_team_is_asked_for(user_model):
    """No app name configured means no second call, rather than one that fetches everyone."""
    _make_user(user_model, username="member", zwid=111)

    with (
        patch.object(client, "is_configured", return_value=True),
        patch.object(client, "fetch_profiles", return_value=[]) as fetch,
        patch("apps.rider_data.tasks.app_config") as app_config,
    ):
        app_config.zwift_connected_app_name = ""
        sync_rider_profiles.func()

    assert fetch.call_args_list == [call([111])]


# --- fetching ------------------------------------------------------------------------


def test_nothing_is_requested_without_a_key():
    with patch.object(client, "is_configured", return_value=False):
        assert client.fetch_profiles([1, 2, 3]) == []


def test_an_empty_request_is_refused_rather_than_fetching_everything():
    """No zwids and no app filter would ask the service for its entire rider table."""
    with patch.object(client, "is_configured", return_value=True), patch("httpx.post") as post:
        assert client.fetch_profiles([]) == []
        post.assert_not_called()


def test_one_failed_chunk_does_not_lose_the_others():
    """A partial refresh leaves rows stale, which fetched_at shows. Losing the run does not."""
    import httpx

    ok = type("R", (), {"raise_for_status": lambda self: None, "json": lambda self: [_doc(1)]})()
    with (
        patch.object(client, "is_configured", return_value=True),
        patch.object(client, "_BATCH_SIZE", 1),
        patch("httpx.post", side_effect=[ok, httpx.ConnectError("boom")]),
    ):
        assert len(client.fetch_profiles([1, 2])) == 1


# --- eviction ------------------------------------------------------------------------


@pytest.mark.django_db
@override_config(RIDER_PROFILE_MAX_DAYS=365)
def test_a_current_member_is_never_evicted(user_model):
    """Losing membership demotes a rider; it does not delete them. Members stay regardless."""
    from apps.accounts.models import GuildMember

    member = _make_user(user_model, username="still_here", zwid=2002)
    GuildMember.objects.create(discord_id="1", username="still_here", user=member, date_left=None)

    services.store_profiles([_doc(2002)])
    RiderProfile.objects.filter(zwid=2002).update(last_requested_at=timezone.now() - timedelta(days=900))
    _sync_ok()

    purge_rider_profiles.func()

    assert RiderProfile.objects.filter(zwid=2002).exists()


@pytest.mark.django_db
@override_config(RIDER_PROFILE_MAX_DAYS=365, RIDER_PROFILE_PURGE_MAX_FRACTION=0.9)
def test_a_departed_rider_outside_the_window_is_evicted(user_model):
    from apps.accounts.models import GuildMember

    gone = _make_user(user_model, username="departed", zwid=3003)
    GuildMember.objects.create(
        discord_id="2", username="departed", user=gone, date_left=timezone.now() - timedelta(days=400)
    )

    # Three other riders still in the refresh set, so evicting one is a plausible sweep
    # rather than the whole cache -- which the blast-radius guard would refuse.
    services.store_profiles([_doc(3003), _doc(3004), _doc(3005), _doc(3006)])
    RiderProfile.objects.filter(zwid=3003).update(last_requested_at=timezone.now() - timedelta(days=900))
    _sync_ok()

    purge_rider_profiles.func()

    assert not RiderProfile.objects.filter(zwid=3003).exists()
    assert RiderProfile.objects.count() == 3


@pytest.mark.django_db
def test_a_freshly_synced_row_is_never_evicted_at_the_default_window(user_model):
    """The anchor makes this inherently safe on the day it ships.

    Every row the sync writes has fetched_at = now, so nothing can be evicted until a rider
    has gone unrefreshed for the whole window. There is no moment where turning this on
    deletes a backlog.
    """
    services.store_profiles([_doc(4004)])

    result = purge_rider_profiles.func()

    assert result["deleted"] == 0
    assert RiderProfile.objects.filter(zwid=4004).exists()


@pytest.mark.django_db
@override_config(RIDER_PROFILE_MAX_DAYS=0)
def test_zero_still_disables_the_sweep(user_model):
    services.store_profiles([_doc(4005)])
    RiderProfile.objects.filter(zwid=4005).update(fetched_at=timezone.now() - timedelta(days=9999))

    assert purge_rider_profiles.func()["deleted"] == 0


# --- the difference between "asked and got nothing" and "stopped asking" ---------------


@pytest.mark.django_db
@override_config(RIDER_PROFILE_MAX_DAYS=120)
def test_a_rider_the_service_has_no_data_for_is_not_evicted(user_model):
    """The failure the request-time anchor exists to prevent.

    store_profiles only touches rows it received data for, so a rider we ask about every
    cycle and the service has nothing for would drift toward eviction -- deleted for a gap in
    upstream data rather than for leaving the set we have a reason to hold.
    """
    rider = _make_user(user_model, username="thin_data", zwid=5005)
    services.store_profiles([_doc(5005)])
    RiderProfile.objects.filter(zwid=5005).update(
        fetched_at=timezone.now() - timedelta(days=200),
        last_requested_at=timezone.now() - timedelta(days=200),
    )

    # The sync asks for them; the service returns nothing.
    with (
        patch.object(client, "is_configured", return_value=True),
        patch.object(client, "fetch_profiles", return_value=[]),
    ):
        result = sync_rider_profiles.func()

    assert result["stamped"] == 1, "a requested rider must be stamped even with no data returned"

    _sync_ok()
    purge_rider_profiles.func()
    assert RiderProfile.objects.filter(zwid=5005).exists()
    assert rider.zwid == 5005


def _sync_ok(days_ago=0):
    """Record a successful sync run so the purge's health guard passes."""
    from django.apps import apps as django_apps

    django_apps.get_model("django_tasks_database", "DBTaskResult").objects.create(
        task_path="apps.rider_data.tasks.sync_rider_profiles",
        status="SUCCESSFUL",
        finished_at=timezone.now() - timedelta(days=days_ago),
        args_kwargs={"args": [], "kwargs": {}},
        queue_name="default",
        backend_name="default",
        priority=0,
    )


# --- guard one: a broken sync must not look like everyone leaving ----------------------


@pytest.mark.django_db
@override_config(RIDER_PROFILE_MAX_DAYS=120)
def test_the_purge_refuses_when_the_sync_has_not_succeeded_recently():
    """A dead sync stamps nobody, so every row ages out together. That is an outage, not churn."""
    services.store_profiles([_doc(6006)])
    RiderProfile.objects.filter(zwid=6006).update(last_requested_at=timezone.now() - timedelta(days=200))

    result = purge_rider_profiles.func()

    assert result["refused"] == "stale_sync"
    assert result["deleted"] == 0
    assert RiderProfile.objects.filter(zwid=6006).exists()


@pytest.mark.django_db
@override_config(RIDER_PROFILE_MAX_DAYS=120, RIDER_PROFILE_PURGE_MAX_FRACTION=0.9)
def test_the_purge_runs_when_the_sync_is_healthy():
    services.store_profiles([_doc(7007), _doc(7008)])
    RiderProfile.objects.filter(zwid=7007).update(last_requested_at=timezone.now() - timedelta(days=200))
    _sync_ok()

    result = purge_rider_profiles.func()

    assert result.get("refused") is None
    assert result["deleted"] == 1


# --- guard two: a sync that succeeds against the wrong set ------------------------------


@pytest.mark.django_db
@override_config(RIDER_PROFILE_MAX_DAYS=120, RIDER_PROFILE_PURGE_MAX_FRACTION=0.2)
def test_an_implausibly_large_sweep_is_refused():
    """A healthy sync asking for the wrong set stamps nobody and the first guard cannot see it.

    Deleting most of the cache in one run is a symptom, not an instruction.
    """
    for zwid in (8001, 8002, 8003):
        services.store_profiles([_doc(zwid)])
    RiderProfile.objects.all().update(last_requested_at=timezone.now() - timedelta(days=200))
    _sync_ok()

    result = purge_rider_profiles.func()

    assert result["refused"] == "too_many"
    assert result["deleted"] == 0
    assert RiderProfile.objects.count() == 3
