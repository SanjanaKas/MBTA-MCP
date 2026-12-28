"""Small, typed views of the MBTA V3 JSON:API resources we care about.

The raw API responses are verbose (links, relationships, sparse includes). Parsing
them into these dataclasses at the client boundary means the rest of the code never
touches raw JSON.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

# GTFS route_type values used by the MBTA.
ROUTE_TYPES = {
    0: "Light Rail",
    1: "Subway",
    2: "Commuter Rail",
    3: "Bus",
    4: "Ferry",
}


@dataclass(frozen=True)
class Route:
    id: str
    long_name: str
    short_name: str
    type: int
    direction_names: tuple[str, ...] = ()
    direction_destinations: tuple[str, ...] = ()

    @property
    def display_name(self) -> str:
        """How a rider would say it: 'Red Line', 'Green Line B', 'Bus 1'."""
        if self.type == 3:
            return f"Bus {self.short_name or self.id}"
        if self.id.startswith("Green-") and self.short_name:
            return f"Green Line {self.short_name}"
        return self.long_name or self.short_name or self.id

    @property
    def mode(self) -> str:
        return ROUTE_TYPES.get(self.type, "Transit")

    def direction_label(self, direction_id: int) -> str:
        """e.g. 'Northbound to Alewife' / 'Inbound to South Station'."""
        name = _get(self.direction_names, direction_id)
        dest = _get(self.direction_destinations, direction_id)
        if name and dest:
            return f"{name} to {dest}"
        return dest or name or f"direction {direction_id}"


@dataclass(frozen=True)
class Stop:
    id: str
    name: str
    municipality: str | None = None
    platform_name: str | None = None
    parent_station: str | None = None


@dataclass(frozen=True)
class Departure:
    route_id: str
    direction_id: int
    trip_id: str
    headsign: str | None
    time: datetime | None
    stop_id: str | None = None
    station_id: str | None = None  # parent station of stop_id, or stop_id itself
    stop_sequence: int | None = None
    arrival_time: datetime | None = None
    status: str | None = None
    platform_name: str | None = None
    realtime: bool = True
    cancelled: bool = False


@dataclass(frozen=True)
class Alert:
    id: str
    header: str
    effect: str
    severity: int
    cause: str | None = None
    description: str | None = None
    lifecycle: str | None = None
    active_period: tuple[tuple[datetime | None, datetime | None], ...] = ()
    route_ids: frozenset[str] = field(default_factory=frozenset)
    url: str | None = None


def _get(seq: tuple[str, ...], i: int) -> str | None:
    return seq[i] if 0 <= i < len(seq) and seq[i] else None
