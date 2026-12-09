# DeepSeek — all steps in order (17 steps)

Do ONE step at a time. Never paste two steps together — DeepSeek skips things when the prompt is too long.

## The routine for every step
1. Copy everything between `▼▼▼ COPY FROM HERE ▼▼▼` and `▲▲▲ COPY TO HERE ▲▲▲` for that step.
2. Paste it into DeepSeek (Cline) and wait until it is completely finished.
3. Look at its DONE / NOT DONE table. If anything says NOT DONE, paste:
   `Finish the NOT DONE items from your table. Same rules.`
4. In VS Code Source Control, check there are no **D** (deleted) files.
5. Send the DONE table to Claude to review.
6. When Claude says OK, commit with the message shown in that step.
7. Go to the next step.

If DeepSeek's tests fail, paste:
`The tests fail. Fix them without deleting or weakening any test. Same rules. Reply with the same 4-part report.`


---

# STEP 1 of 17 — TASK 01 — Versioned migrations + users, sessions, wallet tables

Commit message when approved: `task 01`

▼▼▼ COPY FROM HERE ▼▼▼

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

---

# TASK 01 — Versioned migrations + users, sessions, wallet tables

Requires: nothing (first task). Only change `app/db.py`, `app/models.py`, and add `tests/test_migrations.py`.

1. **Migration list.** In `app/db.py` replace the single `SCHEMA_VERSION` approach with an ordered list `_MIGRATIONS: list[tuple[int, str]]`. Version 1 = the existing `_DDL` text, unchanged. `migrate()` reads the current version, applies every migration with a higher version in order, each inside its own transaction, and inserts a `schema_version` row for each. Calling `migrate()` again must do nothing. Keep `_seed()` as it is.
2. **Version 2 — `users` table:** `id` INTEGER PK AUTOINCREMENT, `public_id` TEXT UNIQUE NOT NULL, `username` TEXT NOT NULL UNIQUE COLLATE NOCASE, `email` TEXT NOT NULL UNIQUE COLLATE NOCASE, `password_hash` TEXT NOT NULL, `role` TEXT NOT NULL DEFAULT 'customer' CHECK (role IN ('customer','reseller','admin')), `status` TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','banned')), `balance_cents` INTEGER NOT NULL DEFAULT 0 CHECK (balance_cents >= 0), `referral_code` TEXT UNIQUE, `referred_by` INTEGER REFERENCES users(id), `created_at`, `updated_at`, `last_login_at` TEXT.
3. **Version 2 — `sessions` table:** `token_hash` TEXT PK (SHA-256 hex of the token — never store the raw token), `user_id` INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE, `created_at`, `expires_at`, `ip`, `user_agent`. Index on `user_id`.
4. **Version 2 — `wallet_transactions` table:** `id` PK, `user_id` NOT NULL REFERENCES users(id), `kind` TEXT NOT NULL CHECK (kind IN ('deposit','order_charge','refund','admin_credit','admin_debit','referral_commission')), `amount_cents` INTEGER NOT NULL (positive = money in, negative = money out), `balance_after_cents` INTEGER NOT NULL, `order_id` INTEGER NULL REFERENCES orders(id), `note` TEXT, `created_by` INTEGER NULL REFERENCES users(id), `created_at` TEXT NOT NULL. Index on (`user_id`, `id`).
5. **Version 2 — `deposit_requests` table:** `id` PK, `user_id` NOT NULL REFERENCES users(id), `amount_cents` INTEGER NOT NULL CHECK (amount_cents > 0), `method` TEXT NOT NULL, `reference` TEXT, `status` TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','approved','rejected')), `created_at`, `decided_at`, `decided_by` INTEGER NULL REFERENCES users(id), `note` TEXT.
6. **Version 2 — extend `orders`** using `ALTER TABLE ... ADD COLUMN` only: `user_id` INTEGER NULL REFERENCES users(id), `charge_cents` INTEGER NOT NULL DEFAULT 0, `refunded_cents` INTEGER NOT NULL DEFAULT 0, `delivered_quantity` INTEGER NULL. Add index `ix_orders_user` on (`user_id`, `created_at`).
7. **Order statuses.** In `app/models.py` add `PARTIAL = "partial"` and `REFUNDED = "refunded"` to `OrderStatus`. Do not change existing values.
8. **Models.** In `app/models.py` add enums `Role` (customer, reseller, admin), `UserStatus` (active, banned), `WalletKind` (the 6 kinds above), and dataclasses `User` (all columns except `password_hash`, with `from_row`) and `WalletTransaction` (with `from_row`).
9. **Tests** in `tests/test_migrations.py`: (a) a fresh database migrates to the latest version and all new tables/columns exist; (b) a database created with ONLY the version-1 DDL and one existing order upgrades to version 2 and the order row is still there with `charge_cents = 0`; (c) running `migrate()` twice raises no error and adds no duplicate `schema_version` rows; (d) inserting a user with negative `balance_cents` fails.


▲▲▲ COPY TO HERE ▲▲▲

---

# STEP 2 of 17 — TASK 02 — Sign up, log in, log out, roles

Commit message when approved: `task 02`

▼▼▼ COPY FROM HERE ▼▼▼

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

---

# TASK 02 — Sign up, log in, log out, roles

Requires: task 01. Create the package `app/auth/` and wire it into `create_app()`.

1. **Password hashing** in `app/auth/passwords.py` using only the standard library: `hashlib.scrypt` with a random 16-byte salt (`secrets.token_bytes`), n=2**14, r=8, p=1, dklen=32. Stored format: `scrypt$16384$8$1$<salt_b64>$<hash_b64>`. `verify_password()` uses `hmac.compare_digest`. No new pip packages.
2. **Sessions** in `app/auth/sessions.py`: create the token with `secrets.token_urlsafe(32)`, store only its SHA-256 hash in `sessions`, expiry from new setting `SMM_SESSION_TTL_HOURS` (default 168). Functions: create, look up (ignores expired), delete one, delete all for a user.
3. **Dependencies** in `app/auth/deps.py`: `get_current_user` (reads `Authorization: Bearer <token>` first, then cookie `smm_session`; 401 if missing/invalid/expired; 403 if the user is banned), `get_optional_user`, `require_role(*roles)`, `require_admin`.
4. **POST /auth/signup** — body: `username` (3–20 chars, letters/numbers/underscore), `email`, `password` (min 8 chars), `accept_terms` (must be true), optional `referral_code`. Username and email unique (case-insensitive) → 409 with a clear message. Creates the user with role `customer`, a unique `public_id` and a unique 8-character `referral_code`. If `referral_code` matches an existing user, set `referred_by`. Returns 201 with the user (no password hash) and the token, and sets the session cookie.
5. **POST /auth/login** — body: `identity` (username OR email), `password`. Unknown user and wrong password return the SAME 401 message. Updates `last_login_at`. Returns user + token and sets the cookie.
6. **Cookie settings:** name `smm_session`, HttpOnly, SameSite=Lax, Path=/, Max-Age = session TTL, `Secure` only when new setting `SMM_COOKIE_SECURE=true`.
7. **POST /auth/logout** deletes the current session and clears the cookie. **GET /auth/me** returns the current user.
8. **Login throttling:** after 5 failed logins for the same identity within 15 minutes, return 429 for that identity until the window passes. In-memory is fine (add a code comment that it is per-process).
9. **First admin:** add `scripts/create_admin.py`, run as `python -m scripts.create_admin --username NAME --email EMAIL`. It asks for the password with `getpass` (twice, must match), creates the user with role `admin`, or promotes an existing user with that email to admin. It never prints the password.
10. **Existing admin endpoints** (`/orders/{id}/cancel`, `/orders/{id}/complete`) must now accept EITHER the existing `X-Admin-Key` header OR a logged-in admin session. Keep the old header working.
11. **Tests** in `tests/test_auth.py`: signup ok; duplicate username/email (any letter case) → 409; terms not accepted → 422; login by username and by email; wrong password → 401 with the same message as unknown user; 6th failed attempt → 429; /auth/me with Bearer and with cookie; logout invalidates the token; banned user → 403; expired session → 401; the password hash never appears in any response.


▲▲▲ COPY TO HERE ▲▲▲

---

# STEP 3 of 17 — TASK 03 — Wallet: charge orders, refunds, deposit requests, "my orders"

Commit message when approved: `task 03`

▼▼▼ COPY FROM HERE ▼▼▼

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

---

# TASK 03 — Wallet: charge orders, refunds, deposit requests, "my orders"

Requires: tasks 01–02.

1. **Wallet module** `app/wallet.py` with `async def apply(conn, user_id, amount_cents, kind, *, order_id=None, note=None, created_by=None) -> int` that runs INSIDE the caller's transaction: `UPDATE users SET balance_cents = balance_cents + ? WHERE id = ? AND balance_cents + ? >= 0`; if no row changed, raise `InsufficientFunds`; then insert a `wallet_transactions` row with `balance_after_cents`. Returns the new balance. This is the ONLY place that changes `balance_cents`.
2. **Charge formula:** `charge_cents = ceil(price_per_1000_cents * quantity / 1000)` using integer math only (no floats). Put it in one helper and use it everywhere.
3. **POST /orders now requires a logged-in user.** The wallet debit (`kind='order_charge'`) and the order INSERT (with `user_id` and `charge_cents`) must happen in ONE database transaction. If the insert fails, the debit is rolled back. Insufficient balance → HTTP 402 with a message that includes the balance. Add a method to `QueueManager` that accepts an open connection (or a charged variant of `enqueue`) — do not break the existing `enqueue` signature used by tests.
4. **Idempotency:** a replayed `Idempotency-Key` from the same user returns the original order and charges NOTHING again.
5. **Refunds (automatic):** when an order becomes `cancelled`, `failed` or `dead_letter`, refund `charge_cents - refunded_cents` with `kind='refund'` in the SAME transaction as the status change, and update `refunded_cents`. Hook this inside `QueueManager` where those status transitions happen.
6. **Partial delivery:** add `QueueManager.mark_partial(order_id, delivered_quantity)` → status `partial`, sets `delivered_quantity`, refunds `charge_cents - ceil(charge_cents * delivered_quantity / quantity)` minus anything already refunded. A refund can never make `refunded_cents` exceed `charge_cents`.
7. **Customer endpoints** (logged-in user, only their own data; another user's order → 404):
   - `GET /me/orders?status=&search=&limit=&offset=` — `status` accepts the UI tabs: `all`, `pending`, `in_progress`, `processing` (= awaiting), `completed`, `partial`, `cancelled`, `refunds` (= orders with refunded_cents > 0). `search` matches public_id, service name or link. Returns the orders plus a `counts` object with one count per tab.
   - `GET /me/orders/{public_id}`
   - `POST /me/orders/{public_id}/cancel` — only when status is `pending`; refunds in full.
   - `GET /me/wallet` — balance + last 50 wallet transactions.
   - `POST /me/deposits` — body `amount_cents` (minimum from new setting `SMM_MIN_DEPOSIT_CENTS`, default 100), `method` (text), `reference` (optional). Creates a `deposit_requests` row with status `pending`. It does NOT add money — an admin approves it in task 07.
   - `GET /me/deposits` — the user's deposit requests.
8. **Admin-only reads:** `GET /orders` and `GET /orders/{public_id}` (all users' orders) now require `X-Admin-Key` or an admin session.
9. **Tests** in `tests/test_wallet.py`: an order charges the right cents; balance too low → 402 and no order row; two concurrent orders whose total exceeds the balance → exactly one succeeds and the balance never goes negative; idempotent replay does not charge twice; user cancel → full refund; failed and dead_letter → automatic refund; partial refund math (e.g. 1000 ordered, 400 delivered); refunded_cents never exceeds charge_cents; user A cannot see or cancel user B's order; a deposit request creates a pending row and does not change the balance; every balance change has a matching wallet_transactions row whose `balance_after_cents` equals the user's balance.


▲▲▲ COPY TO HERE ▲▲▲

---

# STEP 4 of 17 — TASK 04 — Audit log (who changed what, when)

Commit message when approved: `task 04`

▼▼▼ COPY FROM HERE ▼▼▼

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

---

# TASK 04 — Audit log (who changed what, when)

Requires: tasks 01–03.

1. **Migration v3 — `audit_log` table:** `id` PK, `at` TEXT NOT NULL, `actor_user_id` INTEGER NULL REFERENCES users(id) (NULL = system/worker), `actor_label` TEXT NOT NULL (username, "system", or "admin-key"), `action` TEXT NOT NULL (e.g. `wallet.admin_credit`, `user.ban`, `service.update`, `order.status`), `entity_type` TEXT NOT NULL, `entity_id` TEXT NOT NULL, `before_json` TEXT, `after_json` TEXT, `ip` TEXT. Indexes on (`entity_type`, `entity_id`) and (`at` DESC).
2. **Helper** `app/audit.py`: `async def record(conn, *, actor, action, entity_type, entity_id, before=None, after=None, ip=None)` that runs INSIDE the caller's transaction, so the audit row and the change commit together or not at all.
3. **Record these events now:** every wallet change made through `app/wallet.py` (including order charges and refunds); every order status change in `QueueManager`; user signup, login and logout; role or status change of a user (task 07 will use this).
4. **Never store** passwords, password hashes, session tokens or API keys in `before_json` / `after_json`. Add a redaction helper that removes keys named `password`, `password_hash`, `token`, `api_key`, `secret`, `key` at any depth.
5. **Admin endpoint** `GET /admin/audit?entity_type=&entity_id=&actor=&action=&from=&to=&limit=&offset=` (admin only), newest first.
6. **Cleanup:** add `Database.prune_audit(older_than_days)` (not called automatically yet — task 13 schedules it).
7. **Tests** in `tests/test_audit.py`: an order charge creates both a wallet row and an audit row; a rolled-back transaction leaves no audit row; redaction removes nested secrets; a non-admin gets 403 on `/admin/audit`; each filter works.


▲▲▲ COPY TO HERE ▲▲▲

---

# STEP 5 of 17 — TASK 05 — Service catalog & pricing engine

Commit message when approved: `task 05`

▼▼▼ COPY FROM HERE ▼▼▼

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


▲▲▲ COPY TO HERE ▲▲▲

---

# STEP 6 of 17 — TASK 06 — Provider API sync (upstream SMM panel API)

Commit message when approved: `task 06`

▼▼▼ COPY FROM HERE ▼▼▼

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


▲▲▲ COPY TO HERE ▲▲▲

---

# STEP 7 of 17 — TASK 07 — Admin API (users, balances, services, orders, deposits)

Commit message when approved: `task 07`

▼▼▼ COPY FROM HERE ▼▼▼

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

---

# TASK 07 — Admin API (users, balances, services, orders, deposits)

Requires: tasks 01–06. All routes go in `app/admin/routes.py`, prefix `/admin`, and all require an admin session (or `X-Admin-Key`). Every change writes an `audit_log` row (task 04).

1. **Users:** `GET /admin/users?search=&role=&status=&limit=&offset=` (username, email, role, status, balance, total spent, order count, created_at, last_login_at); `GET /admin/users/{public_id}` (plus the last 20 orders and last 20 wallet transactions).
2. **Ban / unban:** `POST /admin/users/{public_id}/ban` (body `reason`) sets status `banned` and deletes all their sessions; `POST /admin/users/{public_id}/unban`. An admin cannot ban themself.
3. **Roles:** `POST /admin/users/{public_id}/role` (body `role`). An admin cannot remove their own admin role. There must always be at least one active admin (reject the change otherwise).
4. **Balance adjustments:** `POST /admin/users/{public_id}/balance` with body `amount_cents` (non-zero; positive = credit, negative = debit) and `note` (required, min 3 chars). Uses `app/wallet.py` with kind `admin_credit` / `admin_debit` and `created_by` = the admin. A debit cannot make the balance negative (400).
5. **Deposits:** `GET /admin/deposits?status=`; `POST /admin/deposits/{id}/approve` (adds the money via wallet kind `deposit`, sets status approved, decided_by, decided_at — all in ONE transaction; approving twice must not add money twice); `POST /admin/deposits/{id}/reject` (body `note`).
6. **Services:** `GET /admin/services` (includes cost, price, margin %, provider, enabled); `POST /admin/services` (create); `PATCH /admin/services/{code}` (any editable field from task 05); `POST /admin/services/bulk` with body `{codes: [...], action: "enable" | "disable" | "set_markup", markup_bps?}`. No delete endpoint — disable instead. Categories: `GET /admin/categories`, `POST /admin/categories`, `PATCH /admin/categories/{id}`.
7. **Price rules:** `GET /admin/price-rules`, `POST /admin/price-rules`, `PATCH /admin/price-rules/{id}` (edit or enable/disable).
8. **Orders:** `GET /admin/orders?status=&user=&service=&search=&from=&to=&limit=&offset=`; `POST /admin/orders/{public_id}/cancel` (refund), `/complete`, `/partial` (body `delivered_quantity`), `/resend` (requeue a failed or dead_letter order — only if it was NOT refunded yet; otherwise 409).
9. **Refill requests:** `GET /admin/refills?status=`, `POST /admin/refills/{id}/done`, `POST /admin/refills/{id}/reject` (body `note`).
10. **Tests** in `tests/test_admin.py`: a customer gets 403 on every /admin route (loop over all of them); ban deletes sessions; cannot ban self; the last admin cannot be demoted; credit/debit create audit rows; a debit below zero is rejected; deposit approve is idempotent; bulk disable works; admin partial refunds correctly; resend is refused for a refunded order.


▲▲▲ COPY TO HERE ▲▲▲

---

# STEP 8 of 17 — TASK 08 — Support tickets

Commit message when approved: `task 08`

▼▼▼ COPY FROM HERE ▼▼▼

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

---

# TASK 08 — Support tickets

Requires: tasks 01–07. Routes go in `app/tickets/routes.py`.

1. **Migration v6 — `tickets`:** `id` PK, `public_id` TEXT UNIQUE, `user_id` NOT NULL REFERENCES users(id), `subject` TEXT NOT NULL, `category` TEXT NOT NULL CHECK (category IN ('order','payment','refill','api','account','other')), `priority` TEXT NOT NULL DEFAULT 'normal' CHECK (priority IN ('low','normal','high','urgent')), `status` TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','pending_customer','pending_staff','resolved','closed')), `order_id` INTEGER NULL REFERENCES orders(id), `assigned_to` INTEGER NULL REFERENCES users(id), `created_at`, `updated_at`, `first_response_at`, `resolved_at`.
2. **Migration v6 — more tables:** `ticket_replies` (`id` PK, `ticket_id` NOT NULL REFERENCES tickets(id), `author_id` NOT NULL REFERENCES users(id), `is_staff` INTEGER NOT NULL, `body` TEXT NOT NULL, `internal_note` INTEGER NOT NULL DEFAULT 0, `created_at`); `ticket_attachments` (`id` PK, `reply_id` REFERENCES ticket_replies(id), `stored_name`, `original_name`, `mime`, `size_bytes`, `created_at`); `canned_responses` (`id` PK, `title`, `body`, `enabled` INTEGER NOT NULL DEFAULT 1, `created_by`, `created_at`).
3. **Customer endpoints:** `POST /me/tickets` (subject 3–120 chars, category, body 5–5000 chars, optional `order_public_id` — must be the user's own order); `GET /me/tickets?status=`; `GET /me/tickets/{public_id}` (replies WITHOUT internal notes); `POST /me/tickets/{public_id}/reply` (sets status `pending_staff`); `POST /me/tickets/{public_id}/close`. Users only see their own tickets (others → 404). Max 5 open tickets per user (429).
4. **Priority:** auto-set `high` when the category is `payment` or the linked order is `failed`/`dead_letter`; customers can never set `urgent`.
5. **Staff endpoints** (admin): `GET /admin/tickets?status=&priority=&category=&assigned=&search=`; `GET /admin/tickets/{public_id}` (with internal notes); `POST /admin/tickets/{public_id}/reply` (body, optional `internal_note`, optional `canned_id`; a public staff reply sets status `pending_customer` and sets `first_response_at` if it is empty); `PATCH /admin/tickets/{public_id}` (status, priority, assigned_to); canned responses under `/admin/canned-responses` (list, create, edit, enable/disable — no delete).
6. **Attachments:** multipart upload on the reply endpoints, max 3 files, max 2 MB each, allowed types png, jpg, webp, pdf, txt — check the real file signature (magic bytes), not just the extension. Save under `data/uploads/tickets/` with a random file name. Download via `GET /tickets/attachments/{id}` only for the ticket owner or an admin, sent with `Content-Disposition: attachment`.
7. **Response-time tracking:** `GET /admin/tickets/stats` → open count by priority, average first-response time and average resolution time for the last 7 and 30 days.
8. **Audit:** status, priority and assignment changes write audit rows.
9. **Tests** in `tests/test_tickets.py`: create/reply/close flow with the right status changes; a user cannot read another user's ticket; internal notes hidden from the customer; first_response_at set only once; attachment size/type/signature rejection; attachment download permission; 6th open ticket → 429; stats math.


▲▲▲ COPY TO HERE ▲▲▲

---

# STEP 9 of 17 — TASK 09 — Analytics & reports

Commit message when approved: `task 09`

▼▼▼ COPY FROM HERE ▼▼▼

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

---

# TASK 09 — Analytics & reports

Requires: tasks 01–08. Routes go in `app/analytics/routes.py`, prefix `/admin/analytics`, admin only. Read-only — no writes.

1. **Summary** `GET /admin/analytics/summary?from=&to=` (default: last 30 days; dates are UTC ISO): revenue = sum of `charge_cents - refunded_cents` for orders in range; cost = sum of `cost_cents` scaled the same way for partial and refunded orders; profit = revenue - cost; margin %; order count; average order value; new users; active buyers; approved deposits total; refunds total.
2. **Time series** `GET /admin/analytics/daily?from=&to=` → one row per day (missing days filled with zeros): revenue, cost, profit, orders, and order count per status.
3. **Breakdowns:** `GET /admin/analytics/services?from=&to=&limit=` (top services by revenue: orders, quantity, revenue, profit, refund rate %); `GET /admin/analytics/platforms?from=&to=` (same, grouped by platform); `GET /admin/analytics/customers?from=&to=&limit=` (top customers by spend).
4. **Operational health:** `GET /admin/analytics/ops` → orders stuck in `awaiting` longer than 24 h, dead_letter count, failed in the last 24 h, open tickets, pending deposits, pending refills, provider balances (from task 06).
5. **CSV export:** `GET /admin/analytics/export.csv?report=orders|daily|services|wallet&from=&to=` — streamed (`StreamingResponse`), UTF-8 with a header row, money as decimal dollars with 2 decimals (convert from cents only at output), protected against CSV formula injection (prefix cells starting with `=`, `+`, `-`, `@` with `'`). Max range 366 days (400 otherwise).
6. **Performance:** add any indexes needed (migration v7) so these queries use indexes on `created_at` / `status`. Add a test that inserts 20,000 orders and checks the summary returns correct totals.
7. **Tests** in `tests/test_analytics.py`: totals with full, partial and refunded orders; missing days filled with zero; CSV header and formula-injection escaping; non-admin → 403; a range over 366 days → 400.


▲▲▲ COPY TO HERE ▲▲▲

---

# STEP 10 of 17 — TASK 10 — API keys, reseller API, rate limiting

Commit message when approved: `task 10`

▼▼▼ COPY FROM HERE ▼▼▼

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

---

# TASK 10 — API keys, reseller API, rate limiting

Requires: tasks 01–09.

1. **Migration v8 — `api_keys`:** `id` PK, `user_id` NOT NULL REFERENCES users(id), `prefix` TEXT NOT NULL (first 8 chars, shown in the UI), `key_hash` TEXT NOT NULL UNIQUE (SHA-256), `name` TEXT, `created_at`, `last_used_at`, `revoked_at`. Max 5 active keys per user.
2. **Key management** (logged-in user): `POST /me/api-keys` (body `name`) → returns the full key ONCE (`smm_` + `secrets.token_urlsafe(32)`), afterwards only the prefix; `GET /me/api-keys`; `POST /me/api-keys/{id}/revoke`. Audit rows for create and revoke.
3. **Reseller API** `POST /api/v2` (form or JSON) in the standard SMM panel format, so customers can plug the panel into other software. Fields `key` and `action`:
   - `services` → list (service = public_id, name, type "Default", category, rate = price per 1000 for the key owner's role as a decimal string, min, max, refill, cancel, dripfeed)
   - `add` (`service`, `link`, `quantity`, optional `runs`, `interval`) → `{"order": <public_id>}` — uses the SAME code path as POST /orders (wallet charge, pricing, validation)
   - `status` (`order`) → `{charge, start_count, status, remains, currency}`; `status` with `orders` (comma list, max 100) → a map per order
   - `balance` → `{balance, currency}`; `refill` (`order`) → `{refill: id}`; `cancel` (`orders`) → a result per order
   - Errors → `{"error": "..."}` with HTTP 200 (what the standard expects); unknown action → error; banned user or revoked key → error.
4. **Rate limiting** `app/ratelimit.py`: token bucket, in-memory, per API key and per IP for public routes. Settings: `SMM_RATE_API_PER_MIN=120`, `SMM_RATE_PUBLIC_PER_MIN=60`, `SMM_RATE_AUTH_PER_MIN=10` (for /auth/*). Over the limit → 429 with a `Retry-After` header. Add a code comment that limits are per-process (use Redis if running several processes).
5. **Real client IP:** new setting `SMM_TRUST_PROXY_HEADERS` (default false). Only when true, read `X-Forwarded-For`; otherwise use the socket address.
6. **Tests** in `tests/test_api_v2.py`: key shown once and only its hash stored; revoked key rejected; `add` charges the wallet like POST /orders; `status` single and batch; `balance`; unknown action error; a key owner cannot read other users' orders; rate limit returns 429 with Retry-After; X-Forwarded-For ignored unless trusted.


▲▲▲ COPY TO HERE ▲▲▲

---

# STEP 11 of 17 — TASK 11 — Notifications (email + webhooks)

Commit message when approved: `task 11`

▼▼▼ COPY FROM HERE ▼▼▼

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

---

# TASK 11 — Notifications (email + webhooks)

Requires: tasks 01–10.

1. **Migration v9 — tables:**
   - `notification_outbox`: `id` PK, `channel` TEXT CHECK (channel IN ('email','webhook')), `user_id` INTEGER NULL, `event` TEXT NOT NULL, `target` TEXT NOT NULL (email address or webhook id), `payload_json` TEXT NOT NULL, `status` TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','sent','failed')), `attempts` INTEGER NOT NULL DEFAULT 0, `next_attempt_at` TEXT, `last_error` TEXT, `created_at`, `sent_at`.
   - `user_webhooks`: `id` PK, `user_id` NOT NULL, `url` TEXT NOT NULL, `secret` TEXT NOT NULL (signing secret — returned to the user only once, at creation), `events` TEXT (comma list), `enabled` INTEGER NOT NULL DEFAULT 1, `created_at`.
   - `user_notification_prefs`: `user_id` PK, `email_order_updates`, `email_ticket_replies`, `email_low_balance` (INTEGER 0/1, default 1).
2. **Outbox pattern:** events are written to `notification_outbox` INSIDE the same transaction as the change that caused them; a sender loop delivers them later. Events: `order.completed`, `order.partial`, `order.cancelled`, `order.failed` (refunded), `ticket.staff_reply`, `deposit.approved`, `deposit.rejected`, `balance.low` (user balance below new setting `SMM_LOW_BALANCE_CENTS`, max once per 24 h per user), `provider.low_balance` (to admins).
3. **Email** `app/notify/email.py` using the standard library `smtplib` + `email.message`, run with `asyncio.to_thread`. Settings: `SMM_SMTP_HOST`, `SMM_SMTP_PORT` (587), `SMM_SMTP_USER`, `SMM_SMTP_PASSWORD`, `SMM_SMTP_FROM`, `SMM_SMTP_STARTTLS` (true). If `SMM_SMTP_HOST` is empty, emails are marked `failed` with "smtp not configured" — no crash. Plain-text + simple HTML templates in `app/notify/templates.py`; escape all user data in HTML.
4. **Webhooks** `app/notify/webhook.py`: POST JSON to the user's URL with headers `X-SMM-Event`, `X-SMM-Timestamp`, `X-SMM-Signature: sha256=<hex HMAC-SHA256 of "timestamp.body" using the webhook secret>`. The URL must be https and pass the public-address guard from `app/urlresolver.py` (no localhost/private IPs) — re-check on every send, because DNS can change. 10 s timeout, do not follow redirects.
5. **Retries:** failed sends retry with backoff of 1, 5, 30, 120, 600 minutes, up to 5 attempts, then `failed`.
6. **Endpoints:** `GET /me/notification-prefs`, `PUT /me/notification-prefs`; `POST /me/webhooks` (url, events → returns the secret ONCE), `GET /me/webhooks`, `POST /me/webhooks/{id}/disable`, `POST /me/webhooks/{id}/test`; admin `GET /admin/notifications?status=` and `POST /admin/notifications/{id}/retry`.
7. **Sender** `app/notify/sender.py`: `async def run_once(limit=50)` — claims pending rows whose `next_attempt_at` has passed and sends them. It is scheduled in task 13 (for now, callable from tests).
8. **Tests** in `tests/test_notifications.py` (no real network or SMTP — use fakes): the outbox row is created in the same transaction and rolled back with it; prefs are respected; the signature verifies; a private-IP webhook URL is rejected; the retry schedule is correct; low-balance fires only once per 24 h; the secret is returned only once.


▲▲▲ COPY TO HERE ▲▲▲

---

# STEP 12 of 17 — TASK 12 — Referral / affiliate commissions

Commit message when approved: `task 12`

▼▼▼ COPY FROM HERE ▼▼▼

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

---

# TASK 12 — Referral / affiliate commissions

Requires: tasks 01–11.

1. **Settings:** `SMM_REFERRAL_COMMISSION_BPS` (default 500 = 5%), `SMM_REFERRAL_MIN_PAYOUT_CENTS` (default 1000), `SMM_REFERRAL_HOLD_DAYS` (default 7).
2. **Migration v10 — `referral_commissions`:** `id` PK, `referrer_id` NOT NULL REFERENCES users(id), `referred_user_id` NOT NULL REFERENCES users(id), `order_id` NOT NULL UNIQUE REFERENCES orders(id) (one commission per order), `amount_cents` INTEGER NOT NULL, `status` TEXT NOT NULL CHECK (status IN ('held','available','paid','reversed')), `available_at` TEXT NOT NULL, `created_at`, `paid_at`.
3. **Earning:** when an order of a referred user becomes `completed` or `partial`, create a `held` commission = floor((charge_cents - refunded_cents) * bps / 10000), inside the same transaction as the status change. Do not create zero-amount commissions. A user never earns from their own orders.
4. **Reversal:** if that order is refunded later, set the commission to `reversed` if it is not paid yet. If it was already paid, record a negative adjustment that is subtracted from the referrer's next payout (never make a wallet balance negative — carry the amount forward).
5. **Release:** `release_due_commissions()` moves `held` → `available` after `SMM_REFERRAL_HOLD_DAYS` (scheduled in task 13).
6. **Payout to wallet:** `POST /me/referrals/withdraw` moves ALL `available` commissions (minus any carried negative adjustment) into the user's wallet with kind `referral_commission`, in one transaction, only if the total ≥ `SMM_REFERRAL_MIN_PAYOUT_CENTS`; marks them `paid`.
7. **Endpoints:** `GET /me/referrals` → referral code, share link (`/auth.html?mode=signup&ref=CODE`), number of referred users, held / available / paid totals, last 50 commissions (show the referred username only, never the email). Admin: `GET /admin/referrals?referrer=&status=`.
8. **Abuse protection:** `referred_by` can only be set at signup and never changed later; if the new account signs up from the same IP as the referrer's last login within 24 h, ignore the referral and write an audit row.
9. **Tests** in `tests/test_referrals.py`: commission on a completed order; partial amount math; none for self-referral or unreferred users; reversal when refunded; held → available after N days (use an injectable clock); withdraw below the minimum is rejected; withdraw moves money and marks commissions paid exactly once.


▲▲▲ COPY TO HERE ▲▲▲

---

# STEP 13 of 17 — TASK 13 — Scheduled jobs

Commit message when approved: `task 13`

▼▼▼ COPY FROM HERE ▼▼▼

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

---

# TASK 13 — Scheduled jobs

Requires: tasks 01–12. No new pip packages — use asyncio.

1. **Scheduler** `app/scheduler.py`: a small asyncio loop that runs registered jobs at fixed intervals. Each job has a name, an interval and a lock so the same job never runs twice at the same time; exceptions are logged and do not stop the loop. Start it in the app lifespan when new setting `SMM_RUN_SCHEDULER=true` (default true), and add `python -m app.run_scheduler` to run it as its own process.
2. **One runner across processes:** migration v11 table `job_runs` (`name` PK, `locked_by`, `locked_until`, `last_started_at`, `last_finished_at`, `last_status`, `last_error`). A job only runs if it can take the row lock (`UPDATE ... WHERE locked_until < now`), so two processes never run the same job at once.
3. **Jobs and default intervals** (each interval is a setting): provider status polling `poll_open_orders()` every 2 min; provider balance check every 30 min; service/price sync for each enabled provider every 6 h; notification sender `run_once()` every 30 s; referral `release_due_commissions()` every 1 h; drip-feed — start the next run of drip-feed orders when due, every 1 min; daily cleanup: `prune_logs(30)`, `prune_audit(365)`, `purge_terminal(90)`, delete expired sessions, delete `sent` notifications older than 30 days.
4. **Stuck-order watchdog** every 15 min: orders in `awaiting` longer than new setting `SMM_STUCK_AWAITING_HOURS` (default 48) → write an audit row and an admin notification (once per order). Do NOT auto-refund.
5. **Admin endpoints:** `GET /admin/jobs` (from `job_runs`); `POST /admin/jobs/{name}/run` (run now; 409 if already running).
6. **Tests** in `tests/test_scheduler.py` with an injectable clock: a job runs at its interval; a failing job does not stop the others; two schedulers on one database → the job runs only once; manual run returns 409 while running; cleanup deletes only old rows.


▲▲▲ COPY TO HERE ▲▲▲

---

# STEP 14 of 17 — TASK 14 — Connect the website: serve it from FastAPI + real login, sign-up, wallet

Commit message when approved: `task 14`

▼▼▼ COPY FROM HERE ▼▼▼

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

---

# TASK 14 — Connect the website: serve it from FastAPI + real login, sign-up, wallet

Requires: backend tasks 01–13. This task MAY edit `app/api.py` (static file serving only), `auth.html`, `dashboard.html`, `index.html`, `service.html`, `app.js`, and add `api.js`. Keep the current look exactly.

1. **Serve the site from FastAPI** so the browser and the API share one origin (cookies work): serve the front-end files AFTER all API routes are registered. Serve ONLY these files: `index.html`, `service.html`, `auth.html`, `dashboard.html`, `app.js`, `data.js`, `api.js`. Nothing else in the folder (no `app/`, `data/`, `.env`, `mockups/`, `prompts/`, `tests/`) may be downloadable — add a test that `/.env`, `/data/panel.db` and `/app/config.py` return 404.
2. **`api.js`** — a small wrapper: `api.get / post / patch(path, body)` using `fetch` with `credentials: "same-origin"`, JSON bodies, and errors thrown as `{status, message}`. On a 401 from a protected call, redirect to `auth.html?mode=login`.
3. **Sign up / log in** in `auth.html` call `POST /auth/signup` and `POST /auth/login`. Show the backend error messages inline (409 username taken, 429 too many attempts, etc.). Read `?ref=` from the URL and send it as `referral_code`. The pending-order flow (Buy Now → sign up → order placed) must still work, now through the API.
4. **Session:** replace all localStorage user/session logic with `GET /auth/me`. Logout calls `POST /auth/logout`. Remove the "$5.00 demo balance" text and logic — new users start at $0.00.
5. **Wallet:** the top-bar balance, the "Account Balance" card and the Deposit button use `GET /me/wallet`. The Deposit button opens a modal (amount, method select, reference) → `POST /me/deposits` → message "Deposit request sent — it will appear after approval". Add a Wallet view (`#wallet`) that lists wallet transactions and deposit requests.
6. **No money or user data in localStorage.** Remove the plain-text password storage from `app.js` and tell me exactly what you removed.
7. **When done,** list every function in `app.js` that still uses `localStorage`, and why.


▲▲▲ COPY TO HERE ▲▲▲

---

# STEP 15 of 17 — TASK 15 — Connect services, New Order and Orders to the backend

Commit message when approved: `task 15`

▼▼▼ COPY FROM HERE ▼▼▼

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

---

# TASK 15 — Connect services, New Order and Orders to the backend

Requires: task 14. Edit only `app.js`, `service.html`, `index.html`, `dashboard.html`, `data.js`. Keep the current look.

1. **Catalog from the API:** Browse Services, the New Order dropdowns, the Search tab and the landing-page service links load from `GET /services` (with platform/category/search filters). `data.js` keeps only platform icons/colors and landing text — remove the fake generated catalog and tell me what you removed.
2. **Buy page** (`service.html`): packages and tiers come from the matching services; the price shown comes from `GET /services/{code}/quote?quantity=`.
3. **New Order:** the Charge box uses the quote endpoint (debounced 300 ms); submit calls `POST /orders` with an `Idempotency-Key` (a random UUID per submit, reused if the user double-clicks); a 402 (not enough balance) shows an "Add funds" button; drip-feed fields appear only when the service allows it.
4. **Bulk Order:** validate every line with the quote endpoint first; if the total is above the balance, place nothing; otherwise send each line through `POST /orders`.
5. **Orders page:** `GET /me/orders` with the status tabs and counts from the API, server-side search, and pagination (25 per page). Cancel → `POST /me/orders/{id}/cancel`; Refill → `POST /me/orders/{id}/refill`; show the backend's error text if refused.
6. **Remove the fake simulation** (`startSimulation`) and the seeded demo orders — real statuses come from the backend now. Auto-refresh the Orders page every 30 s while it is open.
7. **Summary cards** (Balance, My Orders, Total Spent) use real data.
8. **Landing page:** remove the made-up stats (orders, followers, likes, 300,000+ users, "4.9 from 12,480 reviews") and the 3 invented named reviews. Replace them with neutral text (e.g. "Fast delivery · Transparent pricing · Refill guarantee"). Do not invent new numbers or reviews.


▲▲▲ COPY TO HERE ▲▲▲

---

# STEP 16 of 17 — TASK 16 — Admin panel pages

Commit message when approved: `task 16`

▼▼▼ COPY FROM HERE ▼▼▼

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

---

# TASK 16 — Admin panel pages

Requires: tasks 07–15. Create `admin.html` + `admin.js` in the same white style as `dashboard.html` (reuse its layout and Tailwind config). Only users with role `admin` (check `GET /auth/me`) may open it — everyone else is redirected to `dashboard.html`. Add `admin.html` and `admin.js` to the list of files FastAPI serves (task 14).

1. **Overview** (`#overview`): summary cards and a 30-day revenue/profit line chart from `/admin/analytics/summary` and `/daily` (draw the chart with plain SVG, no chart library); warnings from `/admin/analytics/ops`.
2. **Users** (`#users`): searchable table; a user detail drawer with orders and wallet history, and buttons Ban/Unban, Change role, Adjust balance (amount + required note, with a confirm dialog that shows the new balance).
3. **Deposits** (`#deposits`): pending list with Approve / Reject (note); the confirm dialog shows user and amount.
4. **Orders** (`#orders`): filters (status, user, service, date); actions Cancel / Complete / Partial (delivered quantity) / Resend.
5. **Services** (`#services`): table with cost, price, margin %, enabled toggle; an edit drawer for every field from task 05; bulk enable/disable/set markup; sub-tabs Categories, Price rules, Providers (with Sync services / Check balance buttons).
6. **Tickets** (`#tickets`): queue with filters; ticket view with replies, internal notes (yellow), canned-response picker, status/priority/assignee controls, attachments.
7. **Refills** (`#refills`), **Reports** (`#reports`: CSV export buttons with a date range), **Audit log** (`#audit`: filterable table), **Jobs** (`#jobs`: last run, status, Run now).
8. Every destructive or money action shows a confirm dialog and a toast with the result. All user-supplied text is escaped before it is inserted into HTML.


▲▲▲ COPY TO HERE ▲▲▲

---

# STEP 17 of 17 — TASK 17 — Customer Support, Affiliate, API and Notifications pages

Commit message when approved: `task 17`

▼▼▼ COPY FROM HERE ▼▼▼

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

---

# TASK 17 — Customer Support, Affiliate, API and Notifications pages

Requires: tasks 08–15. Edit only `dashboard.html` and `app.js`. Keep the current look. These replace the current "Coming soon" views.

1. **Support** (`#support`): ticket list with status pills; the sidebar "1 MESSAGE" badge shows the real number of tickets in `pending_customer` (hidden when 0); a "New ticket" form (subject, category, optional order picker from the user's own orders, message, up to 3 attachments with the same limits as the backend); a ticket thread view with a reply box and a Close button.
2. **Affiliate** (`#affiliate`, also opened by the "Refer and Earn" button): referral link with a Copy button, number of referred users, held / available / paid totals, commissions table, "Withdraw to wallet" button (disabled below the minimum; shows the minimum).
3. **API** (`#api`): create a key (name) → show the full key ONCE in a copy box with a warning; list keys (prefix, name, created, last used, Revoke); short documentation of the `POST /api/v2` actions with example requests using the panel's own URL.
4. **Notifications** (`#settings`): the three email preference toggles; webhooks list, add (URL + event checkboxes → show the secret once), disable, Send test.
5. **Invoice** (`#invoice`): deposit transactions grouped by month, with a "Download CSV" button (built in the browser from `/me/wallet`, with the same formula-injection escaping as task 09).
6. **Updates** (`#updates`): keep it as a simple static changelog list (no backend).


▲▲▲ COPY TO HERE ▲▲▲

---

# Done
All 17 steps finished. Ask Claude for a full final review before going live.
