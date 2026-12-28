from datetime import datetime, timedelta

import pytest

from mbta_mcp.formatting import BOSTON, alert_line, clock, departure_detail, relative, when
from mbta_mcp.models import Alert, Departure

NOW = datetime(2026, 10, 4, 15, 20, tzinfo=BOSTON)


def dep(minutes=None, **kw) -> Departure:
    t = NOW + timedelta(minutes=minutes) if minutes is not None else None
    return Departure(route_id="Red", direction_id=1, trip_id="t1", headsign="Alewife", time=t, **kw)


@pytest.mark.parametrize(
    "delta, expected",
    [
        (timedelta(seconds=10), "now"),
        (timedelta(seconds=-20), "now"),
        (timedelta(seconds=50), "in 1 min"),
        (timedelta(minutes=4, seconds=20), "in 4 min"),
        (timedelta(minutes=59), "in 59 min"),
        (timedelta(minutes=60), "in 1 hr"),
        (timedelta(minutes=95), "in 1 hr 35 min"),
    ],
)
def test_relative(delta, expected):
    assert relative(NOW + delta, NOW) == expected


def test_clock_converts_to_boston():
    assert clock(datetime.fromisoformat("2026-10-04T19:07:00+00:00")) == "3:07 PM"


def test_when_prefers_platform_status():
    assert when(dep(1, status="Boarding"), NOW) == "Boarding · in 1 min (3:21 PM)"


def test_when_cancelled():
    assert when(dep(5, cancelled=True), NOW) == "CANCELLED (was 3:25 PM)"


def test_when_scheduled_is_labelled():
    assert when(dep(10, realtime=False), NOW) == "in 10 min (3:30 PM) [scheduled]"


def test_departure_detail_shows_commuter_rail_track_only():
    assert departure_detail(dep(3, platform_name="Track 2"), None, NOW) == "Alewife: in 3 min (3:23 PM) · Track 2"
    assert departure_detail(dep(3, platform_name="Alewife"), None, NOW) == "Alewife: in 3 min (3:23 PM)"


def test_alert_line_shows_end_time_today():
    alert = Alert(
        id="1",
        header="Red Line: Delays of about 15 minutes.",
        effect="DELAY",
        severity=4,
        active_period=((NOW - timedelta(hours=1), NOW + timedelta(hours=2)),),
    )
    assert alert_line(alert, NOW) == "- [Delays, severity 4/10] Red Line: Delays of about 15 minutes. (until 5:20 PM)"


def test_alert_line_shows_date_when_not_today():
    alert = Alert(
        id="1",
        header="Shuttle buses replace trains.",
        effect="SHUTTLE",
        severity=7,
        active_period=((NOW, NOW + timedelta(days=2)),),
    )
    assert "(until Tue Oct 6, 3:20 PM)" in alert_line(alert, NOW)
