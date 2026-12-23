# ESI rules this project follows

Every change that touches ESI must be checked against this page. Rules are taken from CCP's
documentation; the code that implements each is in `src/industrytool/esi/`.

Sources:
- Best practices: https://developers.eveonline.com/docs/services/esi/best-practices/
- Rate limiting: https://developers.eveonline.com/docs/services/esi/rate-limiting/
- Cursor pagination: https://developers.eveonline.com/docs/services/esi/pagination/cursor-based/

| Rule | Implementation |
|---|---|
| Identify the app in `User-Agent` (`AppName/1.2.3 (contact)`). Email strongly preferred. | `EsiClient.__init__`; contact comes from required config |
| Do not request before `Expires`; doing so can be treated as circumventing the cache and get you banned. | `EsiClient.get` serves from the SQLite cache until `expires_at` |
| Revalidate with `If-None-Match`; `304` is cheaper (1 token vs 2). | `EsiClient.get` |
| `Last-Modified` should match across all pages of one resource. | `EsiClient.get_all_pages`: waits until the stale pages' `Expires`, then refetches only those |
| Token costs: 2XX = 2, 3XX = 1, 4XX = 5, 5XX = 0. Do not operate at the limit. | Throttle when `X-Ratelimit-Remaining` <= `low_tokens_threshold` |
| On `429`, wait `Retry-After` (seconds or HTTP date). | `_send_with_retries`, `_parse_retry_after` |
| Legacy error limit: 100 non-2xx/3xx per minute, then `420` on all routes. | Circuit breaker at `error_budget_per_minute` (default 50, max 90); pause until `X-ESI-Error-Limit-Reset` when `X-ESI-Error-Limit-Remain` <= `error_limit_remain_floor` or on `420` |
| `/markets/{region_id}/history/` is limited to 100 requests/minute/IP (no token-bucket group in the spec, checked 2026-12-22). | `market.history.RateLimiter`, `history.requests_per_minute` in config (default 80) |
| Run periodic jobs N minutes after the last one finished, not on `*/5` cron. | Applies to any future scheduler |

## Not confirmed from the docs (verify before relying on)

- `X-Compatibility-Date` appears only in a code sample (`2025-09-30`). We send it, configurable.
  Check the live OpenAPI spec for whether it is required and which date to pin.
- Which endpoints use cursor pagination vs `X-Pages`. `get_all_pages` implements `X-Pages` only.
  Check the endpoint spec when adding each market endpoint.
- The rate-limit docs state no token cost for a `429` response.
