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
