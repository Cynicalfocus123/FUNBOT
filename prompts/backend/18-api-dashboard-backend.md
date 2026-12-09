# TASK 18 — API dashboard backend (usage stats, docs, connection test)

Requires: tasks 01–13 (API keys and the reseller API from task 10 ALREADY EXIST). Build ON TOP of them.

DO NOT: create a second `api_keys` table, recreate or replace `app/apikeys/routes.py`, store the raw key or any `secret_key` in the database (only `key_hash`, as today), or change how `POST /api/v2` works for existing callers.

1. **Track which key placed an order.** Migration (next version number) ADDs `orders.api_key_id INTEGER NULL REFERENCES api_keys(id)` and an index on it. When `POST /api/v2` `add` places an order, store the key's id. Orders placed from the website keep `api_key_id` NULL.
2. **New router** `app/apikeys/dashboard.py` with prefix `/api-section` (logged-in user, own keys only — another user's key → 404). Pydantic request/response schemas go in `app/apikeys/models.py`. Mount it in `create_app()` next to the existing apikeys router.
3. `POST /api-section/keys/generate` (body `name`) → reuse the SAME function as `POST /me/api-keys` (max 5 active keys, audit row, full key returned ONCE, only the hash stored).
4. `GET /api-section/keys` → each key: id, name, prefix, status (`active` / `revoked`, derived from `revoked_at`), created_at, last_used_at, `orders_count` and `spend_cents` (sum of `charge_cents - refunded_cents` of orders with that `api_key_id`).
5. `POST /api-section/keys/{key_id}/revoke` → reuse the existing revoke logic (sets `revoked_at`, audit row); returns the updated key list.
6. `GET /api-section/docs` → JSON description of `POST /api/v2`: the endpoint URL, parameters and an example request + response for each action (`services`, `add`, `status`, `balance`, `refill`, `cancel`). Build it from the real actions in `app/apikeys/reseller.py` so it cannot drift — add a test that every action handled by `reseller.py` appears in the docs and vice versa.
7. `POST /api-section/test` (body `key`) → checks that the given key is valid, active and belongs to the logged-in user, then returns `{"ok": true, "balance": "<decimal>", "currency": "USD", "key_prefix": ...}`. Invalid / revoked / someone else's key → `{"ok": false, "error": "..."}` with HTTP 200. Never echo the full key back.
8. **Rate limiting:** `/api-section/*` uses the existing `app/ratelimit.py` limiter (per user, `SMM_RATE_PUBLIC_PER_MIN`); `/api-section/test` counts against that key's API limit too.
9. **Errors:** 401 not logged in, 404 not your key, 422 bad body, 429 rate limit.
10. **Tests** in `tests/test_api_dashboard.py`: generate returns the key once and stores only the hash; per-key orders_count and spend_cents are correct (website orders not counted); a user cannot list or revoke another user's key (404); revoke flips status; docs cover exactly the actions in reseller.py; test endpoint ok / revoked / foreign key; rate limit → 429.
