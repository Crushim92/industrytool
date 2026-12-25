"""ESI HTTP client implementing CCP's documented best practices.

Rules implemented (see ESI.md for sources):
- User-Agent identifying the app and a contact.
- Never request before ``Expires``; revalidate with ``If-None-Match`` afterwards.
- Honour 429 ``Retry-After``; back off on 5xx.
- Track non-2xx/3xx responses and trip a circuit breaker well below CCP's
  100-errors-per-minute limit, and also honour CCP's own error-limit headers and 420.
- Slow down when ``X-Ratelimit-Remaining`` is low.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from typing import Any, Protocol

import httpx

from industrytool import __version__
from industrytool.config import EsiConfig
from industrytool.esi.cache import CacheEntry, HttpCache

log = logging.getLogger(__name__)

_ERROR_WINDOW_SECONDS = 60.0
# Added to an Expires time before refetching, so clock skew never makes us early.
_EXPIRY_MARGIN_SECONDS = 1.0
# Headers that describe a body; a 304 has none, so these keep their stored values.
_BODY_HEADERS = frozenset({"content-length", "content-type", "content-encoding"})


class EsiError(Exception):
    """A non-retryable or exhausted-retry ESI failure."""

    def __init__(self, status_code: int, url: str, message: str = "") -> None:
        super().__init__(f"ESI {status_code} for {url} {message}".strip())
        self.status_code = status_code
        self.url = url


class CircuitOpenError(Exception):
    """Too many recent errors: all calls are refused to protect the shared error limit."""


@dataclass(frozen=True)
class EsiResponse:
    data: Any
    headers: Mapping[str, str]
    from_cache: bool  # True if no network request was made at all
    expires_at: float  # unix seconds; do not request this resource again before then


class Login(Protocol):
    """A logged-in character: the ID, and a valid access token on demand."""

    @property
    def character_id(self) -> int: ...

    def access_token(self) -> str: ...


def _cache_key(path: str, params: Mapping[str, Any] | None) -> str:
    query = "&".join(f"{k}={params[k]}" for k in sorted(params)) if params else ""
    return f"{path}?{query}"


def _parse_http_date(raw: str | None) -> float | None:
    if not raw:
        return None
    try:
        return parsedate_to_datetime(raw).timestamp()
    except (TypeError, ValueError, IndexError):
        return None


def _parse_expires(headers: Mapping[str, str], now: float) -> float:
    """Return the unix time at which the cached copy expires (``now`` if unknown)."""
    parsed = _parse_http_date(headers.get("expires"))
    return now if parsed is None else parsed


def _parse_int(raw: str | None) -> int | None:
    if raw is None:
        return None
    try:
        return int(raw.strip())
    except ValueError:
        return None


def _parse_retry_after(raw: str | None, now: float, default: float) -> float:
    """``Retry-After`` is either delay-seconds or an HTTP date (RFC 9110 10.2.3)."""
    if raw is None:
        return default
    try:
        return max(0.0, float(raw.strip()))
    except ValueError:
        pass
    when = _parse_http_date(raw)
    return default if when is None else max(0.0, when - now)


class EsiClient:
    def __init__(
        self,
        config: EsiConfig,
        cache: HttpCache,
        *,
        transport: httpx.BaseTransport | None = None,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._cfg = config
        self._cache = cache
        self._clock = clock
        self._sleep = sleep
        self._errors: deque[float] = deque()
        self._blocked_until = 0.0
        self._lock = threading.Lock()  # guards the error bookkeeping across threads
        self._http = httpx.Client(
            base_url=config.base_url,
            timeout=config.timeout_seconds,
            transport=transport,
            headers={
                "User-Agent": f"{config.app_name}/{__version__} ({config.contact})",
                "X-Compatibility-Date": config.compatibility_date,
                "Accept": "application/json",
            },
        )

    # -- public API ---------------------------------------------------------

    def get(
        self,
        path: str,
        params: Mapping[str, Any] | None = None,
        *,
        login: Login | None = None,
    ) -> EsiResponse:
        """GET a resource, from the cache while it is fresh.

        With ``login``, the request carries that character's access token and is
        cached apart from everyone else's.
        """
        key = _cache_key(path, params)
        if login is not None:
            key = f"character:{login.character_id} {key}"
        entry = self._cache.get(key)
        if entry is not None and self._clock() < entry.expires_at:
            return EsiResponse(
                json.loads(entry.body), json.loads(entry.headers_json), True, entry.expires_at
            )

        request_headers = {"If-None-Match": entry.etag} if entry and entry.etag else {}
        if login is not None:
            request_headers["Authorization"] = f"Bearer {login.access_token()}"
        response = self._send_with_retries(path, params, request_headers)
        now = self._clock()

        if response.status_code == 304:
            if entry is None:
                raise EsiError(304, f"{self._cfg.base_url}{path}", "304 with no cached copy")
            # A 304 carries the current headers (Last-Modified, Expires, X-Pages...);
            # they replace the stored ones (RFC 9111 4.3.4). Keeping the old
            # Last-Modified would make an unchanged page look like an older
            # snapshot than its neighbours forever.
            headers = json.loads(entry.headers_json)
            headers.update(
                (k.lower(), v)
                for k, v in response.headers.items()
                if k.lower() not in _BODY_HEADERS
            )
            expires_at = _parse_expires(headers, now)
            refreshed = CacheEntry(
                etag=headers.get("etag", entry.etag),
                last_modified=headers.get("last-modified", entry.last_modified),
                expires_at=expires_at,
                headers_json=json.dumps(headers),
                body=entry.body,
            )
            self._cache.put(key, refreshed)
            return EsiResponse(json.loads(entry.body), headers, False, expires_at)

        headers = {k.lower(): v for k, v in response.headers.items()}
        expires_at = _parse_expires(headers, now)
        self._cache.put(
            key,
            CacheEntry(
                etag=headers.get("etag"),
                last_modified=headers.get("last-modified"),
                expires_at=expires_at,
                headers_json=json.dumps(headers),
                body=response.content,
            ),
        )
        return EsiResponse(response.json(), headers, False, expires_at)

    def cached_modified(
        self,
        path: str,
        params: Mapping[str, Any] | None = None,
        *,
        login: Login | None = None,
    ) -> float | None:
        """When EVE made the stored copy of a resource (its ``Last-Modified``), or None."""
        key = _cache_key(path, params)
        if login is not None:
            key = f"character:{login.character_id} {key}"
        entry = self._cache.get(key)
        return _parse_http_date(entry.last_modified) if entry is not None else None

    def get_all_pages(
        self,
        path: str,
        params: Mapping[str, Any] | None = None,
        *,
        max_attempts: int = 3,
        login: Login | None = None,
    ) -> list[Any]:
        """Fetch every page of an ``X-Pages`` paginated list endpoint.

        ESI says ``Last-Modified`` should be identical across pages of one
        resource. If it differs, some pages came from an older snapshot. Those
        pages are cached until their own ``Expires``, so asking again at once
        would return the same stale copy (and asking ESI early is not allowed).
        We wait until the stale pages expire, then refetch only them.

        Pages are fetched ``parallel_pages`` at a time: fetched one by one, a
        large region takes longer than the 5-minute snapshot, so the pages would
        never all match.
        """
        base = dict(params or {})
        pages: dict[int, EsiResponse] = {}
        for _ in range(max_attempts):
            first = pages.get(1) or self.get(path, {**base, "page": 1}, login=login)
            pages[1] = first
            total = max(1, _parse_int(first.headers.get("x-pages")) or 1)
            for page in list(pages):
                if page > total:
                    del pages[page]
            missing = [p for p in range(2, total + 1) if p not in pages]
            workers = min(self._cfg.parallel_pages, len(missing))
            if workers > 1:
                with ThreadPoolExecutor(workers, thread_name_prefix="esi-page") as pool:
                    fetched = pool.map(
                        lambda p: self.get(path, {**base, "page": p}, login=login), missing
                    )
                    pages.update(zip(missing, fetched, strict=True))
            else:
                for page in missing:
                    pages[page] = self.get(path, {**base, "page": page}, login=login)

            stamps = {page: resp.headers.get("last-modified") for page, resp in pages.items()}
            if len(set(stamps.values())) == 1:
                items: list[Any] = []
                for page in range(1, total + 1):
                    items.extend(pages[page].data)
                return items

            newest = max(stamps.values(), key=lambda s: _parse_http_date(s) or 0.0)
            stale = [page for page, stamp in stamps.items() if stamp != newest]
            log.info("%s: pages %s are from an older snapshot; refetching", path, stale)
            wait = max(pages[p].expires_at for p in stale) + _EXPIRY_MARGIN_SECONDS
            delay = wait - self._clock()
            if delay > 0:
                self._sleep(delay)
            for page in stale:
                del pages[page]
        raise EsiError(0, path, "Last-Modified differed between pages on every attempt")

    def close(self) -> None:
        self._http.close()

    # -- internals ----------------------------------------------------------

    def _record_error(self) -> None:
        with self._lock:
            self._errors.append(self._clock())

    def _check_circuit(self) -> None:
        with self._lock:
            self._check_circuit_locked()

    def _check_circuit_locked(self) -> None:
        now = self._clock()
        if now < self._blocked_until:
            raise CircuitOpenError(
                f"ESI error limit reached; refusing calls for {self._blocked_until - now:.0f}s"
            )
        cutoff = now - _ERROR_WINDOW_SECONDS
        while self._errors and self._errors[0] < cutoff:
            self._errors.popleft()
        if len(self._errors) >= self._cfg.error_budget_per_minute:
            raise CircuitOpenError(
                f"{len(self._errors)} ESI errors in the last minute; refusing further calls"
            )

    def _track_error_limit(self, response: httpx.Response) -> None:
        """Honour CCP's own per-IP error-limit headers, which count other processes too."""
        reset = _parse_int(response.headers.get("x-esi-error-limit-reset"))
        reset_seconds = float(reset) if reset is not None else _ERROR_WINDOW_SECONDS
        if response.status_code == 420:
            with self._lock:
                self._blocked_until = self._clock() + reset_seconds
            return
        remain = _parse_int(response.headers.get("x-esi-error-limit-remain"))
        if remain is not None and remain <= self._cfg.error_limit_remain_floor:
            log.warning("ESI error limit low (%s left); pausing %ss", remain, reset_seconds)
            with self._lock:
                self._blocked_until = self._clock() + reset_seconds

    def _send_with_retries(
        self, path: str, params: Mapping[str, Any] | None, extra_headers: Mapping[str, str]
    ) -> httpx.Response:
        url = f"{self._cfg.base_url}{path}"
        for attempt in range(self._cfg.max_retries + 1):
            self._check_circuit()
            try:
                response = self._http.get(path, params=params, headers=extra_headers)
            except httpx.TransportError as exc:
                self._record_error()
                if attempt == self._cfg.max_retries:
                    raise EsiError(0, url, f"transport error: {exc}") from exc
                self._sleep(2.0**attempt)
                continue

            status = response.status_code
            self._track_error_limit(response)
            self._maybe_throttle(response)

            if status in (200, 304):
                return response
            self._record_error()
            if status == 420:
                raise CircuitOpenError(f"ESI returned 420 (error limited) for {url}")
            if status == 429 and attempt < self._cfg.max_retries:
                self._sleep(
                    _parse_retry_after(response.headers.get("retry-after"), self._clock(), 1.0)
                )
                continue
            if status >= 500 and attempt < self._cfg.max_retries:
                self._sleep(2.0**attempt)
                continue
            raise EsiError(status, url, response.text[:200])
        raise EsiError(0, url, "retries exhausted")  # pragma: no cover

    def _maybe_throttle(self, response: httpx.Response) -> None:
        remaining = _parse_int(response.headers.get("x-ratelimit-remaining"))
        if remaining is not None and remaining <= self._cfg.low_tokens_threshold:
            self._sleep(self._cfg.low_tokens_pause_seconds)
