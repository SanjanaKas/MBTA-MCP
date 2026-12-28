"""Thin async client for the MBTA V3 API (https://api-v3.mbta.com).

Responsibilities: HTTP, error translation, caching of static data, and parsing JSON:API
documents into ``models``. It knows nothing about MCP or about how results are worded.
"""

from __future__ import annotations

import asyncio
import os
import time
from collections.abc import Iterable
from datetime import datetime
from typing import Any

import httpx

from .cache import TTLCache
from .models import Alert, Departure, Route, Stop

API_URL = "https://api-v3.mbta.com"

# Static data refreshes rarely; a few hours keeps us well under rate limits while
# still picking up same-day GTFS changes (e.g. shuttle diversions adding stops).
STATIC_TTL = 6 * 60 * 60

# Modes that have "stations" (location_type=1). Bus stops are searched per route.
RAIL_AND_FERRY_TYPES = "0,1,2,4"

# On a 429, wait for the rate-limit window to reset if it's this close; otherwise fail fast
# rather than leave the model (and the user) hanging.
MAX_RATE_LIMIT_WAIT = 8.0


class MBTAError(RuntimeError):
    """An error talking to the MBTA API, with a message safe to show a user."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class MBTAClient:
    def __init__(
        self,
        api_key: str | None = None,
        *,
        base_url: str = API_URL,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = 10.0,
        cache: TTLCache | None = None,
        max_rate_limit_wait: float = MAX_RATE_LIMIT_WAIT,
    ) -> None:
        api_key = api_key if api_key is not None else os.environ.get("MBTA_API_KEY")
        headers = {"accept": "application/vnd.api+json"}
        if api_key:
            headers["x-api-key"] = api_key
        self._http = httpx.AsyncClient(base_url=base_url, headers=headers, timeout=timeout, transport=transport)
        self._cache = cache or TTLCache()
        self._max_rate_limit_wait = max_rate_limit_wait

    async def aclose(self) -> None:
        await self._http.aclose()

    async def __aenter__(self) -> MBTAClient:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    # ------------------------------------------------------------------ static data

    async def routes(self) -> dict[str, Route]:
        """All routes (incl. bus), keyed by id. Cached."""

        async def fetch() -> dict[str, Route]:
            doc = await self._get(
                "/routes",
                {
                    "fields[route]": "long_name,short_name,type,direction_names,direction_destinations",
                    "sort": "sort_order",
                },
            )
            return {r["id"]: _parse_route(r) for r in doc["data"]}

        return await self._cache.get_or_set("routes", STATIC_TTL, fetch)

    async def stations(self) -> list[Stop]:
        """Every parent station on subway, light rail, commuter rail and ferry. Cached."""

        async def fetch() -> list[Stop]:
            doc = await self._get(
                "/stops",
                {
                    "filter[location_type]": "1",
                    "fields[stop]": "name,municipality",
                },
            )
            return [_parse_stop(s) for s in doc["data"]]

        return await self._cache.get_or_set("stations", STATIC_TTL, fetch)

    async def route_stops(self, route_id: str, direction_id: int | None = None) -> list[Stop]:
        """Stops served by a route, in route order. Rail routes return parent stations. Cached."""

        async def fetch() -> list[Stop]:
            params = {"filter[route]": route_id, "fields[stop]": "name,municipality"}
            if direction_id is not None:
                params["filter[direction_id]"] = str(direction_id)
            doc = await self._get("/stops", params)
            return [_parse_stop(s) for s in doc["data"]]

        return await self._cache.get_or_set(("route_stops", route_id, direction_id), STATIC_TTL, fetch)

    async def stop_routes(self, stop_id: str) -> list[Route]:
        """Routes serving a stop or station. Cached."""

        async def fetch() -> list[str]:
            doc = await self._get("/routes", {"filter[stop]": stop_id, "fields[route]": "type"})
            return [r["id"] for r in doc["data"]]

        ids = set(await self._cache.get_or_set(("stop_routes", stop_id), STATIC_TTL, fetch))
        # Return in the MBTA's own sort order: rapid transit, then commuter rail, then bus.
        return [r for r in (await self.routes()).values() if r.id in ids]

    async def stop(self, stop_id: str) -> Stop | None:
        """Look up a single stop by id (any location type). Cached."""

        async def fetch() -> Stop | None:
            try:
                doc = await self._get(f"/stops/{stop_id}", {"fields[stop]": "name,municipality,platform_name"})
            except MBTAError as e:
                if e.status == 404:
                    return None
                raise
            return _parse_stop(doc["data"])

        return await self._cache.get_or_set(("stop", stop_id), STATIC_TTL, fetch)

    # ------------------------------------------------------------------ live data

    async def predictions(
        self,
        stop_ids: Iterable[str],
        route_ids: Iterable[str] | None = None,
        direction_id: int | None = None,
    ) -> list[Departure]:
        """Real-time predictions at one or more stops, soonest first. Never cached."""
        params = {
            "filter[stop]": ",".join(stop_ids),
            "include": "trip,stop",
            "fields[trip]": "headsign",
            "fields[stop]": "name,platform_name",
            "sort": "departure_time",
        }
        if route_ids:
            params["filter[route]"] = ",".join(route_ids)
        if direction_id is not None:
            params["filter[direction_id]"] = str(direction_id)
        doc = await self._get("/predictions", params)
        return _parse_departures(doc, realtime=True)

    async def schedules(
        self,
        stop_ids: Iterable[str],
        now: datetime,
        route_ids: Iterable[str] | None = None,
        direction_id: int | None = None,
        limit: int = 10,
    ) -> list[Departure]:
        """Scheduled (timetable) departures from ``now`` onward today."""
        params = {
            "filter[stop]": ",".join(stop_ids),
            "filter[date]": now.date().isoformat(),
            "filter[min_time]": now.strftime("%H:%M"),
            "include": "trip,stop",
            "fields[trip]": "headsign",
            "fields[stop]": "name,platform_name",
            "fields[schedule]": "arrival_time,departure_time,direction_id,stop_sequence",
            "sort": "departure_time",
            "page[limit]": str(limit),
        }
        if route_ids:
            params["filter[route]"] = ",".join(route_ids)
        if direction_id is not None:
            params["filter[direction_id]"] = str(direction_id)
        doc = await self._get("/schedules", params)
        return _parse_departures(doc, realtime=False)

    async def alerts(self, route_ids: Iterable[str] | None = None, stop_id: str | None = None) -> list[Alert]:
        """Alerts in effect right now that affect riders (boarding, exiting or riding)."""
        params = {"filter[datetime]": "NOW", "filter[activity]": "BOARD,EXIT,RIDE"}
        if route_ids:
            params["filter[route]"] = ",".join(route_ids)
        if stop_id:
            params["filter[stop]"] = stop_id
        doc = await self._get("/alerts", params)
        return [_parse_alert(a) for a in doc["data"]]

    # ------------------------------------------------------------------ transport

    async def _get(self, path: str, params: dict[str, str]) -> dict[str, Any]:
        r = await self._send(path, params)
        if r.status_code == 429:
            wait = _seconds_until_reset(r)
            if wait is not None and wait <= self._max_rate_limit_wait:
                await asyncio.sleep(wait)
                r = await self._send(path, params)
        if r.status_code == 429:
            raise MBTAError(
                "MBTA API rate limit hit. Set MBTA_API_KEY (free at api-v3.mbta.com) "
                "to raise the limit from 20 to 1000 requests/minute.",
                429,
            )
        if r.status_code >= 400:
            raise MBTAError(f"MBTA API returned {r.status_code} for {path}.", r.status_code)
        return r.json()

    async def _send(self, path: str, params: dict[str, str]) -> httpx.Response:
        try:
            return await self._http.get(path, params=params)
        except httpx.TimeoutException as e:
            raise MBTAError("The MBTA API timed out. Try again in a moment.") from e
        except httpx.HTTPError as e:
            raise MBTAError(f"Could not reach the MBTA API ({type(e).__name__}).") from e


def _seconds_until_reset(r: httpx.Response) -> float | None:
    try:
        reset = float(r.headers["x-ratelimit-reset"])
    except (KeyError, ValueError):
        return None
    return max(0.0, reset - time.time()) + 0.25


# ---------------------------------------------------------------------- parsing


def _parse_route(r: dict[str, Any]) -> Route:
    a = r["attributes"]
    return Route(
        id=r["id"],
        long_name=a.get("long_name") or "",
        short_name=a.get("short_name") or "",
        type=a.get("type", -1),
        direction_names=tuple(a.get("direction_names") or ()),
        direction_destinations=tuple(a.get("direction_destinations") or ()),
    )


def _parse_stop(s: dict[str, Any]) -> Stop:
    a = s.get("attributes") or {}
    parent = ((s.get("relationships") or {}).get("parent_station") or {}).get("data")
    return Stop(
        id=s["id"],
        name=a.get("name") or s["id"],
        municipality=a.get("municipality"),
        platform_name=a.get("platform_name"),
        parent_station=parent["id"] if parent else None,
    )


def _rel_id(resource: dict[str, Any], name: str) -> str | None:
    data = ((resource.get("relationships") or {}).get(name) or {}).get("data")
    return data["id"] if data else None


def _ts(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def _parse_departures(doc: dict[str, Any], *, realtime: bool) -> list[Departure]:
    included = {(i["type"], i["id"]): i for i in doc.get("included", [])}
    out = []
    for p in doc["data"]:
        a = p["attributes"]
        trip_id = _rel_id(p, "trip") or ""
        stop_id = _rel_id(p, "stop")
        trip = included.get(("trip", trip_id), {}).get("attributes", {})
        stop_res = included.get(("stop", stop_id), {})
        stop = stop_res.get("attributes", {})
        out.append(
            Departure(
                route_id=_rel_id(p, "route") or "",
                direction_id=a.get("direction_id", 0),
                trip_id=trip_id,
                headsign=a.get("trip_headsign") or trip.get("headsign"),
                time=_ts(a.get("departure_time")),
                arrival_time=_ts(a.get("arrival_time")),
                stop_id=stop_id,
                station_id=_rel_id(stop_res, "parent_station") or stop_id,
                stop_sequence=a.get("stop_sequence"),
                status=a.get("status"),
                platform_name=stop.get("platform_name"),
                realtime=realtime,
                cancelled=a.get("schedule_relationship") in ("CANCELLED", "SKIPPED"),
            )
        )
    return out


def _parse_alert(a: dict[str, Any]) -> Alert:
    at = a["attributes"]
    return Alert(
        id=a["id"],
        header=" ".join((at.get("header") or at.get("short_header") or "").split()),
        effect=at.get("effect") or "UNKNOWN",
        severity=at.get("severity") or 0,
        cause=at.get("cause"),
        description=at.get("description"),
        lifecycle=at.get("lifecycle"),
        active_period=tuple((_ts(p.get("start")), _ts(p.get("end"))) for p in at.get("active_period") or ()),
        route_ids=frozenset(e["route"] for e in at.get("informed_entity") or () if e.get("route")),
        url=at.get("url"),
    )
