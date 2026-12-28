"""Record/replay of MBTA API traffic at the httpx transport layer.

Recording through the real ``MBTAClient`` guarantees the cassette contains exactly the
requests the code makes, and replaying fails loudly on any request it doesn't have.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode

import httpx

CASSETTE = Path(__file__).parent / "fixtures" / "cassette.json"


def request_key(request: httpx.URL | httpx.Request) -> str:
    url = request.url if isinstance(request, httpx.Request) else request
    query = urlencode(sorted(parse_qsl(url.query.decode())))
    return f"{url.path}?{query}"


def _strip(doc: Any) -> Any:
    """Drop JSON:API 'links' noise so the cassette stays small and diffable."""
    if isinstance(doc, dict):
        return {k: _strip(v) for k, v in doc.items() if k != "links"}
    if isinstance(doc, list):
        return [_strip(v) for v in doc]
    return doc


class RecordingTransport(httpx.AsyncBaseTransport):
    def __init__(self) -> None:
        self._inner = httpx.AsyncHTTPTransport()
        self.responses: dict[str, dict[str, Any]] = {}

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        response = await self._inner.handle_async_request(request)
        body = await response.aread()
        if response.status_code == 200:
            self.responses[request_key(request)] = {"status": 200, "body": _strip(json.loads(body))}
        elif response.status_code == 404:
            self.responses[request_key(request)] = {"status": 404, "body": json.loads(body)}
        # ``body`` is already decoded; drop encoding headers so httpx doesn't decode it twice.
        headers = [
            (k, v) for k, v in response.headers.items() if k.lower() not in ("content-encoding", "content-length")
        ]
        return httpx.Response(response.status_code, headers=headers, content=body, request=request)

    async def aclose(self) -> None:
        await self._inner.aclose()


class Cassette:
    def __init__(self, recorded_at: datetime, responses: dict[str, dict[str, Any]]) -> None:
        self.recorded_at = recorded_at
        self.responses = responses
        self.requests: list[str] = []

    @classmethod
    def load(cls, path: Path = CASSETTE) -> Cassette:
        data = json.loads(path.read_text())
        return cls(datetime.fromisoformat(data["recorded_at"]), data["responses"])

    def save(self, path: Path = CASSETTE) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        # One response per line: compact, but a re-record still diffs per request.
        entries = [f"  {json.dumps(k)}: {json.dumps(v)}" for k, v in sorted(self.responses.items())]
        recorded = json.dumps(self.recorded_at.isoformat())
        path.write_text(f'{{"recorded_at": {recorded}, "responses": {{\n' + ",\n".join(entries) + "\n}}\n")

    def transport(self) -> httpx.MockTransport:
        def handler(request: httpx.Request) -> httpx.Response:
            key = request_key(request)
            self.requests.append(key)
            if key not in self.responses:
                raise AssertionError(f"Request not in cassette (re-record?): {key}")
            entry = self.responses[key]
            return httpx.Response(entry["status"], json=entry["body"])

        return httpx.MockTransport(handler)
