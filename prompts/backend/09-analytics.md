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
