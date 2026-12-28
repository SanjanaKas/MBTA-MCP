"""MCP layer: tool/resource/prompt definitions only.

Docstrings here are what the model reads when deciding which tool to call, so they
describe *when* to use each tool and what inputs it accepts, in rider terms.
"""

from __future__ import annotations

import argparse
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Annotated

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from .client import MBTAClient, MBTAError
from .formatting import now_boston
from .transit import TransitService

INSTRUCTIONS = """\
Real-time Boston MBTA transit data: subway, light rail (Green Line, Mattapan),
commuter rail, ferry and bus. All tools accept stop and route names exactly as a rider
would say them ("Park St", "Red Line", "the B", "inbound"), so pass the user's words
through; you do not need ids. Times are already converted to Boston local time and
relative minutes. Answer "when's the next train" questions with next_departures
directly; use find_stop only when you need to show the user stop options.
"""

READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=True, idempotent_hint=True)


def create_server(
    client_factory: Callable[[], MBTAClient] = MBTAClient,
    clock: Callable[[], datetime] = now_boston,
) -> MCPServer:
    # Static resources don't receive a Context, so the lifespan also publishes the
    # service here for them.
    running: dict[str, TransitService] = {}

    @asynccontextmanager
    async def lifespan(_: MCPServer) -> AsyncIterator[TransitService]:
        async with client_factory() as client:
            running["service"] = TransitService(client, clock)
            try:
                yield running["service"]
            finally:
                running.pop("service", None)

    mcp = MCPServer("mbta", instructions=INSTRUCTIONS, lifespan=lifespan)

    def service(ctx: Context) -> TransitService:
        return ctx.request_context.lifespan_context

    async def run(coro):
        try:
            return await coro
        except MBTAError as e:
            raise ToolError(str(e)) from e

    @mcp.tool(annotations=READ_ONLY)
    async def next_departures(
        stop: Annotated[
            str,
            Field(description="Stop or station name as the user said it (e.g. 'Park St', 'harvard'), or a stop id."),
        ],
        ctx: Context,
        route: Annotated[
            str | None,
            Field(
                description="Optional route filter: 'Red', 'Green', 'B', 'Orange Line', 'bus 1', 'Worcester'. Required to find a bus stop by name."
            ),
        ] = None,
        direction: Annotated[
            str | None,
            Field(
                description="Optional direction: 'inbound', 'outbound', 'northbound', or a destination like 'Alewife' or 'Braintree'."
            ),
        ] = None,
        limit: Annotated[int, Field(description="Departures to show per route and direction (1-10).", ge=1, le=10)] = 3,
    ) -> str:
        """Upcoming departures from a stop, using live predictions (falls back to the timetable).

        Use for any "when's the next train/bus" question. Results are grouped by route
        and direction, include minutes-until and clock time, and end with any active
        service alerts for those routes.
        """
        return await run(service(ctx).next_departures(stop, route, direction, limit))

    @mcp.tool(annotations=READ_ONLY)
    async def find_stop(
        query: Annotated[
            str, Field(description="Partial or informal stop name, e.g. 'park st', 'kendall', 'dtx', 'Mass Ave'.")
        ],
        ctx: Context,
        route: Annotated[
            str | None,
            Field(
                description="Restrict to stops on this route. Needed for bus stops, e.g. route='1' for 'Mass Ave @ Holyoke St'."
            ),
        ] = None,
    ) -> str:
        """Search for stations/stops by name and list the routes serving each.

        Searches subway, light rail, commuter rail and ferry stations by default; pass a
        route to search that route's stops (including bus stops).
        """
        return await run(service(ctx).find_stop(query, route))

    @mcp.tool(annotations=READ_ONLY)
    async def service_alerts(
        ctx: Context,
        route: Annotated[
            str | None,
            Field(
                description="Route to check, e.g. 'Red', 'Green', 'Providence', 'bus 28'. Omit for a subway-wide summary."
            ),
        ] = None,
        stop: Annotated[str | None, Field(description="Station to check, e.g. 'South Station'.")] = None,
        include_accessibility: Annotated[bool, Field(description="Include elevator/escalator outages.")] = False,
    ) -> str:
        """Current delays, shuttles, suspensions, detours and closures, most severe first.

        Use for "is the Red Line delayed?", "any problems on the T?", or before
        recommending a route. With no arguments, summarizes subway and light rail.
        """
        return await run(service(ctx).service_alerts(route, stop, include_accessibility))

    @mcp.tool(annotations=READ_ONLY)
    async def plan_trip(
        origin: Annotated[str, Field(description="Starting station, e.g. 'Harvard'.")],
        destination: Annotated[str, Field(description="Destination station, e.g. 'Back Bay'.")],
        ctx: Context,
    ) -> str:
        """Next trips between two rail/ferry stations with live departure and arrival times.

        Handles direct trips and trips with one transfer (e.g. Red → Orange at Downtown
        Crossing). Picks the right direction and branch automatically. Not a full
        multimodal planner: no walking directions and no bus-to-bus transfers.
        """
        return await run(service(ctx).plan_trip(origin, destination))

    @mcp.tool(annotations=READ_ONLY)
    async def route_info(
        route: Annotated[str, Field(description="Route name, e.g. 'Orange', 'Green-D', 'Fitchburg', 'SL1', '66'.")],
        ctx: Context,
    ) -> str:
        """A route's directions (with their terminal destinations) and its stops in order.

        Use to answer "which way is inbound?", "does the D go to Fenway?", or to count
        stops between two stations.
        """
        return await run(service(ctx).route_info(route))

    @mcp.resource("mbta://routes", mime_type="text/plain")
    async def routes_resource() -> str:
        """Every non-bus MBTA route with its id and directions."""
        routes = await running["service"].client.routes()
        lines = []
        for r in routes.values():
            if r.type == 3:
                continue
            dirs = " / ".join(r.direction_label(i) for i in range(len(r.direction_names)))
            lines.append(f"{r.id}\t{r.display_name}\t{r.mode}\t{dirs}")
        return "\n".join(lines)

    @mcp.prompt()
    def commute_check(origin: str, destination: str) -> str:
        """Check my commute: next trips plus any disruptions."""
        return (
            f"I'm commuting from {origin} to {destination} on the MBTA. Use plan_trip to "
            "find my next few options, check service_alerts for every route involved, "
            "and tell me in two or three sentences when I should leave and whether "
            "anything is disrupted."
        )

    return mcp


# Module-level instance so `mcp dev src/mbta_mcp/server.py` can find it.
mcp = create_server()


def main() -> None:
    parser = argparse.ArgumentParser(description="MBTA MCP server")
    parser.add_argument("--transport", choices=["stdio", "streamable-http"], default="stdio")
    args = parser.parse_args()
    # httpx logs every request at INFO; that's noise in a client's MCP server log.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    mcp.run(transport=args.transport)


if __name__ == "__main__":
    main()
