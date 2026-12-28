"""Tool calls exercised against recorded MBTA responses.

Shared by ``scripts/record_fixtures.py`` (which runs them against the live API and
saves every HTTP response) and ``tests/test_scenarios.py`` (which replays them offline
and compares output to ``tests/snapshots``). Add a scenario here, re-record, done.
"""

SCENARIOS: dict[str, tuple[str, dict]] = {
    "find_stop_park_st": ("find_stop", {"query": "park st"}),
    "find_stop_nickname": ("find_stop", {"query": "dtx"}),
    "find_stop_bus": ("find_stop", {"query": "holyoke", "route": "1"}),
    "find_stop_ambiguous": ("find_stop", {"query": "union"}),
    "departures_park_red": ("next_departures", {"stop": "Park St", "route": "Red"}),
    "departures_park_all": ("next_departures", {"stop": "park street"}),
    "departures_kenmore_inbound": ("next_departures", {"stop": "kenmore", "route": "green", "direction": "inbound"}),
    "departures_harvard_to_braintree": (
        "next_departures",
        {"stop": "harvard", "route": "red", "direction": "Braintree"},
    ),
    "departures_commuter_rail": ("next_departures", {"stop": "south station", "route": "Providence"}),
    "departures_wrong_route": ("next_departures", {"stop": "Harvard", "route": "Orange"}),
    "departures_ambiguous_stop": ("next_departures", {"stop": "union"}),
    "departures_unknown_route": ("next_departures", {"stop": "Harvard", "route": "Purple Line"}),
    "alerts_red": ("service_alerts", {"route": "Red"}),
    "alerts_subway": ("service_alerts", {}),
    "route_info_b": ("route_info", {"route": "the B"}),
    "plan_direct": ("plan_trip", {"origin": "Harvard", "destination": "South Station"}),
    "plan_transfer": ("plan_trip", {"origin": "Harvard", "destination": "Back Bay"}),
}
