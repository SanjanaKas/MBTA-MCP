from __future__ import annotations

import pytest

from mbta_mcp.client import MBTAClient
from mbta_mcp.models import Route
from mbta_mcp.transit import TransitService
from tests.cassette import CASSETTE, Cassette


@pytest.fixture
def cassette() -> Cassette:
    if not CASSETTE.exists():
        pytest.skip("No cassette recorded; run scripts/record_fixtures.py")
    return Cassette.load()


@pytest.fixture
async def service(cassette: Cassette):
    async with MBTAClient(api_key="", transport=cassette.transport()) as client:
        yield TransitService(client, clock=lambda: cassette.recorded_at)


def route(id: str, long_name: str = "", short_name: str = "", type: int = 1, names=(), dests=()) -> Route:
    return Route(id, long_name, short_name, type, tuple(names), tuple(dests))


@pytest.fixture
def routes() -> list[Route]:
    return [
        route("Red", "Red Line", names=("South", "North"), dests=("Ashmont/Braintree", "Alewife")),
        route("Orange", "Orange Line", names=("South", "North"), dests=("Forest Hills", "Oak Grove")),
        route("Blue", "Blue Line", names=("West", "East"), dests=("Bowdoin", "Wonderland")),
        *[
            route(f"Green-{b}", "Green Line " + b, b, 0, ("West", "East"), (d, "Government Center"))
            for b, d in [("B", "Boston College"), ("C", "Cleveland Circle"), ("D", "Riverside"), ("E", "Heath Street")]
        ],
        route("Mattapan", "Mattapan Trolley", type=0, names=("Outbound", "Inbound"), dests=("Mattapan", "Ashmont")),
        route(
            "CR-Worcester",
            "Framingham/Worcester Line",
            type=2,
            names=("Outbound", "Inbound"),
            dests=("Worcester", "South Station"),
        ),
        route(
            "CR-Providence",
            "Providence/Stoughton Line",
            type=2,
            names=("Outbound", "Inbound"),
            dests=("Stoughton or Wickford Junction", "South Station"),
        ),
        route(
            "1",
            "Harvard Square - Nubian Station",
            "1",
            3,
            ("Outbound", "Inbound"),
            ("Harvard Square", "Nubian Station"),
        ),
        route(
            "741",
            "Logan Airport Terminals - South Station",
            "SL1",
            3,
            ("Outbound", "Inbound"),
            ("Logan Airport", "South Station"),
        ),
        route(
            "742",
            "Design Center - South Station",
            "SL2",
            3,
            ("Outbound", "Inbound"),
            ("Design Center", "South Station"),
        ),
        route(
            "Boat-F4", "Charlestown Ferry", type=4, names=("Outbound", "Inbound"), dests=("Charlestown", "Long Wharf")
        ),
    ]
