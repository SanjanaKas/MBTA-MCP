# mbta-mcp

An [MCP](https://modelcontextprotocol.io) server that gives AI assistants live Boston
MBTA data (subway, Green Line, commuter rail, ferry and bus) from the
[MBTA V3 API](https://api-v3.mbta.com).

Ask Claude *"when's the next Red Line train from Park St?"* and it calls one tool and
gets back exactly what a rider needs:

```
Park Street — as of 3:27 PM
Red Line · North to Alewife:
  - Alewife: in 1 min (3:28 PM)
  - Alewife: in 5 min (3:33 PM)
  - Alewife: in 13 min (3:40 PM)
Red Line · South to Ashmont/Braintree:
  - Ashmont: in 5 min (3:33 PM)
  - Braintree: in 8 min (3:36 PM)
  - Ashmont: in 12 min (3:39 PM)
Active alerts:
- [Delays, severity 4/10] Red Line: Delays of about 15 minutes due to a disabled train at Wollaston. (until 5:27 PM)
```

## Tools

| Tool | Answers | Example arguments |
|---|---|---|
| `next_departures` | "When's the next train/bus?" | `stop="Park St", route="Red", direction="Alewife"` |
| `plan_trip` | "How do I get from A to B, and when?" Live times, direct or one transfer | `origin="Harvard", destination="Back Bay"` |
| `service_alerts` | "Is the Green Line delayed?" | `route="Green"` or nothing for a subway-wide summary |
| `find_stop` | "What's the stop near…?" Lists matching stops and the routes serving them | `query="dtx"`, `query="holyoke", route="1"` |
| `route_info` | "Which way is inbound? Does the D stop at Fenway?" | `route="the B"` |

Also exposed: an `mbta://routes` resource (all rail/ferry routes with directions) and a
`commute_check(origin, destination)` prompt.

## Quick start

Requires [uv](https://docs.astral.sh/uv/). Python 3.12+ is fetched automatically.

```bash
git clone <this repo> && cd MBTA-MCP
uv sync
uv run mcp dev src/mbta_mcp/server.py     # opens the MCP Inspector to try tools by hand
```

**API key (recommended):** without one the MBTA allows 20 requests/minute, which a few
questions can exhaust. A free key raises it to 1000/min:
[api-v3.mbta.com/register](https://api-v3.mbta.com/register). Pass it as `MBTA_API_KEY`.

### Claude Code

```bash
claude mcp add mbta -e MBTA_API_KEY=your-key -- uv --directory /path/to/MBTA-MCP run mbta-mcp
```

### Claude Desktop

Add to `~/Library/Application Support/Claude/claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "mbta": {
      "command": "uv",
      "args": ["--directory", "/path/to/MBTA-MCP", "run", "mbta-mcp"],
      "env": { "MBTA_API_KEY": "your-key" }
    }
  }
}
```

### Hosted (HTTP)

```bash
uv run mbta-mcp --transport streamable-http   # serves on http://127.0.0.1:8000/mcp
```

## Design choices

The interesting part of an MCP server isn't the HTTP calls. It's deciding what the
model should see. These choices drove the design:

**Tools match how riders ask questions, not how the API is shaped.** The MBTA API has
around 20 resource types. The server exposes 5 tools, each named after a question.
Every tool accepts names the way people say them (`"Park St"`, `"the B"`, `"bus 1"`,
`"inbound"`) and resolves ids internally, so *"next inbound C train at Kenmore"* is
one call instead of `find_stop` → look up route → look up direction → `predictions`.
`find_stop` exists for when the model needs to show options, not as a required first
step.

**Fuzzy matching tuned to Boston.** [`matching.py`](src/mbta_mcp/matching.py)
normalizes abbreviations (`st`, `sq`, `ctr`, `mass ave`), local nicknames (`dtx`,
`gov center`, `dudley` → Nubian), and typos. Route families expand (`"Green"` → all
four branches, `"silver line"` → SL1–SLW). An exact alias beats a fuzzy hit, so `"1"`
is Bus 1 and never SL1. A fuzzy stop match is used only if it's strong and clearly
ahead of the runner-up (`"harvard"` → Harvard, not Harvard Avenue). Otherwise the tool
returns the candidates with ids and lets the model ask the user, rather than guessing.

**Direction is tricky on purpose.** Riders say "inbound", but GTFS calls Green Line
directions West/East and the Red Line South/North. The server maps inbound → East
for Green, → West for Blue, and accepts terminal names (`"Braintree"`, `"to Alewife"`).
On the Red and Orange Lines "inbound" depends on which side of downtown you're on, so
the server doesn't guess. It tells the model which directions have service.

**Plain text out, with times already computed.** Tools return compact text, not JSON.
It costs a fraction of the tokens, and timestamps are already turned into
`in 4 min (3:27 PM)` in Boston time, so the model never does timezone math. Platform
status text (`Boarding`, `Stopped 2 stops away`) is passed through verbatim because
that's what the countdown signs show.

**Graceful degradation.** No live predictions (late night, commuter rail more than an
hour out)? Fall back to the timetable and label it `[scheduled]`. Trains that end their
trip at a stop (arrival time but no departure time) are hidden. Cancelled trips are
marked as cancelled. Relevant high-severity alerts are attached to departures, so the
model mentions a 15-minute delay without being asked. API failures become MCP tool
errors with a usable message, such as "set MBTA_API_KEY to raise the rate limit".

**Trip planning that gets branches right for free.** `plan_trip` requests predictions
for the origin and destination together and pairs them by trip id, keeping only trips
where the destination comes later in the trip (`stop_sequence`). That handles direction
and the Ashmont/Braintree branch split without any route geometry. For one-transfer
trips it intersects the routes' station lists, then chains real departures with a
2-minute minimum connection.

**Respecting the API.** Static data (routes, stations, which routes serve a stop) is
cached for 6 hours in a small async TTL cache. Concurrent requests for the same key
share one fetch, so a burst of parallel tool calls on a cold start doesn't fan out.
Live data is never cached. Requests use JSON:API sparse fieldsets to fetch only the
attributes we need. On a 429, the client waits for the rate-limit window to reset if
that's only a few seconds away. Otherwise it fails fast.

## Architecture

```
src/mbta_mcp/
├── server.py      MCP layer only: tool definitions, docstrings the model reads, error mapping
├── transit.py     One method per tool: resolve names → call client → format text
├── client.py      MBTA HTTP client: caching, rate limits, JSON:API → dataclasses
├── matching.py    Fuzzy stop/route/direction resolution
├── formatting.py  Relative times, departure and alert lines
├── models.py      Route, Stop, Departure, Alert
└── cache.py       Async TTL cache with in-flight de-duplication
```

Each layer can be tested on its own: `client` knows nothing about MCP, and `transit`
takes an injectable clock.

## Tests

```bash
uv run pytest
```

CI runs fully offline:

- **Unit tests** cover matching, formatting, caching, and client error handling (429
  retry, network failure, 404).
- **Scenario tests** replay [`tests/scenarios.py`](tests/scenarios.py) against a
  cassette of real API responses ([`tests/fixtures/cassette.json`](tests/fixtures/cassette.json))
  with the clock frozen at recording time. They compare output to
  [`tests/snapshots/`](tests/snapshots), the exact text the model would see. Any request
  missing from the cassette fails loudly.
- **Protocol tests** drive the server through the MCP SDK's in-process client: tool
  schemas, annotations, error propagation, the resource, and the prompt.

To refresh the recordings from the live API:

```bash
MBTA_API_KEY=your-key uv run python scripts/record_fixtures.py
```

The recorder runs through the real `MBTAClient` with a recording transport, so the
cassette always contains exactly the requests the code makes.

## Limitations and ideas

- `plan_trip` covers rail and ferry with at most one transfer. It doesn't give walking
  directions or bus-to-bus routing.
- Bus stops are found by name only within a route (`find_stop("holyoke", route="1")`).
  There are about 8,000 of them, so a global fuzzy search would mostly return noise.
  A natural next step is `nearby_stops(lat, lon)` using the API's location filter.
- After midnight the timetable fallback uses the calendar date, not the MBTA's service
  day, which runs until about 3 AM.
- Voice: the tool output is already speakable, so the server could sit behind a
  speech-to-text front end and answer transit questions by voice.
