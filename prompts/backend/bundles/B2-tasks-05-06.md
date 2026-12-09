## HARD RULES (follow on every response)
1. Do NOT delete, remove, rename or overwrite any existing file, function, class, table, column or test without telling me first and getting my OK. Database changes are ADD-only migrations.
2. Work ONLY inside the project folder "smm panel" (E:\mstar companies\smm panel). Do not touch any other folder.
3. Be precise. Do ONLY this task. Do not refactor, rename or restyle anything this task does not list.
4. Do NOT skip anything. Every numbered requirement below is mandatory. If one is impossible, stop and tell me why instead of skipping it.
5. Scope boundary (see README.md): no bot accounts, fake account creation, credential/session harvesting, CAPTCHA/SMS bypass, or proxy rotation to avoid detection. Fulfilment only goes through a provider adapter.
6. LIVE FOLDER: `live/` is the copy that goes to the server and must ALWAYS match the project. Never edit files inside `live/` directly - change the project file, then run `python -m scripts.sync_live`. Run it after your last change, then run the test command (`tests/test_live_sync.py` fails if `live/` is out of date). The task is NOT done until `live/` is synced and all tests pass. Files inside `live/` are allowed to change only through this script.
7. GIT: Do NOT run git commit, git push or any other git command that changes history. Claude reviews your work, then commits and pushes it to GitHub.

## Project context
- Backend: Python 3.10+, FastAPI, aiosqlite (SQLite WAL), pydantic v2, pydantic-settings. Code is in `app/`, tests in `tests/` (unittest).
- Test command: `python -m unittest discover -s tests -t .`
- Follow existing patterns: `Database.transaction()` for every write (BEGIN IMMEDIATE), settings in `app/config.py` (SMM_ env vars, also add them to `.env.example`), routes added to `create_app()` in `app/api.py` (use APIRouter modules), dataclasses/enums in `app/models.py`.
- Money is ALWAYS integer cents (`*_cents` columns). Never store money as float.
- Front-end files (index.html, service.html, auth.html, dashboard.html, app.js, data.js) are NOT part of this task unless the task says so.

## When you finish, reply with exactly these 5 things
1. A table with EVERY numbered requirement of this task → DONE / NOT DONE (+ reason if not done).
2. The list of files you created or changed.
3. The full output of the test command. All old and new tests must pass.
4. Anything you removed or changed in existing code, and why.
5. The output of `python -m scripts.sync_live --check` (it must say "live/ is in sync").

## THIS PROMPT HAS 2 TASKS: 05 06
- Do them IN ORDER. Finish one task completely (code + tests passing) before starting the next.
- Your DONE / NOT DONE table must list EVERY numbered requirement of EVERY task (e.g. "T03-1", "T03-2", ... "T04-1").
- Do not stop after the first task. Do not summarise or merge requirements.

---

# TASK 05 — Service catalog & pricing engine

Requires: tasks 01–04.

1. **Migration v4 — `categories` table:** `id` PK, `platform` TEXT NOT NULL, `name` TEXT NOT NULL, `sort_order` INTEGER NOT NULL DEFAULT 0, `enabled` INTEGER NOT NULL DEFAULT 1, `created_at`. Unique (`platform`, `name`).
2. **Migration v4 — add columns to `services`** (ADD COLUMN only): `public_id` INTEGER UNIQUE (the number customers see, e.g. 1259), `category_id` INTEGER REFERENCES categories(id), `tier` TEXT (real / high / premium), `cost_per_1000_cents` INTEGER NOT NULL DEFAULT 0 (what the provider charges us), `refill_days` INTEGER NOT NULL DEFAULT 0 (0 = no refill), `start_time_text` TEXT (e.g. "0-2 hours"), `avg_time_minutes` INTEGER, `drip_feed_allowed` INTEGER NOT NULL DEFAULT 0, `cancel_allowed` INTEGER NOT NULL DEFAULT 1, `tags` TEXT (comma-separated, e.g. "guaranteed,instant"), `sort_order` INTEGER NOT NULL DEFAULT 0. Backfill `public_id` for existing rows.
3. **Migration v4 — `price_rules` table** for role pricing and bulk discounts: `id` PK, `service_code` TEXT NULL (NULL = all services), `role` TEXT NULL (NULL = all roles), `min_quantity` INTEGER NOT NULL DEFAULT 0, `discount_bps` INTEGER NOT NULL CHECK (discount_bps BETWEEN 0 AND 9000) (basis points: 500 = 5%), `enabled` INTEGER NOT NULL DEFAULT 1, `created_at`.
4. **Pricing engine** `app/pricing.py`: `quote(service, quantity, user_role) -> Quote(unit_price_per_1000_cents, discount_bps, charge_cents, cost_cents, profit_cents)`. Use the single best matching enabled rule (most specific service first, then role, then the highest `min_quantity` that is ≤ quantity). Integer math only. The charge can never go below `cost_cents` — if a discount would make it lower, cap the discount and log a warning.
5. **Use the engine everywhere money is charged:** POST /orders (task 03) must use `quote()` instead of the raw price. Store the cost too: add column `orders.cost_cents` (migration v4) and save it with each order.
6. **Drip-feed:** POST /orders accepts optional `drip_feed: {runs: 2–100, interval_minutes: 5–1440}`; reject with 422 if the service does not allow it, or if `quantity / runs` is below the service minimum. Store in new nullable columns `orders.drip_runs`, `orders.drip_interval_minutes` (migration v4). Charge the full quantity up front.
7. **Catalog endpoint** `GET /services` gains filters `platform`, `category_id`, `search` (name or public_id), `tag`, and returns, per service: public_id, code, name, platform, category name, tier, price per 1000 for the CURRENT user's role (customer price if logged out), min, max, start_time_text, refill_days, drip_feed_allowed, cancel_allowed, tags. Never return `cost_per_1000_cents` to non-admins.
8. **Quote endpoint** `GET /services/{code}/quote?quantity=` → the Quote for the current user (without cost/profit unless admin).
9. **Refill requests:** `POST /me/orders/{public_id}/refill` — allowed only if the order is `completed` or `partial`, the service has `refill_days > 0`, and it is within `refill_days` of `completed_at`. Creates a `refill_requests` row (migration v4: `id`, `order_id`, `user_id`, `status` pending/done/rejected, `created_at`, `decided_at`, `note`). Max one pending refill per order. No charge.
10. **Tests** in `tests/test_pricing.py`: base price; reseller discount; bulk discount by quantity; the most specific rule wins; discount capped at cost; drip-feed validation; refill allowed/denied by days and by status; `cost_per_1000_cents` hidden from customers.

---

# TASK 06 — Provider API sync (upstream SMM panel API)

Requires: tasks 01–05. Fulfilment only through a provider account the panel owner legally holds.

1. **Adapter** `app/providers/smm_v2.py` (`code = "smm_v2"`) for the common SMM panel API: one POST endpoint with form fields `key` + `action`. Implement: `services` (list), `add` (service, link, quantity, optional runs/interval), `status` (single order), `status` with `orders=` (up to 100 ids), `balance`, `refill`, `cancel`. Map provider statuses: Pending / In progress / Processing → awaiting, Completed → completed, Partial → partial (use `remains` to compute the delivered quantity), Canceled → cancelled. Unknown status → keep awaiting and log it.
2. **Multiple providers:** migration v5 adds to `providers`: `api_key_env` TEXT (the NAME of the env var holding the key — never store the key itself in the database), `markup_bps` INTEGER NOT NULL DEFAULT 3000, `balance_cents` INTEGER NULL, `balance_checked_at` TEXT, `last_sync_at` TEXT, `last_error` TEXT. And to `services`: `provider_service_id` TEXT, `fallback_provider_code` TEXT NULL, `fallback_provider_service_id` TEXT NULL. Register all enabled `smm_v2` providers in `AdapterRegistry.from_settings`.
3. **Delivery:** `deliver()` calls `add`, stores the provider order id as `provider_ref`, and returns deferred (the order goes to `awaiting`). Retryable errors (timeouts, 5xx) → retry with the existing backoff. Non-retryable errors (e.g. "Not enough funds", "Incorrect service ID") → if the service has a fallback provider, try it once; otherwise raise `ProviderError(retryable=False)` → the order fails → automatic refund (task 03).
4. **Status polling:** `app/provider_sync.py` function `poll_open_orders()` — batch `status` calls (max 100 ids per call) for all `awaiting` orders, per provider; apply completed / partial (use `mark_partial`) / cancelled (refund). Every change goes through `QueueManager` so audit rows and refunds happen.
5. **Catalog import / price sync:** `sync_services(provider_code)` — fetch `services`, upsert into `services` matched by (`provider_code`, `provider_service_id`): name, category (create it in `categories` if missing), min, max, `cost_per_1000_cents` from the provider rate, and selling `price_per_1000_cents = ceil(cost * (10000 + markup_bps) / 10000)`. New services are created DISABLED (an admin enables them). Services that disappeared upstream are disabled, never deleted. Record a summary row in `audit_log`.
6. **Balance check:** `check_balance(provider_code)` stores the provider balance; if it is below new setting `SMM_PROVIDER_LOW_BALANCE_CENTS` (default 2000) log a warning (task 11 turns this into a notification).
7. **Security:** provider base URLs must be https and pass the existing public-address guard from `app/urlresolver.py` (no localhost/private IPs). Never log the API key or put it in exception messages. HTTP timeouts come from settings.
8. **Admin endpoints** (admin only): `GET /admin/providers`, `POST /admin/providers/{code}/sync-services`, `POST /admin/providers/{code}/check-balance`, `POST /admin/providers/poll-now`.
9. **Tests** in `tests/test_provider_sync.py` using a fake provider (httpx `MockTransport`, no network): add → awaiting with provider_ref; batch status → completed / partial with the correct refund / cancelled with a full refund; non-retryable error → fallback provider used; no fallback → failed + refunded; service sync creates disabled services with the correct markup; a vanished service gets disabled; the API key never appears in logs or error messages.

