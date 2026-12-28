import asyncio
import time

import httpx
import pytest

from mbta_mcp.cache import TTLCache
from mbta_mcp.client import MBTAClient, MBTAError


def client_with(handler, **kw) -> MBTAClient:
    return MBTAClient(api_key="test-key", transport=httpx.MockTransport(handler), **kw)


async def test_sends_api_key_header():
    seen = {}

    def handler(request):
        seen.update(request.headers)
        return httpx.Response(200, json={"data": []})

    async with client_with(handler) as c:
        await c.alerts()
    assert seen["x-api-key"] == "test-key"


async def test_static_data_is_cached():
    calls = 0

    def handler(request):
        nonlocal calls
        calls += 1
        return httpx.Response(200, json={"data": [{"id": "Red", "attributes": {"long_name": "Red Line", "type": 1}}]})

    async with client_with(handler) as c:
        results = await asyncio.gather(c.routes(), c.routes(), c.routes())
        await c.routes()
    assert calls == 1
    assert all(r["Red"].display_name == "Red Line" for r in results)


async def test_predictions_are_not_cached():
    calls = 0

    def handler(request):
        nonlocal calls
        calls += 1
        return httpx.Response(200, json={"data": []})

    async with client_with(handler) as c:
        await c.predictions(["place-pktrm"])
        await c.predictions(["place-pktrm"])
    assert calls == 2


async def test_parses_predictions_with_includes():
    doc = {
        "data": [
            {
                "id": "p1",
                "type": "prediction",
                "attributes": {
                    "departure_time": "2026-10-04T15:24:38-04:00",
                    "arrival_time": "2026-10-04T15:23:12-04:00",
                    "direction_id": 1,
                    "status": None,
                    "stop_sequence": 70,
                    "trip_headsign": None,
                    "schedule_relationship": None,
                },
                "relationships": {
                    "route": {"data": {"id": "Red", "type": "route"}},
                    "stop": {"data": {"id": "70075", "type": "stop"}},
                    "trip": {"data": {"id": "T1", "type": "trip"}},
                },
            }
        ],
        "included": [
            {"type": "trip", "id": "T1", "attributes": {"headsign": "Alewife"}},
            {
                "type": "stop",
                "id": "70075",
                "attributes": {"name": "Park Street", "platform_name": "Alewife"},
                "relationships": {"parent_station": {"data": {"id": "place-pktrm", "type": "stop"}}},
            },
        ],
    }
    async with client_with(lambda r: httpx.Response(200, json=doc)) as c:
        [p] = await c.predictions(["place-pktrm"], ["Red"])
    assert p.headsign == "Alewife"
    assert p.station_id == "place-pktrm"
    assert p.stop_sequence == 70
    assert p.time.isoformat() == "2026-10-04T15:24:38-04:00"


async def test_rate_limit_without_short_reset_raises_helpful_error():
    reset = str(int(time.time()) + 50)

    def handler(request):
        return httpx.Response(429, headers={"x-ratelimit-reset": reset})

    async with client_with(handler) as c:
        with pytest.raises(MBTAError, match="MBTA_API_KEY"):
            await c.alerts()


async def test_rate_limit_with_imminent_reset_retries_once():
    calls = 0

    def handler(request):
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(429, headers={"x-ratelimit-reset": str(time.time())})
        return httpx.Response(200, json={"data": []})

    async with client_with(handler) as c:
        assert await c.alerts() == []
    assert calls == 2


async def test_network_error_is_translated():
    def handler(request):
        raise httpx.ConnectError("boom")

    async with client_with(handler) as c:
        with pytest.raises(MBTAError, match="Could not reach"):
            await c.alerts()


async def test_missing_stop_returns_none():
    async with client_with(lambda r: httpx.Response(404, json={"errors": []})) as c:
        assert await c.stop("nope") is None


async def test_ttl_cache_expires():
    now = [0.0]
    cache = TTLCache(clock=lambda: now[0])
    values = iter([1, 2])

    async def factory():
        return next(values)

    assert await cache.get_or_set("k", 10, factory) == 1
    now[0] = 9.9
    assert await cache.get_or_set("k", 10, factory) == 1
    now[0] = 10.0
    assert await cache.get_or_set("k", 10, factory) == 2


async def test_ttl_cache_does_not_cache_failures():
    cache = TTLCache()
    attempts = 0

    async def flaky():
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("transient")
        return "ok"

    with pytest.raises(RuntimeError):
        await cache.get_or_set("k", 10, flaky)
    assert await cache.get_or_set("k", 10, flaky) == "ok"
