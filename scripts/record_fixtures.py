"""Re-record tests/fixtures/cassette.json from the live MBTA API and refresh snapshots.

    uv run python scripts/record_fixtures.py

Set MBTA_API_KEY first; a full recording makes ~60 requests, well over the keyless
limit of 20/minute (the client will wait out short rate-limit windows, but slowly).
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from mbta_mcp.client import MBTAClient  # noqa: E402
from mbta_mcp.formatting import now_boston  # noqa: E402
from mbta_mcp.transit import TransitService  # noqa: E402
from tests.cassette import Cassette, RecordingTransport  # noqa: E402
from tests.scenarios import SCENARIOS  # noqa: E402

SNAPSHOTS = ROOT / "tests" / "snapshots"


async def main() -> None:
    # Freeze "now" at the start so scheduled-time queries replay identically.
    now = now_boston().replace(microsecond=0)
    transport = RecordingTransport()
    SNAPSHOTS.mkdir(parents=True, exist_ok=True)
    async with MBTAClient(transport=transport, max_rate_limit_wait=65) as client:
        service = TransitService(client, clock=lambda: now)
        for name, (method, kwargs) in SCENARIOS.items():
            output = await getattr(service, method)(**kwargs)
            (SNAPSHOTS / f"{name}.txt").write_text(output + "\n")
            print(f"--- {name}\n{output}\n")
    Cassette(now, transport.responses).save()
    print(f"Recorded {len(transport.responses)} responses at {now.isoformat()}")


if __name__ == "__main__":
    asyncio.run(main())
