"""ESI client behaviour, verified against ESI's documented best practices."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from email.utils import format_datetime
from typing import Any

import httpx
import pytest

from industrytool.config import EsiConfig
from industrytool.esi import CircuitOpenError, EsiClient, EsiError, HttpCache

NOW = 1_800_000_000.0


class FakeClock:
    def __init__(self) -> None:
        self.now = NOW
        self.sleeps: list[float] = []

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def http_date(unix: float) -> str:
    return format_datetime(datetime.fromtimestamp(unix, tz=UTC), usegmt=True)


def make_client(
    handler: Callable[[httpx.Request], httpx.Response], **cfg: Any
) -> tuple[EsiClient, FakeClock]:
    clock = FakeClock()
    config = EsiConfig(contact="test@example.com", **cfg)
    cache = HttpCache(":memory:")
    client = EsiClient(
        config,
        cache,
        transport=httpx.MockTransport(handler),
        clock=clock.time,
        sleep=clock.sleep,
    )
    _open_resources.extend([client, cache])
    return client, clock


_open_resources: list[EsiClient | HttpCache] = []


@pytest.fixture(autouse=True)
def _close_resources() -> Iterator[None]:
    yield
    while _open_resources:
        _open_resources.pop().close()


def ok(
    body: object,
    *,
    expires_in: float = 300,
    etag: str = '"v1"',
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    return httpx.Response(
        200,
        json=body,
        headers={"ETag": etag, "Expires": http_date(NOW + expires_in), **(headers or {})},
    )


def test_sends_identifying_headers() -> None:
    seen: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return ok([])

    client, _ = make_client(handler)
    client.get("/markets/prices/")
    ua = seen[0].headers["user-agent"]
    assert ua.startswith("industrytool/") and "(test@example.com)" in ua
    assert seen[0].headers["x-compatibility-date"] == "2025-09-30"


def test_does_not_request_before_expires() -> None:
    calls = 0

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return ok({"n": calls})

    client, clock = make_client(handler)
    first = client.get("/x/")
    clock.now += 299
    second = client.get("/x/")
    assert calls == 1
    assert second.from_cache and second.data == first.data


def test_revalidates_with_etag_after_expiry_and_handles_304() -> None:
    requests: list[httpx.Request] = []

    def handler(req: httpx.Request) -> httpx.Response:
        requests.append(req)
        if req.headers.get("if-none-match") == '"v1"':
            return httpx.Response(304, headers={"Expires": http_date(clock.now + 300)})
        return ok({"n": 1})

    client, clock = make_client(handler)
    client.get("/x/")
    clock.now += 301
    again = client.get("/x/")
    assert len(requests) == 2
    assert requests[1].headers["if-none-match"] == '"v1"'
    assert again.data == {"n": 1}
    assert not again.from_cache  # a network round-trip happened
    # the 304 extended the expiry, so an immediate third call is free
    client.get("/x/")
    assert len(requests) == 2


def test_cache_key_distinguishes_params() -> None:
    calls = 0

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return ok({"q": str(req.url.params)})

    client, _ = make_client(handler)
    client.get("/x/", {"a": 1})
    client.get("/x/", {"a": 2})
    assert calls == 2


def test_429_waits_retry_after_then_succeeds() -> None:
    responses = [httpx.Response(429, headers={"Retry-After": "7"}), ok([1])]

    client, clock = make_client(lambda req: responses.pop(0))
    assert client.get("/x/").data == [1]
    assert 7.0 in clock.sleeps


def test_5xx_backs_off_then_succeeds() -> None:
    responses = [httpx.Response(503), httpx.Response(503), ok([1])]

    client, clock = make_client(lambda req: responses.pop(0))
    assert client.get("/x/").data == [1]
    assert clock.sleeps == [1.0, 2.0]


def test_4xx_is_not_retried() -> None:
    calls = 0

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(404, json={"error": "not found"})

    client, _ = make_client(handler)
    with pytest.raises(EsiError) as info:
        client.get("/x/")
    assert info.value.status_code == 404
    assert calls == 1


def test_gives_up_after_max_retries() -> None:
    client, _ = make_client(lambda req: httpx.Response(500), max_retries=2)
    with pytest.raises(EsiError) as info:
        client.get("/x/")
    assert info.value.status_code == 500


def test_circuit_breaker_opens_and_stops_network_calls() -> None:
    calls = 0

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(404)

    client, _ = make_client(handler, error_budget_per_minute=3)
    for _ in range(3):
        with pytest.raises(EsiError):
            client.get("/x/")
    with pytest.raises(CircuitOpenError):
        client.get("/x/")
    assert calls == 3


def test_circuit_breaker_recovers_after_window() -> None:
    client, clock = make_client(lambda req: httpx.Response(404), error_budget_per_minute=1)
    with pytest.raises(EsiError):
        client.get("/x/")
    with pytest.raises(CircuitOpenError):
        client.get("/x/")
    clock.now += 61
    with pytest.raises(EsiError):  # network is attempted again, not CircuitOpenError
        client.get("/x/")


def test_slows_down_when_rate_limit_tokens_are_low() -> None:
    client, clock = make_client(
        lambda req: ok([], headers={"X-Ratelimit-Remaining": "4"}),
        low_tokens_threshold=10,
        low_tokens_pause_seconds=5,
    )
    client.get("/x/")
    assert clock.sleeps == [5]


def test_get_all_pages_combines_pages() -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        page = int(req.url.params["page"])
        return ok([page * 10, page * 10 + 1], headers={"X-Pages": "3", "Last-Modified": "same"})

    client, _ = make_client(handler)
    assert client.get_all_pages("/orders/", {"region": 1}) == [10, 11, 20, 21, 30, 31]


def test_get_all_pages_restarts_if_last_modified_changes() -> None:
    state = {"generation": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        page = int(req.url.params["page"])
        # first attempt: page 2 comes from a newer snapshot than page 1
        stamp = "t1" if page == 1 or state["generation"] > 0 else "t2"
        if page == 2:
            state["generation"] += 1
        return ok(
            [page],
            etag=f'"{page}-{state["generation"]}"',
            expires_in=0,
            headers={"X-Pages": "2", "Last-Modified": stamp},
        )

    client, _ = make_client(handler)
    assert client.get_all_pages("/orders/") == [1, 2]


def test_cache_persists_body_exactly() -> None:
    body = {"unicode": "Ωmega", "nested": [1, 2, {"a": None}]}
    client, clock = make_client(lambda req: ok(body, expires_in=10))
    client.get("/x/")
    clock.now += 1
    assert client.get("/x/").data == json.loads(json.dumps(body))


def test_get_all_pages_waits_for_stale_pages_to_expire_then_refetches_them() -> None:
    fetched: list[int] = []

    def handler(req: httpx.Request) -> httpx.Response:
        page = int(req.url.params["page"])
        fetched.append(page)
        # Page 1 is first served from an old snapshot that expires in 30s.
        if page == 1 and fetched.count(1) == 1:
            return ok(
                [1],
                etag='"old"',
                expires_in=30,
                headers={"X-Pages": "2", "Last-Modified": http_date(NOW - 300)},
            )
        return ok(
            [page],
            etag=f'"new{page}"',
            expires_in=300,
            headers={"X-Pages": "2", "Last-Modified": http_date(NOW)},
        )

    client, clock = make_client(handler)
    assert client.get_all_pages("/orders/") == [1, 2]
    assert fetched == [1, 2, 1]  # only the stale page was fetched again
    assert clock.sleeps and clock.now >= NOW + 30  # never asked before Expires


def test_get_all_pages_handles_page_count_change() -> None:
    calls = {"n": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        page = int(req.url.params["page"])
        calls["n"] += 1
        if calls["n"] == 1:  # old snapshot of page 1 said 3 pages
            return ok(
                [1],
                etag='"o"',
                expires_in=10,
                headers={"X-Pages": "3", "Last-Modified": http_date(NOW - 60)},
            )
        return ok(
            [page],
            etag=f'"n{page}{calls["n"]}"',
            headers={"X-Pages": "2", "Last-Modified": http_date(NOW)},
        )

    client, _ = make_client(handler)
    assert client.get_all_pages("/orders/") == [1, 2]


def test_420_opens_circuit_until_reset() -> None:
    calls = 0

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(420, headers={"X-ESI-Error-Limit-Reset": "40"})

    client, clock = make_client(handler)
    with pytest.raises(CircuitOpenError):
        client.get("/x/")
    with pytest.raises(CircuitOpenError):
        client.get("/y/")
    assert calls == 1
    clock.now += 41
    with pytest.raises(CircuitOpenError):  # tries the network again, gets 420 again
        client.get("/y/")
    assert calls == 2


def test_low_error_limit_remain_pauses_calls() -> None:
    client, clock = make_client(
        lambda req: ok(
            [], headers={"X-ESI-Error-Limit-Remain": "5", "X-ESI-Error-Limit-Reset": "30"}
        ),
        error_limit_remain_floor=10,
    )
    assert client.get("/x/").data == []  # this response itself is still used
    with pytest.raises(CircuitOpenError):
        client.get("/y/")
    clock.now += 31
    client.get("/y/")


def test_retry_after_as_http_date() -> None:
    responses = [
        httpx.Response(429, headers={"Retry-After": http_date(NOW + 12)}),
        ok([1]),
    ]
    client, clock = make_client(lambda req: responses.pop(0))
    assert client.get("/x/").data == [1]
    assert clock.sleeps == [12.0]


def test_garbage_rate_limit_header_is_ignored() -> None:
    client, clock = make_client(lambda req: ok([], headers={"X-Ratelimit-Remaining": "lots"}))
    client.get("/x/")
    assert clock.sleeps == []


def test_304_without_cached_copy_is_a_clear_error() -> None:
    client, _ = make_client(lambda req: httpx.Response(304))
    with pytest.raises(EsiError) as info:
        client.get("/x/")
    assert info.value.status_code == 304


def test_get_all_pages_fetches_in_parallel_and_keeps_order() -> None:
    import threading
    import time as real_time

    active = {"now": 0, "most": 0}
    lock = threading.Lock()

    def handler(req: httpx.Request) -> httpx.Response:
        page = int(req.url.params["page"])
        with lock:
            active["now"] += 1
            active["most"] = max(active["most"], active["now"])
        real_time.sleep(0.01)
        with lock:
            active["now"] -= 1
        return ok([page], headers={"X-Pages": "40", "Last-Modified": "same"})

    client, _ = make_client(handler, parallel_pages=6)
    assert client.get_all_pages("/orders/") == list(range(1, 41))
    assert 1 < active["most"] <= 6


def test_304_updates_stored_headers() -> None:
    calls = {"n": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        stamp = http_date(NOW + 300 * (calls["n"] - 1))
        if req.headers.get("if-none-match") == '"same"':
            return httpx.Response(
                304,
                headers={"ETag": '"same"', "Expires": http_date(NOW + 600), "Last-Modified": stamp},
            )
        return ok([1], etag='"same"', expires_in=0, headers={"Last-Modified": stamp})

    client, clock = make_client(handler)
    client.get("/x/")
    clock.now += 1
    second = client.get("/x/")
    assert second.data == [1]
    assert second.headers["last-modified"] == http_date(NOW + 300)  # not the stored one
    assert second.expires_at == NOW + 600


def test_get_all_pages_with_unchanged_pages_answered_304() -> None:
    """An unchanged page answered 304 must count as part of the new snapshot."""
    snapshot = {"stamp": http_date(NOW - 300), "version": 1}

    def handler(req: httpx.Request) -> httpx.Response:
        page = int(req.url.params["page"])
        # page 1's orders change with each snapshot; page 2's never do
        etag = f'"p{page}v{snapshot["version"] if page == 1 else 0}"'
        headers = {"X-Pages": "2", "Last-Modified": str(snapshot["stamp"])}
        if req.headers.get("if-none-match") == etag:
            return httpx.Response(304, headers={**headers, "Expires": http_date(NOW + 300)})
        return ok([page], etag=etag, expires_in=0, headers=headers)

    client, clock = make_client(handler)
    assert client.get_all_pages("/orders/") == [1, 2]
    snapshot.update(stamp=http_date(NOW), version=2)
    clock.now += 1
    assert client.get_all_pages("/orders/") == [1, 2]
