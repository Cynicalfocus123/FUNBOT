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
