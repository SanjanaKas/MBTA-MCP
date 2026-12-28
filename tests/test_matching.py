import pytest

from mbta_mcp.matching import best_matches, normalize, resolve_direction, resolve_routes
from mbta_mcp.models import Stop


def ids(routes):
    return [r.id for r in routes]


@pytest.mark.parametrize(
    "text, expected",
    [
        ("Park St.", "park street"),
        ("Harvard Sq", "harvard square"),
        ("Mass Ave", "massachusetts avenue"),
        ("dtx", "downtown crossing"),
        ("Kendall/MIT", "kendall mit"),
        ("Govt Ctr", "government center"),
    ],
)
def test_normalize(text, expected):
    assert normalize(text) == expected


STATIONS = [
    Stop("place-pktrm", "Park Street"),
    Stop("place-harsq", "Harvard"),
    Stop("place-hrvrd", "Harvard Avenue"),
    Stop("place-dwnxg", "Downtown Crossing"),
    Stop("place-knncl", "Kendall/MIT"),
    Stop("place-gover", "Government Center"),
    Stop("place-masta", "Massachusetts Avenue"),
    Stop("place-sstat", "South Station"),
]


@pytest.mark.parametrize(
    "query, expected",
    [
        ("park st", "place-pktrm"),
        ("PARK STREET", "place-pktrm"),
        ("harvard", "place-harsq"),
        ("harvard ave", "place-hrvrd"),
        ("dtx", "place-dwnxg"),
        ("kendall", "place-knncl"),
        ("mit", "place-knncl"),
        ("gov center", "place-gover"),
        ("mass ave", "place-masta"),
        ("south sta", "place-sstat"),
        ("south staton", "place-sstat"),  # typo
    ],
)
def test_station_matching(query, expected):
    best = best_matches(query, STATIONS, key=lambda s: s.name)
    assert best and best[0][0].id == expected


def test_no_match_for_nonsense():
    assert best_matches("xyzzy", STATIONS, key=lambda s: s.name) == []


@pytest.mark.parametrize(
    "query, expected",
    [
        ("Red", ["Red"]),
        ("red line", ["Red"]),
        ("the red line", ["Red"]),
        ("Green", ["Green-B", "Green-C", "Green-D", "Green-E"]),
        ("green line", ["Green-B", "Green-C", "Green-D", "Green-E"]),
        ("B", ["Green-B"]),
        ("the B", ["Green-B"]),
        ("Green-D", ["Green-D"]),
        ("green line e", ["Green-E"]),
        ("1", ["1"]),
        ("bus 1", ["1"]),
        ("SL1", ["741"]),
        ("silver line", ["741", "742"]),
        ("Worcester", ["CR-Worcester"]),
        ("framingham line", ["CR-Worcester"]),
        ("Providence", ["CR-Providence"]),
        ("mattapan", ["Mattapan"]),
        ("ferry", ["Boat-F4"]),
    ],
)
def test_resolve_routes(routes, query, expected):
    assert ids(resolve_routes(query, routes)) == expected


def test_unknown_route(routes):
    assert resolve_routes("Purple Line", routes) == []


def _route(routes, id):
    return next(r for r in routes if r.id == id)


@pytest.mark.parametrize(
    "route_id, text, expected",
    [
        ("Red", "northbound", 1),
        ("Red", "north", 1),
        ("Red", "southbound", 0),
        ("Red", "Alewife", 1),
        ("Red", "to Braintree", 0),
        ("Red", "ashmont", 0),
        ("Red", "inbound", None),  # ambiguous on a line through downtown
        ("Green-C", "inbound", 1),  # Green inbound = East toward downtown
        ("Green-C", "outbound", 0),
        ("Green-C", "Cleveland Circle", 0),
        ("Blue", "inbound", 0),  # Blue inbound = West toward Bowdoin
        ("CR-Worcester", "inbound", 1),
        ("CR-Providence", "Wickford Junction", 0),
        ("Orange", "sideways", None),
    ],
)
def test_resolve_direction(routes, route_id, text, expected):
    assert resolve_direction(text, _route(routes, route_id)) == expected
