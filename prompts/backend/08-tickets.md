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
