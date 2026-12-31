"""The stage times page: whose clock it opens on, what it prefills, and what it says after a save.

Captains reported times changing after a save. The page opened on UTC whenever the squad's
Timezone box held a region label ("New York", "EMEA"), and its Fill button reloaded the form
and put the timezone back, so 19:30 New York was saved as 19:30 UTC.
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from django.contrib.messages import get_messages
from django.urls import reverse
from django.utils import timezone

from apps.events import series, tz_utils
from apps.events.models import SeriesStage, SheetStage, Squad
from apps.events.test_race_series import _sheet, _times_post, event, route, squad, stages  # noqa: F401

NEW_YORK = "America/New_York"
#: Three Tuesdays in winter, when New York is five hours behind UTC.
TUESDAYS = [date(2027, 1, 12), date(2027, 1, 19), date(2027, 1, 26)]


@pytest.fixture
def captain(event_admin):
    """Give the event admin a Mountain profile timezone.

    Returns:
        The user.

    """
    event_admin.timezone = "America/Denver"
    event_admin.save(update_fields=["timezone"])
    return event_admin


@pytest.fixture
def one_day_windows(stages) -> list[SeriesStage]:  # noqa: F811
    """Give each stage a window of a single Tuesday.

    Returns:
        The stages, in order.

    """
    for stage, day in zip(stages, TUESDAYS, strict=True):
        stage.window_start = stage.window_end = day
        stage.save()
    return stages


def _url(squad: Squad) -> str:  # noqa: F811
    """Give the stage times page's address.

    Returns:
        The URL.

    """
    return reverse("events:series_sheet", args=[squad.event_id, squad.pk])


def _said(response) -> list[str]:
    """List the messages a response left.

    Returns:
        The message texts.

    """
    return [str(message) for message in get_messages(response.wsgi_request)]


# --- Whose clock the page opens on --------------------------------------------------------------


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("label", "opens_on"),
    [
        ("", "America/Denver"),
        ("New York", "America/Denver"),  # a region label, not a timezone
        ("AMER - Lavender", "America/Denver"),
        ("Europe/London", "Europe/London"),
    ],
)
def test_a_region_label_never_puts_the_page_on_utc(client, captain, squad, stages, label, opens_on) -> None:  # noqa: F811
    squad.squad_timezone = label
    squad.save()
    client.force_login(captain)

    assert client.get(_url(squad)).context["form"].initial["timezone"] == opens_on


@pytest.mark.django_db
def test_an_old_zone_name_opens_on_its_place_in_the_list(client, captain, squad, stages) -> None:  # noqa: F811
    captain.timezone = "US/Mountain"
    captain.save()
    client.force_login(captain)

    form = client.get(_url(squad)).context["form"]

    assert form.initial["timezone"] == "America/Denver"
    assert "US/Mountain" not in dict(form.fields["timezone"].choices)


@pytest.mark.django_db
def test_with_no_timezone_to_go_by_the_captain_must_choose(client, captain, squad, stages) -> None:  # noqa: F811
    captain.timezone = ""
    captain.save()
    squad.squad_timezone = "EMEA"
    squad.save()
    client.force_login(captain)

    page = client.get(_url(squad))
    refused = client.post(_url(squad), _times_post(stages, [(day, "19:30") for day in TUESDAYS], tz=""))

    assert page.context["form"].fields["timezone"].choices[0] == ("", "Choose a timezone...")
    assert "Set your timezone" in page.content.decode()
    assert "Choose the timezone these times are in." in refused.content.decode()
    assert series.series_sheet(squad) is None


@pytest.mark.django_db
def test_the_chosen_timezone_and_times_come_back_after_saving(client, captain, squad, stages) -> None:  # noqa: F811
    squad.squad_timezone = "New York"
    squad.save()
    client.force_login(captain)

    client.post(_url(squad), _times_post(stages, [(day, "19:30") for day in TUESDAYS], tz=NEW_YORK))
    form = client.get(_url(squad)).context["form"]

    assert form.initial["timezone"] == NEW_YORK
    assert [form.initial[f"date_{stage.pk}"] for stage in stages] == TUESDAYS
    assert {form.initial[f"time_{stage.pk}"].strftime("%H:%M") for stage in stages} == {"19:30"}
    first = series.series_sheet(squad).sheet_stages.get(stage=stages[0])
    assert first.starts_at == datetime(2027, 1, 13, 0, 30, tzinfo=UTC)


# --- What the page prefills ---------------------------------------------------------------------


@pytest.mark.django_db
def test_a_one_day_window_dates_its_stage(client, captain, squad, one_day_windows) -> None:  # noqa: F811
    client.force_login(captain)

    response = client.get(_url(squad))

    assert [response.context["form"].initial.get(f"date_{stage.pk}") for stage in one_day_windows] == TUESDAYS
    assert not response.context["pick_day"]  # nothing to choose
    assert [row["window"] for row in response.context["rows"]] == ["Tue 12 Jan", "Tue 19 Jan", "Tue 26 Jan"]


@pytest.mark.django_db
def test_a_longer_window_asks_for_the_day(client, captain, squad, stages) -> None:  # noqa: F811
    client.force_login(captain)

    response = client.get(_url(squad))

    opener = response.context["rows"][0]
    assert response.context["pick_day"]
    assert response.context["form"].initial.get(f"date_{stages[0].pk}") is None
    assert len(json.loads(opener["days_json"])) == 7
    assert json.loads(response.context["rows"][2]["days_json"]) == {}  # no window


@pytest.mark.django_db
def test_a_copy_brings_the_other_squads_timezone(client, captain, squad, stages) -> None:  # noqa: F811
    other = Squad.objects.create(event=squad.event, name="A2")
    sheet = _sheet(other, stages, [datetime(2027, 1, 13, 0, 30, tzinfo=UTC), None, None])
    sheet.grid_timezone = NEW_YORK
    sheet.save()
    client.force_login(captain)

    form = client.get(_url(squad), {"copy_from": other.pk}).context["form"]

    assert form.initial["timezone"] == NEW_YORK
    assert form.initial[f"date_{stages[0].pk}"] == date(2027, 1, 12)
    assert form.initial[f"time_{stages[0].pk}"].strftime("%H:%M") == "19:30"


@pytest.mark.django_db
def test_a_copy_leaves_a_race_that_ran(client, captain, squad, stages) -> None:  # noqa: F811
    ran = (timezone.now() - timedelta(days=3)).replace(second=0, microsecond=0)
    SeriesStage.objects.filter(pk=stages[0].pk).update(window_start=None, window_end=None)
    _sheet(squad, stages, [ran, None, None])
    other = Squad.objects.create(event=squad.event, name="A2")
    _sheet(other, stages, [ran + timedelta(hours=2), None, None])
    client.force_login(captain)

    response = client.get(_url(squad), {"copy_from": other.pk})

    form = response.context["form"]
    assert response.context["rows"][0]["raced"]
    assert (form.initial[f"date_{stages[0].pk}"], form.initial[f"time_{stages[0].pk}"]) == (ran.date(), ran.time())


@pytest.mark.django_db
def test_last_rounds_date_is_not_a_race_that_ran(client, captain, squad, stages) -> None:  # noqa: F811
    _sheet(squad, stages, [timezone.now() - timedelta(days=40), None, None])  # the window is 10 days ahead
    client.force_login(captain)

    assert not client.get(_url(squad)).context["rows"][0]["raced"]


# --- What it says after a save ------------------------------------------------------------------


@pytest.mark.django_db
def test_saving_says_the_time_back_on_both_clocks(client, captain, squad, stages) -> None:  # noqa: F811
    client.force_login(captain)
    same = [(day, "19:30") for day in TUESDAYS]

    first = client.post(_url(squad), _times_post(stages, same, tz=NEW_YORK))
    again = client.post(_url(squad), _times_post(stages, [*same[:2], (TUESDAYS[2], "20:00")], tz=NEW_YORK))
    manage = client.get(reverse("events:squad_availability", args=[squad.event_id, squad.pk]))

    assert "Races start at 19:30 New York time (5:30pm mtn for you)." in _said(first)[0]
    assert "Stage times saved. Times are in New York time." in _said(again)
    page = " ".join(manage.content.decode().split())
    assert "Jan 12 &mdash; Jan 26" in page  # not the UTC days, 13 to 27
    assert "Times vary, in New York" in page


@pytest.mark.django_db
def test_manage_availability_shows_the_squads_start_time(client, captain, squad, stages) -> None:  # noqa: F811
    client.force_login(captain)
    client.post(_url(squad), _times_post(stages, [(day, "19:30") for day in TUESDAYS], tz=NEW_YORK))

    page = client.get(reverse("events:squad_availability", args=[squad.event_id, squad.pk])).content.decode()

    assert "19:30 New York time (5:30pm mtn)" in " ".join(page.split())


@pytest.mark.parametrize(
    ("sheet_tz", "my_tz", "says"),
    [
        (NEW_YORK, "America/Denver", "5:30pm mtn"),
        (NEW_YORK, "US/Mountain", "5:30pm mtn"),
        (NEW_YORK, "Europe/London", "00:30 London, next day"),
        ("Europe/London", "America/Los_Angeles", "11:30am pacific"),
        ("Australia/Sydney", NEW_YORK, "3:30am eastern"),
        ("Europe/Paris", "Europe/Berlin", ""),  # the same clock
        ("Pacific/Auckland", "America/Los_Angeles", "10:30pm pacific, day before"),
    ],
)
def test_own_time_is_written_the_way_the_viewer_reads_it(sheet_tz, my_tz, says) -> None:
    tz = ZoneInfo(sheet_tz)
    starts_at = datetime(2027, 1, 12, 19, 30, tzinfo=tz)

    assert tz_utils.own_time(starts_at, tz, ZoneInfo(my_tz)) == says


def test_the_start_time_comes_from_the_stages_still_ahead() -> None:
    now = timezone.now().replace(hour=19, minute=30, second=0, microsecond=0)
    ran = SheetStage(racing=True, starts_at=now - timedelta(days=7, hours=1))
    ahead = SheetStage(racing=True, starts_at=now + timedelta(days=7))

    when = series.sheet_when([ran, ahead], "UTC", "not a zone")

    assert (when["clock"], when["mine"]) == ("19:30 UTC", "")
    assert (when["first"], when["last"]) == (ran.starts_at.date(), ahead.starts_at.date())
    assert series.sheet_when([SheetStage(racing=False)], "UTC") is None
