"""Engine calls are bounded, and the overflow is refused instead of queued.

Every sync `def` route runs in anyio's threadpool, whose default is 40
workers. The engine is CPU-bound Python, so the GIL serialises it and those
40 workers buy no parallelism at all -- measured with unique payloads that
defeat the response cache, latency is simply linear in concurrency:

    callers     1       4       10      25
    median   0.27s   1.07s   3.52s   9.36s

Admitting everyone therefore converts a queue into a wall: on Render's
0.1 CPU, thirty callers do not get three fast answers and twenty-seven
waits, they get thirty timeouts. Bounding in-flight work and refusing the
overflow turns the same 25-caller load into 15 served at a 0.02s median
and 10 told to retry, with the slowest served request down from 9.48s to
2.23s.

These tests drive the real middleware over a stub app. They use
`asyncio.run` rather than an async-test plugin because the project has no
such plugin and launch week is a poor time to add a test dependency.
"""

from __future__ import annotations

import asyncio

import httpx
import pytest
from starlette.applications import Starlette
from starlette.responses import PlainTextResponse
from starlette.routing import Route

from whichcloud import api as api_mod


def _build(inflight: int, queued: int, hold: float = 0.25):
    """A stub app behind the real gate, with a route slow enough to saturate it."""
    api_mod._MAX_INFLIGHT = inflight
    api_mod._MAX_QUEUED = queued

    async def slow(_request):
        await asyncio.sleep(hold)
        return PlainTextResponse("ok")

    async def quick(_request):
        return PlainTextResponse("ok")

    app = Starlette(
        routes=[
            Route("/recommend", slow, methods=["POST"]),
            Route("/architecture/saved", quick, methods=["GET"]),
            Route("/health", quick, methods=["GET"]),
            Route("/api/connections/setup", quick, methods=["POST"]),
        ]
    )
    app.add_middleware(api_mod.ConcurrencyLimitMiddleware)
    return app


@pytest.fixture(autouse=True)
def _restore():
    before = (api_mod._MAX_INFLIGHT, api_mod._MAX_QUEUED)
    yield
    api_mod._MAX_INFLIGHT, api_mod._MAX_QUEUED = before


def _fire(app, n, method="POST", path="/recommend"):
    """Send n requests at once; return the status codes."""

    async def go():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://t", timeout=30
        ) as c:
            calls = [c.request(method, path) for _ in range(n)]
            return [r.status_code for r in await asyncio.gather(*calls)]

    return asyncio.run(go())


def test_overflow_beyond_the_queue_is_refused_not_admitted():
    """2 in flight + 2 queued = 4 served; the rest get 503, not a long wait."""
    codes = _fire(_build(inflight=2, queued=2), 10)
    assert codes.count(200) == 4, codes
    assert codes.count(503) == 6, codes


def test_a_shed_request_says_how_long_to_wait():
    async def go():
        app = _build(inflight=1, queued=0)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://t", timeout=30
        ) as c:
            results = await asyncio.gather(
                *[c.post("/recommend") for _ in range(4)]
            )
        return results

    shed = [r for r in asyncio.run(go()) if r.status_code == 503]
    assert shed, "nothing was shed"
    assert shed[0].headers["Retry-After"] == "5"
    body = shed[0].json()
    assert body["ok"] is False
    assert "capacity" in body["message"]


def test_everything_within_the_bound_is_served():
    codes = _fire(_build(inflight=4, queued=8), 12)
    assert codes == [200] * 12


def test_slots_are_released_so_later_callers_are_not_locked_out():
    """A permanently-leaked slot would turn a busy minute into a dead service."""
    app = _build(inflight=2, queued=2, hold=0.05)
    first = _fire(app, 10)
    assert first.count(503) == 6
    second = _fire(app, 4)
    assert second == [200] * 4, f"slots leaked: {second}"


def test_health_is_never_gated():
    """Render polls /health; answering 503 under load would get us killed."""
    app = _build(inflight=1, queued=0)

    async def go():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://t", timeout=30
        ) as c:
            busy = [c.post("/recommend") for _ in range(6)]
            health = [c.get("/health") for _ in range(6)]
            return await asyncio.gather(*busy, *health)

    out = asyncio.run(go())
    health_codes = [r.status_code for r in out[6:]]
    assert health_codes == [200] * 6, health_codes


def test_cheap_reads_are_not_gated():
    app = _build(inflight=1, queued=0)
    assert _fire(app, 6, method="GET", path="/architecture/saved") == [200] * 6


def test_a_post_outside_the_expensive_set_is_not_gated():
    """The gate is for engine work; a credential check is bounded elsewhere."""
    app = _build(inflight=1, queued=0)
    codes = _fire(app, 6, path="/api/connections/setup")
    assert codes == [200] * 6, codes


def test_the_expensive_set_covers_every_engine_route():
    """A new engine route added outside this tuple silently loses its bound."""
    for path in ("/recommend", "/compare", "/describe", "/plan", "/advise", "/audit"):
        assert path.startswith(api_mod._EXPENSIVE_POST_PREFIXES), path
    assert not "/health".startswith(api_mod._EXPENSIVE_POST_PREFIXES)
