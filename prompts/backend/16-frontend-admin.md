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

Requires: tasks 07–15. Create `admin.html` + `admin.js` in the same white style as `dashboard.html` (reuse its layout and Tailwind config). Only users with role `admin` (check `GET /auth/me`) may open it — everyone else is redirected to `dashboard.html`. Add `admin.html` and `admin.js` to the list of files FastAPI serves (`frontend_files` in `app/api.py`) and to the served-files test. In `dashboard.html` / `app.js`, show an "Admin panel" link in the account menu only for admins. Use `api.js` for every request; you MAY add `api.put` and `api.upload` (multipart `FormData`, do not set Content-Type yourself) to it without changing the existing functions.

1. **Overview** (`#overview`): summary cards and a 30-day revenue/profit line chart from `/admin/analytics/summary` and `/daily` (draw the chart with plain SVG, no chart library); warnings from `/admin/analytics/ops`.
2. **Users** (`#users`): searchable table; a user detail drawer with orders and wallet history, and buttons Ban/Unban, Change role, Adjust balance (amount + required note, with a confirm dialog that shows the new balance).
3. **Deposits** (`#deposits`): pending list with Approve / Reject (note); the confirm dialog shows user and amount.
4. **Orders** (`#orders`): filters (status, user, service, date); actions Cancel / Complete / Partial (delivered quantity) / Resend.
5. **Services** (`#services`): table with cost, price, margin %, enabled toggle; an edit drawer for every field from task 05; bulk enable/disable/set markup; sub-tabs Categories, Price rules, Providers (with Sync services / Check balance buttons).
6. **Tickets** (`#tickets`): queue with filters; ticket view with replies, internal notes (yellow), canned-response picker, status/priority/assignee controls, attachments.
7. **Refills** (`#refills`), **Reports** (`#reports`: CSV export buttons with a date range), **Audit log** (`#audit`: filterable table), **Jobs** (`#jobs`: last run, status, Run now).
8. Every destructive or money action shows a confirm dialog and a toast with the result. All user-supplied text is escaped before it is inserted into HTML.
