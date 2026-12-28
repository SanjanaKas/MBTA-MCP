"""The question-answering layer: one method per MCP tool, each returning plain text.

Everything here works in terms of what a rider says ("Park St", "Red Line",
"inbound") and resolves those to API ids internally, so the model can usually answer
a question with a single tool call.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta

from . import formatting as fmt
from .client import MBTAClient
from .matching import best_matches, resolve_direction, resolve_routes, score
from .models import Departure, Route, Stop

# A fuzzy station match is used without asking only if it's strong and clearly ahead.
CONFIDENT_SCORE = 85.0
CONFIDENT_MARGIN = 4.0
MIN_TRANSFER = timedelta(minutes=2)
# Transfer itineraries arriving this much later than the best one aren't worth listing.
MAX_ITINERARY_SPREAD = timedelta(minutes=20)
SUBWAY_TYPES = (0, 1)


@dataclass
class StopMatch:
    """Result of resolving free text to a stop: either one stop or candidates."""

    stop: Stop | None
    candidates: list[tuple[Stop, float]]

    def ask(self, query: str) -> str:
        if not self.candidates:
            return f"No stop found matching '{query}'. Try find_stop with a different spelling."
        lines = [f"'{query}' is ambiguous. Did you mean:"]
        lines += [f"- {s.name} (id: {s.id}{_town(s)})" for s, _ in self.candidates]
        lines.append("Call again with the exact name or id.")
        return "\n".join(lines)


class TransitService:
    def __init__(self, client: MBTAClient, clock: Callable[[], datetime] = fmt.now_boston) -> None:
        self.client = client
        self.clock = clock

    # ================================================================== find_stop

    async def find_stop(self, query: str, route: str | None = None, limit: int = 5) -> str:
        routes: list[Route] = []
        if route:
            routes = resolve_routes(route, (await self.client.routes()).values())
            if not routes:
                return await self._unknown_route(route)
        matches = await self._search_stops(query, routes, limit)
        if matches:
            # Don't pad a strong hit with weak lookalikes ("Park Street" → "Amory Street").
            top = matches[0][1]
            matches = [(s, sc) for s, sc in matches if sc >= top - 25]
        if not matches:
            where = f" on {_names(routes)}" if routes else ""
            hint = "" if routes else " For a bus stop, pass the bus route too (e.g. route='1')."
            return f"No stops matching '{query}'{where}.{hint}"
        served = await asyncio.gather(*(self.client.stop_routes(s.id) for s, _ in matches))
        lines = []
        for (stop, _), stop_routes in zip(matches, served, strict=True):
            lines.append(f"- {stop.name} (id: {stop.id}{_town(stop)}) — {_names(stop_routes) or 'no regular service'}")
        return "\n".join(lines)

    async def _search_stops(self, query: str, routes: list[Route], limit: int) -> list[tuple[Stop, float]]:
        if routes:
            stop_lists = await asyncio.gather(*(self.client.route_stops(r.id) for r in routes))
            pool = {s.id: s for stops in stop_lists for s in stops}.values()
        else:
            pool = await self.client.stations()
        return best_matches(query, pool, key=lambda s: s.name, limit=limit)

    async def resolve_stop(self, query: str, routes: list[Route] | None = None) -> StopMatch:
        query = query.strip()
        # Ids pass straight through ("place-pktrm", "70075", bus stop "2167").
        if query.startswith("place-") or query.isdigit() or "-" in query and " " not in query:
            stop = await self.client.stop(query)
            if stop:
                return StopMatch(stop, [])
        matches = await self._search_stops(query, routes or [], limit=5)
        if not matches and routes:
            # The user may have named a station the route doesn't serve, or a typo'd route.
            matches = await self._search_stops(query, [], limit=5)
        if matches:
            top_stop, top = matches[0]
            runner_up = matches[1][1] if len(matches) > 1 else 0.0
            if top >= CONFIDENT_SCORE and top - runner_up >= CONFIDENT_MARGIN:
                return StopMatch(top_stop, matches)
            if top == 100.0:
                return StopMatch(top_stop, matches)
        return StopMatch(None, matches)

    # ================================================================== next_departures

    async def next_departures(
        self,
        stop: str,
        route: str | None = None,
        direction: str | None = None,
        limit: int = 3,
    ) -> str:
        limit = max(1, min(limit, 10))
        all_routes = await self.client.routes()
        routes: list[Route] = []
        if route:
            routes = resolve_routes(route, all_routes.values())
            if not routes:
                return await self._unknown_route(route)

        match = await self.resolve_stop(stop, routes)
        if not match.stop:
            return match.ask(stop)
        station = match.stop

        if routes:
            serving = await self.client.stop_routes(station.id)
            if serving and not {r.id for r in serving} & {r.id for r in routes}:
                return f"{_names(routes)} doesn't serve {station.name}. Routes there: {_names(serving)}."

        route_ids = [r.id for r in routes] or None
        # Single-route queries can push the direction filter to the API.
        direction_id = resolve_direction(direction, routes[0]) if direction and len(routes) == 1 else None
        now = self.clock()

        preds, alerts = await asyncio.gather(
            self.client.predictions([station.id], route_ids, direction_id),
            self._alerts_for(station, routes),
        )
        deps = self._usable(preds, now)
        source = "live"
        if not deps:
            scheduled = await self.client.schedules([station.id], now, route_ids, direction_id, limit=20)
            deps = self._usable(scheduled, now)
            source = "scheduled"

        if direction and direction_id is None:
            filtered = [d for d in deps if _matches_direction(d, direction, all_routes)]
            if not filtered and deps:
                options = sorted({_dir_label(d, all_routes) for d in deps})
                message = (
                    f"No departures from {station.name} match direction '{direction}'. "
                    f"Directions with service now: {'; '.join(options)}."
                )
                return "\n".join([message, *self._alert_footer(alerts, now)])
            deps = filtered

        header = f"{station.name} — as of {fmt.clock(now)}"
        if not deps:
            what = f" for {_names(routes)}" if routes else ""
            body = f"No upcoming departures{what} found (no live predictions and nothing left on today's schedule)."
            return "\n".join([header, body, *self._alert_footer(alerts, now)])

        lines = [header]
        if source == "scheduled":
            lines.append("No live predictions right now; showing the timetable.")
        for (route_id, direction_id_), group in _group(deps):
            r = all_routes.get(route_id)
            label = f"{r.display_name} · {r.direction_label(direction_id_)}" if r else route_id
            lines.append(f"{label}:")
            for d in group[:limit]:
                lines.append(f"  - {fmt.departure_detail(d, r, now)}")
        lines += self._alert_footer(alerts, now)
        return "\n".join(lines)

    @staticmethod
    def _usable(deps: Iterable[Departure], now: datetime) -> list[Departure]:
        """Drop drop-off-only stops (no departure time) and trains that already left."""
        cutoff = now - timedelta(seconds=30)
        return sorted((d for d in deps if d.time and d.time >= cutoff), key=lambda d: d.time)

    async def _alerts_for(self, station: Stop, routes: list[Route]):
        route_ids = [r.id for r in routes] or [r.id for r in await self.client.stop_routes(station.id)]
        return await self.client.alerts(route_ids or None)

    def _alert_footer(self, alerts, now: datetime) -> list[str]:
        relevant = [
            a
            for a in alerts
            if a.severity >= 3 and a.effect not in ("ELEVATOR_CLOSURE", "ESCALATOR_CLOSURE", "PARKING_CLOSURE")
        ]
        if not relevant:
            return []
        relevant.sort(key=lambda a: -a.severity)
        lines = ["Active alerts:"] + [fmt.alert_line(a, now) for a in relevant[:3]]
        if len(relevant) > 3:
            lines.append(f"(+{len(relevant) - 3} more — use service_alerts for details)")
        return lines

    # ================================================================== service_alerts

    async def service_alerts(
        self,
        route: str | None = None,
        stop: str | None = None,
        include_accessibility: bool = False,
    ) -> str:
        all_routes = await self.client.routes()
        routes: list[Route] = []
        station: Stop | None = None
        if route:
            routes = resolve_routes(route, all_routes.values())
            if not routes:
                return await self._unknown_route(route)
        if stop:
            match = await self.resolve_stop(stop, routes)
            if not match.stop:
                return match.ask(stop)
            station = match.stop

        if routes:
            scope = _names(routes)
            alerts = await self.client.alerts([r.id for r in routes], station.id if station else None)
        elif station:
            scope = station.name
            alerts = await self.client.alerts(None, station.id)
        else:
            scope = "subway and light rail"
            subway = [r.id for r in all_routes.values() if r.type in SUBWAY_TYPES]
            alerts = await self.client.alerts(subway)
        if routes and station:
            scope = f"{scope} at {station.name}"

        now = self.clock()
        hidden = 0
        if not include_accessibility:
            access = ("ELEVATOR_CLOSURE", "ESCALATOR_CLOSURE", "ACCESS_ISSUE")
            hidden = sum(a.effect in access for a in alerts)
            alerts = [a for a in alerts if a.effect not in access]
        alerts.sort(key=lambda a: (-a.severity, a.header))

        if not alerts:
            lines = [f"No active service alerts for {scope}. Service is running normally."]
        else:
            lines = [f"{len(alerts)} active alert(s) for {scope}:"]
            lines += [fmt.alert_line(a, now, verbose=len(alerts) <= 3) for a in alerts[:10]]
            if len(alerts) > 10:
                lines.append(f"(+{len(alerts) - 10} lower-severity alerts not shown)")
        if hidden:
            lines.append(
                f"{hidden} elevator/escalator/accessibility alert(s) hidden; pass include_accessibility=true to see them."
            )
        return "\n".join(lines)

    # ================================================================== route_info

    async def route_info(self, route: str) -> str:
        routes = resolve_routes(route, (await self.client.routes()).values())
        if not routes:
            return await self._unknown_route(route)
        blocks = []
        for r in routes[:6]:
            stops = await self.client.route_stops(r.id, 0)
            directions = " / ".join(r.direction_label(i) for i in range(len(r.direction_names)))
            blocks.append(
                f"{r.display_name} ({r.mode}, id: {r.id})\n"
                f"Directions: {directions}\n"
                f"{len(stops)} stops ({r.direction_label(0)} order): " + ", ".join(s.name for s in stops)
            )
        if len(routes) > 6:
            blocks.append(f"(+{len(routes) - 6} more routes: {_names(routes[6:])})")
        return "\n\n".join(blocks)

    # ================================================================== plan_trip

    async def plan_trip(self, origin: str, destination: str, limit: int = 3) -> str:
        o_match, d_match = await asyncio.gather(self.resolve_stop(origin), self.resolve_stop(destination))
        if not o_match.stop:
            return o_match.ask(origin)
        if not d_match.stop:
            return d_match.ask(destination)
        o, d = o_match.stop, d_match.stop
        if o.id == d.id:
            return f"{o.name} is both the origin and destination."

        all_routes = await self.client.routes()
        o_routes, d_routes = await asyncio.gather(self.client.stop_routes(o.id), self.client.stop_routes(d.id))
        now = self.clock()
        header = f"{o.name} → {d.name} — as of {fmt.clock(now)}"

        shared = [r for r in o_routes if r.id in {x.id for x in d_routes}]
        if shared:
            legs = await self._direct_legs(o, d, shared, now)
            if legs:
                lines = [header, "Direct (no transfer):"]
                lines += [_leg_line(dep, arr, all_routes, now) for dep, arr in legs[:limit]]
                return "\n".join(lines)

        itineraries = await self._one_transfer(o, d, o_routes, d_routes, now)
        if itineraries:
            lines = [header, "With one transfer:"]
            for leg1, leg2, via in itineraries[:limit]:
                lines.append(_itinerary_line(leg1, leg2, via, all_routes, now))
            return "\n".join(lines)

        if shared:
            return f"{header}\n{_names(shared)} connects these stops, but no upcoming trips were found today."
        return (
            f"{header}\nNo direct route or single-transfer rail connection found. "
            f"{o.name} is served by {_names(o_routes) or 'nothing'}; {d.name} by {_names(d_routes) or 'nothing'}."
        )

    async def _direct_legs(
        self, o: Stop, d: Stop, routes: list[Route], after: datetime
    ) -> list[tuple[Departure, Departure]]:
        """Trips that stop at ``o`` and later at ``d``, soonest first.

        Matching origin and destination predictions by trip id (and comparing
        stop_sequence) gets direction and branch right for free: a Braintree train
        never shows up as a way to reach Ashmont.
        """
        ids = [r.id for r in routes]
        legs = _pair_by_trip(await self.client.predictions([o.id, d.id], ids), o.id, d.id, after)
        if not legs:
            scheduled = await self.client.schedules([o.id, d.id], after, ids, limit=100)
            legs = _pair_by_trip(scheduled, o.id, d.id, after)
        return legs

    async def _one_transfer(self, o: Stop, d: Stop, o_routes: list[Route], d_routes: list[Route], now: datetime):
        o_rail = [r for r in o_routes if r.type != 3]
        d_rail = [r for r in d_routes if r.type != 3]
        if not o_rail or not d_rail:
            return []
        rail = list({*o_rail, *d_rail})
        stop_lists = await asyncio.gather(*(self.client.route_stops(r.id) for r in rail))
        stops_by_route = dict(zip([r.id for r in rail], stop_lists, strict=True))

        options: dict[str, tuple[Stop, list[Route], list[Route]]] = {}
        for ro in o_rail:
            o_stops = {s.id: s for s in stops_by_route[ro.id]}
            for rd in d_rail:
                for s in stops_by_route[rd.id]:
                    if s.id in o_stops and s.id not in (o.id, d.id):
                        via, r1, r2 = options.setdefault(s.id, (s, [], []))
                        if ro not in r1:
                            r1.append(ro)
                        if rd not in r2:
                            r2.append(rd)

        async def evaluate(via: Stop, r1: list[Route], r2: list[Route]):
            first = await self._direct_legs(o, via, r1, now)
            if not first:
                return None
            arrive = first[0][1].arrival_time or first[0][1].time
            second = await self._direct_legs(via, d, r2, arrive + MIN_TRANSFER)
            if not second:
                return None
            return first[0], second[0], via

        # Bound live lookups: prefer transfer points that are rapid-transit stations.
        candidates = sorted(options.values(), key=lambda v: -sum(r.type in SUBWAY_TYPES for r in v[1] + v[2]))[:4]
        results = [x for x in await asyncio.gather(*(evaluate(*c) for c in candidates)) if x]
        arrival = lambda x: x[1][1].arrival_time or x[1][1].time  # noqa: E731
        results.sort(key=arrival)
        return [x for x in results if arrival(x) <= arrival(results[0]) + MAX_ITINERARY_SPREAD]

    # ================================================================== helpers

    async def _unknown_route(self, query: str) -> str:
        routes = (await self.client.routes()).values()
        guesses = best_matches(query, routes, key=lambda r: [r.display_name, r.long_name], limit=3, min_score=45)
        hint = f" Did you mean: {', '.join(f'{r.display_name} (id: {r.id})' for r, _ in guesses)}?" if guesses else ""
        return f"Unknown route '{query}'.{hint}"


# ---------------------------------------------------------------------- module helpers


def _town(stop: Stop) -> str:
    return f", {stop.municipality}" if stop.municipality else ""


def _names(routes: Iterable[Route]) -> str:
    seen: list[str] = []
    for r in routes:
        if r.display_name not in seen:
            seen.append(r.display_name)
    return ", ".join(seen)


def _group(deps: list[Departure]) -> list[tuple[tuple[str, int], list[Departure]]]:
    """Group by (route, direction), ordered by each group's soonest departure."""
    groups: dict[tuple[str, int], list[Departure]] = {}
    for d in deps:
        groups.setdefault((d.route_id, d.direction_id), []).append(d)
    return list(groups.items())


def _dir_label(d: Departure, routes: dict[str, Route]) -> str:
    r = routes.get(d.route_id)
    return f"{r.display_name} {r.direction_label(d.direction_id)}" if r else f"{d.route_id} {d.direction_id}"


def _matches_direction(d: Departure, text: str, routes: dict[str, Route]) -> bool:
    r = routes.get(d.route_id)
    if r and resolve_direction(text, r) == d.direction_id:
        return True
    return bool(d.headsign) and score(text.removeprefix("to ").strip(), d.headsign) >= 80


def _pair_by_trip(deps: list[Departure], o_id: str, d_id: str, after: datetime) -> list[tuple[Departure, Departure]]:
    at_o: dict[str, Departure] = {}
    at_d: dict[str, Departure] = {}
    for dep in deps:
        if dep.cancelled:
            continue
        if dep.station_id == o_id and dep.time:
            at_o.setdefault(dep.trip_id, dep)
        elif dep.station_id == d_id and (dep.arrival_time or dep.time):
            at_d.setdefault(dep.trip_id, dep)
    legs = []
    for trip_id, dep in at_o.items():
        arr = at_d.get(trip_id)
        if not arr or dep.time < after - timedelta(seconds=30):
            continue
        if dep.stop_sequence is not None and arr.stop_sequence is not None and arr.stop_sequence <= dep.stop_sequence:
            continue
        legs.append((dep, arr))
    legs.sort(key=lambda pair: pair[0].time)
    return legs


def _route_name(route_id: str, routes: dict[str, Route]) -> str:
    r = routes.get(route_id)
    return r.display_name if r else route_id


def _leg_line(dep: Departure, arr: Departure, routes: dict[str, Route], now: datetime) -> str:
    arrive = arr.arrival_time or arr.time
    ride = int((arrive - dep.time).total_seconds() // 60)
    tag = "" if dep.realtime else " [scheduled]"
    return (
        f"- {_route_name(dep.route_id, routes)} → {dep.headsign}: leaves {fmt.relative(dep.time, now)} "
        f"({fmt.clock(dep.time)}), arrives {fmt.clock(arrive)} · {ride} min ride{tag}"
    )


def _itinerary_line(leg1, leg2, via: Stop, routes: dict[str, Route], now: datetime) -> str:
    (d1, _), (d2, a2) = leg1, leg2
    arrive = a2.arrival_time or a2.time
    total = int((arrive - d1.time).total_seconds() // 60)
    tag = "" if d1.realtime and d2.realtime else " [includes scheduled times]"
    return (
        f"- {_route_name(d1.route_id, routes)} → {d1.headsign}, leaves {fmt.relative(d1.time, now)} "
        f"({fmt.clock(d1.time)}); transfer at {via.name} to {_route_name(d2.route_id, routes)} "
        f"→ {d2.headsign} at {fmt.clock(d2.time)}; arrive {fmt.clock(arrive)} · {total} min total{tag}"
    )
