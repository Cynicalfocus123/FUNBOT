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
